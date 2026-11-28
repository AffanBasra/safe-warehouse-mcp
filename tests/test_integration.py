"""End-to-end tests: a real MCP client talks to the server, which talks to Postgres."""

import json
import logging

import pytest
from mcp import Client
from psycopg.conninfo import make_conninfo

from warehouse_mcp.db import Warehouse, WarehouseError
from warehouse_mcp.server import build_server
from warehouse_mcp.sql_guard import QueryRejected, validate_select

from .conftest import make_settings, requires_db

pytestmark = requires_db


def payload(result):
    """Pull the JSON payload out of a CallToolResult."""
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


def error_text(result) -> str:
    assert result.is_error, "expected the tool call to fail"
    return result.content[0].text


async def test_lists_all_four_tools_as_read_only(settings):
    async with Client(build_server(settings)) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
    assert set(tools) == {"list_tables", "describe_table", "explain_query", "run_query"}
    assert all(t.annotations.read_only_hint for t in tools.values())


async def test_tool_results_are_compact_json(settings):
    # The text block is what most clients show the model, so whitespace costs tokens.
    async with Client(build_server(settings)) as client:
        result = await client.call_tool("run_query", {"query": "SELECT * FROM orders ORDER BY order_id", "limit": 20})
    text = result.content[0].text
    assert "\n" not in text and ": " not in text
    assert json.loads(text) == result.structured_content


async def test_list_tables_hides_ungranted_schema(settings):
    async with Client(build_server(settings)) as client:
        data = payload(await client.call_tool("list_tables", {}))
    names = {t["table"] for t in data["tables"]}
    assert {"orders", "customers", "payments", "products", "order_items"} <= names
    assert "salaries" not in names
    orders = next(t for t in data["tables"] if t["table"] == "orders")
    assert orders["estimated_rows"] > 20_000
    assert "Revenue" in orders["description"]


async def test_describe_table_returns_columns_and_foreign_keys(settings):
    async with Client(build_server(settings)) as client:
        data = payload(await client.call_tool("describe_table", {"table": "public.orders"}))
    cols = {c["name"]: c for c in data["columns"]}
    assert cols["total_amount"]["type"] == "numeric(12,2)"
    assert cols["app_version"]["nullable"] is True
    assert any("REFERENCES customers" in fk for fk in data["foreign_keys"])
    assert any("orders_order_ts_idx" in i for i in data["indexes"])


async def test_describe_table_accepts_schema_in_both_places(settings):
    async with Client(build_server(settings)) as client:
        data = payload(await client.call_tool("describe_table", {"table": "public.orders", "schema": "public"}))
    assert any(c["name"] == "total_amount" for c in data["columns"])


async def test_describe_table_rejects_conflicting_schemas(settings):
    async with Client(build_server(settings)) as client:
        msg = error_text(await client.call_tool("describe_table", {"table": "hr.salaries", "schema": "public"}))
    assert "hr" in msg and "public" in msg
    assert "not found" not in msg  # must be a conflict error, not a failed lookup


async def test_describe_table_folds_unquoted_names_like_postgres(settings):
    async with Client(build_server(settings)) as client:
        data = payload(await client.call_tool("describe_table", {"table": "PUBLIC.Orders"}))
    assert any(c["name"] == "total_amount" for c in data["columns"])


async def test_describe_table_keeps_case_of_quoted_names(settings):
    # Postgres: "Orders" (quoted) is a different table from orders. It does not exist here.
    async with Client(build_server(settings)) as client:
        msg = error_text(await client.call_tool("describe_table", {"table": '"Orders"'}))
    assert "not found" in msg


async def test_hidden_table_names_do_not_leak_through_the_catalog(settings):
    query = "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'hr'"
    async with Client(build_server(settings)) as client:
        msg = error_text(await client.call_tool("run_query", {"query": query}))
    assert "salaries" not in msg
    assert "list_tables" in msg


async def test_describe_unknown_table_gives_actionable_error(settings):
    async with Client(build_server(settings)) as client:
        msg = error_text(await client.call_tool("describe_table", {"table": "nope"}))
    assert "list_tables" in msg


