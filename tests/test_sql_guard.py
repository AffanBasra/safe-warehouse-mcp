"""Unit tests for the static SQL guard. No database needed."""

import pytest

from warehouse_mcp.sql_guard import QueryRejected, validate_select

PUBLIC = frozenset({"public"})


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "select * from orders where status = 'completed'",
        "SELECT count(*) FROM public.orders",
        "WITH daily AS (SELECT order_ts::date d, sum(total_amount) r FROM orders GROUP BY 1) SELECT * FROM daily",
        "SELECT 1 UNION ALL SELECT 2",
        "SELECT email FROM customers WHERE email LIKE '%@example.com'",
        "SELECT 1;",
        "-- leading comment\nSELECT 1",
        "SELECT o.order_id, p.status FROM orders o JOIN payments p USING (order_id) ORDER BY 1 LIMIT 10",
        "SELECT date_trunc('day', order_ts), count(*) FROM orders GROUP BY 1",
    ],
)
def test_allows_read_only_selects(sql):
    result = validate_select(sql, PUBLIC)
    assert result.sql


@pytest.mark.parametrize(
    "sql, reason",
    [
        ("DROP TABLE orders", "DROP"),
        ("DELETE FROM orders", "DELETE"),
        ("UPDATE orders SET status = 'x'", "UPDATE"),
        ("INSERT INTO orders VALUES (1)", "INSERT"),
        ("TRUNCATE orders", "TRUNCATE"),
        ("ALTER TABLE orders ADD COLUMN x int", "ALTER"),
        ("CREATE TABLE x (id int)", "CREATE"),
        ("GRANT SELECT ON orders TO public", "GRANT"),
        ("SELECT 1; DROP TABLE orders", "exactly one"),
        ("SELECT 1; SELECT 2", "exactly one"),
        ("WITH gone AS (DELETE FROM orders RETURNING *) SELECT * FROM gone", "DELETE"),
        ("SELECT * INTO backup FROM orders", "SELECT INTO"),
        ("SELECT * FROM orders FOR UPDATE", "locking"),
        ("COPY orders TO '/tmp/out.csv'", "COPY"),
        ("SET statement_timeout = 0", "SET"),
        ("BEGIN", "transaction"),
        ("SELECT pg_sleep(60)", "pg_sleep"),
        ("SELECT pg_read_file('/etc/passwd')", "pg_read_file"),
        ("SELECT set_config('statement_timeout', '0', false)", "set_config"),
        ("SELECT query_to_xml('DELETE FROM orders', true, true, '')", "query_to_xml"),
        ("SELECT nextval('orders_order_id_seq')", "nextval"),
        ("SELECT pg_logical_emit_message(true, 'x', 'y')", "pg_logical_emit_message"),
        ("SELECT lo_creat(-1)", "lo_creat"),
        ("SELECT * FROM pg_ls_archive_statusdir()", "pg_ls_archive_statusdir"),
        ("SELECT database_to_xml(true, true, '')", "database_to_xml"),
        ("SELECT pg_try_advisory_lock_shared(1)", "pg_try_advisory_lock_shared"),
        ("SELECT * FROM hr.salaries", "not exposed"),
        ("SELECT * FROM orders o JOIN pg_catalog.pg_authid a ON true", "not exposed"),
        ("", "empty"),
        ("   ", "empty"),
    ],
)
def test_rejects_unsafe_sql(sql, reason):
    with pytest.raises(QueryRejected, match=reason):
        validate_select(sql, PUBLIC)


def test_normalizes_and_strips_comments_and_semicolons():
    result = validate_select("SELECT 1 /* hi */ ;", PUBLIC)
    assert result.sql == "SELECT 1"


def test_reports_tables_but_not_cte_names():
    result = validate_select(
        "WITH x AS (SELECT * FROM orders) SELECT * FROM x JOIN public.payments USING (order_id)", PUBLIC
    )
    assert result.tables == ["orders", "public.payments"]


def test_no_schema_allowlist_means_no_schema_check():
    assert validate_select("SELECT * FROM hr.salaries", None).tables == ["hr.salaries"]


def test_function_names_are_case_insensitive():
    with pytest.raises(QueryRejected, match="pg_sleep"):
        validate_select("SELECT PG_SLEEP(1)", PUBLIC)


@pytest.mark.parametrize(
    "sql, ordered",
    [
        ("SELECT * FROM orders ORDER BY order_id", True),
        ("SELECT 1 UNION ALL SELECT 2 ORDER BY 1", True),
        ("(SELECT * FROM orders ORDER BY order_id)", True),
        ("SELECT * FROM orders", False),
        # ORDER BY inside a CTE does not order the outer result.
        ("WITH x AS (SELECT * FROM orders ORDER BY order_id) SELECT * FROM x", False),
    ],
)
def test_reports_whether_the_result_is_ordered(sql, ordered):
    assert validate_select(sql, PUBLIC).ordered is ordered