async def test_run_query_pages_results(settings):
    sql = "SELECT order_id FROM orders ORDER BY order_id"
    async with Client(build_server(settings)) as client:
        first = payload(await client.call_tool("run_query", {"query": sql, "limit": 5}))
        second = payload(
            await client.call_tool("run_query", {"query": sql, "limit": 5, "offset": first["next_offset"]})
        )
    assert first["columns"] == ["order_id"]
    assert first["row_count"] == 5 and first["has_more"] is True
    assert [r[0] for r in second["rows"]] == [r[0] + 5 for r in first["rows"]]


async def test_row_cap_applies_even_without_limit(settings):
    async with Client(build_server(settings)) as client:
        data = payload(await client.call_tool("run_query", {"query": "SELECT * FROM order_items"}))
    assert data["row_count"] == settings.default_page_size
    assert data["has_more"] is True


async def test_paging_without_order_by_is_rejected(settings):
    async with Client(build_server(settings)) as client:
        first = payload(await client.call_tool("run_query", {"query": "SELECT * FROM orders"}))
        msg = error_text(await client.call_tool("run_query", {"query": "SELECT * FROM orders", "offset": 20}))
    assert first["row_count"] > 0  # the first page is still fine without ORDER BY
    assert "ORDER BY" in msg


async def test_big_numerics_keep_every_digit(settings):
    query = "SELECT 12345678901234567.89::numeric AS big, 1234.50::numeric(12,2) AS money"
    async with Client(build_server(settings)) as client:
        data = payload(await client.call_tool("run_query", {"query": query}))
    big, money = data["rows"][0]
    assert big == "12345678901234567.89"  # a float would drop the .89
    assert money == 1234.5  # small values that fit a float exactly stay numbers


async def test_audit_log_does_not_contain_query_values(settings, caplog):
    secret = "jane@client.com"
    with caplog.at_level(logging.INFO, logger="warehouse_mcp.audit"):
        async with Client(build_server(settings)) as client:
            await client.call_tool("run_query", {"query": f"SELECT count(*) FROM customers WHERE email = '{secret}'"})
            await client.call_tool("run_query", {"query": f"DELETE FROM customers WHERE email = '{secret}'"})
    logged = [r.getMessage() for r in caplog.records if r.name == "warehouse_mcp.audit"]
    assert len(logged) == 2
    assert all(secret not in line for line in logged)
    assert "email = ?" in logged[0]


async def test_limit_above_max_is_rejected(settings):
    async with Client(build_server(settings)) as client:
        msg = error_text(await client.call_tool("run_query", {"query": "SELECT 1", "limit": 10_000}))
    assert "between 1 and" in msg


async def test_values_are_json_safe_and_long_text_is_truncated(settings):
    sql = "SELECT 12.50::numeric AS amt, now() AS ts, repeat('x', 500) AS big"
    async with Client(build_server(settings)) as client:
        data = payload(await client.call_tool("run_query", {"query": sql}))
    amt, ts, big = data["rows"][0]
    assert amt == 12.5
    assert isinstance(ts, str) and "T" in ts
    assert big.endswith("...") and len(big) == settings.max_cell_chars + 3
    assert data["truncated_cells"] == 1


async def test_writes_are_rejected_with_reason(settings):
    async with Client(build_server(settings)) as client:
        msg = error_text(await client.call_tool("run_query", {"query": "DELETE FROM orders"}))
    assert "read-only" in msg


async def test_timeout_is_enforced(settings):
    # generate_series is allowed, so this is a heavy but "legal" query.
    sql = "SELECT count(*) FROM generate_series(1, 10000000) a CROSS JOIN generate_series(1, 1000) b"
    async with Client(build_server(settings)) as client:
        msg = error_text(await client.call_tool("run_query", {"query": sql}))
    assert "timeout" in msg


async def test_cost_guard_blocks_expensive_query():
    server = build_server(make_settings(max_query_cost=100))
    async with Client(server) as client:
        msg = error_text(
            await client.call_tool("run_query", {"query": "SELECT * FROM orders o JOIN order_items i USING (order_id)"})
        )
    assert "Estimated cost" in msg


async def test_cost_check_and_query_run_in_one_transaction():
    wh = Warehouse(make_settings(max_query_cost=1_000_000))
    calls = 0
    real_fetch = wh._fetch

    async def counting_fetch(*args, **kwargs):
        nonlocal calls
        calls += 1
        return await real_fetch(*args, **kwargs)

    wh._fetch = counting_fetch
    await wh.open()
    try:
        page = await wh.run_query("SELECT count(*) FROM orders")
    finally:
        await wh.close()
    assert page.row_count == 1
    assert calls == 1  # EXPLAIN and the query share one _fetch, so one transaction


async def test_explain_returns_plan(settings):
    async with Client(build_server(settings)) as client:
        data = payload(await client.call_tool("explain_query", {"query": "SELECT * FROM orders WHERE order_id = 5"}))
    assert data["total_cost"] > 0
    assert any("orders" in line for line in data["plan"])


async def test_finds_the_planted_incident(settings):
    """The kind of root-cause query Claude should end up writing."""
    sql = """
        SELECT p.provider, p.failure_code, o.app_version, count(*) AS failures
        FROM payments p JOIN orders o USING (order_id)
        WHERE p.status = 'failed' AND o.order_ts >= '2026-10-14' AND o.order_ts < '2026-10-18'
        GROUP BY 1, 2, 3 ORDER BY failures DESC
    """
    async with Client(build_server(settings)) as client:
        data = payload(await client.call_tool("run_query", {"query": sql}))
    top = dict(zip(data["columns"], data["rows"][0]))
    assert top["provider"] == "paygate"
    assert top["failure_code"] == "3ds_timeout"
    assert top["app_version"] == "5.2.0"


# --- defense in depth: prove the DB layers hold even if the SQL guard misses ---


async def test_read_only_transaction_blocks_writes_that_skip_the_guard(settings):
    wh = Warehouse(settings)
    await wh.open()
    try:
        with pytest.raises(WarehouseError, match="read-only|Permission denied"):
            await wh._fetch("DELETE FROM orders WHERE order_id = 1")
        with pytest.raises(WarehouseError, match="read-only|Permission denied"):
            await wh._fetch("CREATE TABLE sneaky (id int)")
    finally:
        await wh.close()


async def test_role_cannot_read_ungranted_schema_even_if_allowlisted():
    # Misconfiguration: someone adds 'hr' to the allowlist. The role still says no.
    wh = Warehouse(make_settings(allowed_schemas=frozenset({"public", "hr"})))
    await wh.open()
    try:
        with pytest.raises(WarehouseError, match="Permission denied"):
            await wh.run_query("SELECT * FROM hr.salaries")
    finally:
        await wh.close()


async def test_wrong_password_fails_fast_and_mentions_port_clash():
    # A login failure is also what you see when another Postgres owns the port.
    dsn = make_conninfo(make_settings().dsn, password="wrong")
    wh = Warehouse(make_settings(dsn=dsn))
    with pytest.raises(WarehouseError, match="another Postgres may be listening"):
        await wh.open()


async def test_nothing_listening_says_start_the_database():
    wh = Warehouse(make_settings(dsn="postgresql://claude_readonly:x@127.0.0.1:1/shop"))
    with pytest.raises(WarehouseError, match="Is the database running"):
        await wh.open()


async def test_guard_blocks_every_risky_function_this_postgres_has():
    # Ask the real server which risky functions exist, so a new Postgres version
    # that adds one to these families makes this test fail until we block it.
    families = (
        r"^(pg_sleep|pg_read|pg_ls_|pg_stat_file|pg_file|lo_|dblink|pg_logical_|pg_replication_|pg_create_"
        r"|pg_drop_|pg_copy_|pg_terminate|pg_cancel|pg_reload|pg_rotate|pg_advisory|pg_try_advisory|pg_notify"
        r"|set_config|pg_stat_reset|pg_switch_wal|pg_backup|pg_promote|pg_wal_replay|pg_log_backend|pg_import_"
        r"|nextval|setval)|_to_xml"
    )
    wh = Warehouse(make_settings())
    await wh.open()
    try:
        _, rows = await wh._fetch("SELECT DISTINCT proname FROM pg_proc WHERE proname ~ %s ORDER BY 1", (families,))
    finally:
        await wh.close()
    assert len(rows) > 50
    missed = []
    for (name,) in rows:
        try:
            validate_select(f"SELECT {name}()", None)
            missed.append(name)
        except QueryRejected:
            pass
    assert missed == []
