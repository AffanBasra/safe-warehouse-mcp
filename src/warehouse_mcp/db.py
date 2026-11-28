"""Database access. Every query runs inside a READ ONLY transaction with a
statement timeout and a pinned search_path."""

from __future__ import annotations

import datetime as dt
import decimal
import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg_pool import AsyncConnectionPool

from .config import Settings
from .sql_guard import QueryRejected, redact_literals, validate_select

audit = logging.getLogger("warehouse_mcp.audit")

_RELKIND = {
    "r": "table",
    "p": "partitioned table",
    "v": "view",
    "m": "materialized view",
    "f": "foreign table",
}


class WarehouseError(RuntimeError):
    """A database-side failure with a message that is safe to show Claude."""


class QueryTooExpensive(WarehouseError):
    """The planner's cost estimate is over WAREHOUSE_MAX_QUERY_COST."""

    def __init__(self, cost: float, limit: int):
        super().__init__(
            f"Estimated cost {cost:.0f} is over the limit of {limit}. Add filters or aggregate before returning rows."
        )
        self.cost = cost


def _first_fatal(text: str) -> str:
    """Pull 'password authentication failed for user "x"' out of a long libpq error."""
    for line in text.splitlines():
        if "FATAL:" in line:
            return line.split("FATAL:", 1)[1].strip()
    return text.splitlines()[0].strip() if text else "unknown error"


def _ident(part: str) -> str:
    """Postgres rule: "Quoted" keeps its case, unquoted folds to lowercase."""
    part = part.strip()
    if len(part) >= 2 and part.startswith('"') and part.endswith('"'):
        return part[1:-1]
    return part.lower()


@dataclass
class QueryPage:
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    offset: int
    has_more: bool
    next_offset: int | None
    elapsed_ms: int
    truncated_cells: int

    def to_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def _to_json_safe(value: Any, max_chars: int) -> tuple[Any, bool]:
    """Convert a DB value to something JSON can hold. Returns (value, was_truncated)."""
    if value is None or isinstance(value, (bool, int)):
        return value, False
    if isinstance(value, float):
        return value, False
    if isinstance(value, decimal.Decimal):
        # Keep a float only if it round-trips exactly; otherwise send the exact
        # digits as a string, so money like 12345678901234567.89 keeps its cents.
        if value.is_finite() and decimal.Decimal(repr(float(value))) == value:
            return float(value), False
        return str(value), False
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat(), False
    if isinstance(value, dt.timedelta):
        return str(value), False
    if isinstance(value, uuid.UUID):
        return str(value), False
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>", False
    if isinstance(value, (dict, list)):
        text = json.dumps(value, default=str)
        if len(text) > max_chars:
            return text[:max_chars] + "...", True
        return value, False
    text = str(value)
    if len(text) > max_chars:
        return text[:max_chars] + "...", True
    return text, False


class Warehouse:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.pool = AsyncConnectionPool(
            settings.dsn,
            min_size=1,
            max_size=settings.pool_max_size,
            open=False,
            configure=self._configure,
            kwargs={"application_name": "safe-warehouse-mcp", "connect_timeout": 10},
        )

    @staticmethod
    async def _configure(conn: psycopg.AsyncConnection) -> None:
        # autocommit=True means nothing runs outside an explicit transaction()
        # block, and read_only=True makes psycopg open those as BEGIN READ ONLY.
        await conn.set_autocommit(True)
        await conn.set_read_only(True)

    async def open(self) -> None:
        await self._check_can_log_in()
        await self.pool.open(wait=True, timeout=30)

    async def _check_can_log_in(self) -> None:
        """Log in once before the pool starts, so a bad DSN fails fast with a clear reason.

        The pool hides the real error: it retries quietly and raises a generic
        PoolTimeout after 30 s. This is the one connection opened outside
        _fetch. It runs no SQL, it only logs in and out.
        """
        info = conninfo_to_dict(self.settings.dsn)
        host, port = info.get("host") or "localhost", info.get("port") or "5432"
        try:
            conn = await psycopg.AsyncConnection.connect(self.settings.dsn, connect_timeout=10)
        except psycopg.OperationalError as e:
            text = str(e)
            if "password authentication failed" in text or "does not exist" in text:
                raise WarehouseError(
                    f"Login to {host}:{port} failed: {_first_fatal(text)}. "
                    f"If the user and password are right, another Postgres may be listening on port {port}. "
                    f"Check with `netstat -ano | findstr :{port}` (Windows) or `lsof -i :{port}` (Mac/Linux), "
                    "then stop that server or point WAREHOUSE_DSN at a different port."
                ) from None
            if "Connection refused" in text or "timeout expired" in text:
                raise WarehouseError(
                    f"Nothing answered at {host}:{port}. Is the database running? "
                    "For the demo warehouse: `docker compose up -d db`. "
                    "For your own database: set WAREHOUSE_DSN in ~/.safe-warehouse-mcp.env."
                ) from None
            raise WarehouseError(f"Could not connect to {host}:{port}: {_first_fatal(text)}.") from None
        await conn.close()

    async def close(self) -> None:
        await self.pool.close()

    # ------------------------------------------------------------------ helpers

    async def _fetch(
        self, query: sql.Composable | str, params: Any = None, *, cost_check: sql.Composable | None = None
    ) -> tuple[list[str], list[tuple]]:
        """Run one statement in a locked-down read-only transaction.

        With `cost_check`, first EXPLAIN that SQL in the same transaction and
        raise QueryTooExpensive if its cost is over max_query_cost.
        """
        schemas = sql.SQL(", ").join(sql.Identifier(s) for s in sorted(self.settings.allowed_schemas))
        async with self.pool.connection() as conn:
            try:
                async with conn.transaction(), conn.cursor() as cur:
                    await cur.execute(
                        sql.SQL("SET LOCAL statement_timeout = {}").format(
                            sql.Literal(f"{self.settings.statement_timeout_ms}ms")
                        )
                    )
                    await cur.execute("SET LOCAL lock_timeout = '2s'")
                    await cur.execute(sql.SQL("SET LOCAL search_path = {}").format(schemas))
                    if cost_check is not None:
                        await cur.execute(sql.SQL("EXPLAIN (FORMAT JSON) ") + cost_check)
                        cost = (await cur.fetchone())[0][0]["Plan"]["Total Cost"]
                        if cost > self.settings.max_query_cost:
                            raise QueryTooExpensive(cost, self.settings.max_query_cost)
                    await cur.execute(query, params)
                    columns = [d.name for d in cur.description] if cur.description else []
                    rows = await cur.fetchall() if cur.description else []
                    return columns, rows
            except psycopg.errors.QueryCanceled:
                raise WarehouseError(
                    f"Query exceeded the {self.settings.statement_timeout_ms} ms timeout. "
                    "Add filters, aggregate first, or narrow the date range."
                ) from None
            except psycopg.errors.ReadOnlySqlTransaction:
                raise WarehouseError("Write blocked by the read-only transaction.") from None
            except psycopg.errors.InsufficientPrivilege as e:
                raise WarehouseError(f"Permission denied: {e.diag.message_primary}") from None
            except psycopg.Error as e:
                msg = e.diag.message_primary or str(e)
                hint = f" Hint: {e.diag.message_hint}" if e.diag.message_hint else ""
                raise WarehouseError(f"Database error: {msg}.{hint}") from None

    def _split_table_name(self, table: str, schema: str | None) -> tuple[str, str]:
        table = table.strip()
        if "." in table:
            given, table = (_ident(p) for p in table.split(".", 1))
            if schema is not None and _ident(schema) != given:
                raise WarehouseError(
                    f"Conflicting schemas: the table name says '{given}' but schema='{schema}'. "
                    "Give the schema in one place only."
                )
            schema = given
        else:
            table = _ident(table)
            schema = _ident(schema) if schema is not None else self._default_schema()
        if schema not in self.settings.allowed_schemas:
            raise WarehouseError(
                f"Schema '{schema}' is not exposed. Allowed: {', '.join(sorted(self.settings.allowed_schemas))}."
            )
        return schema, table

    def _default_schema(self) -> str:
        return "public" if "public" in self.settings.allowed_schemas else min(self.settings.allowed_schemas)

    # -------------------------------------------------------------------- tools

    async def list_tables(self, schema: str | None = None) -> list[dict[str, Any]]:
        schemas = sorted(self.settings.allowed_schemas)
        if schema:
            schema = schema.lower()
            if schema not in self.settings.allowed_schemas:
                raise WarehouseError(f"Schema '{schema}' is not exposed. Allowed: {', '.join(schemas)}.")
            schemas = [schema]
        _, rows = await self._fetch(
            """
            SELECT n.nspname, c.relname, c.relkind,
                   CASE WHEN c.reltuples < 0 THEN NULL ELSE c.reltuples::bigint END,
                   obj_description(c.oid, 'pg_class')
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = ANY(%s)
              AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
              AND NOT c.relispartition
              AND has_table_privilege(c.oid, 'SELECT')
            ORDER BY n.nspname, c.relname
            """,
            (schemas,),
        )
        return [
            {
                "schema": s,
                "table": t,
                "kind": _RELKIND.get(k, k),
                "estimated_rows": est,
                "description": comment,
            }
            for s, t, k, est, comment in rows
        ]

    async def describe_table(self, table: str, schema: str | None = None) -> dict[str, Any]:
        schema, name = self._split_table_name(table, schema)
        _, found = await self._fetch(
            """
            SELECT c.oid, c.relkind,
                   CASE WHEN c.reltuples < 0 THEN NULL ELSE c.reltuples::bigint END,
                   obj_description(c.oid, 'pg_class')
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relname = %s
              AND has_table_privilege(c.oid, 'SELECT')
            """,
            (schema, name),
        )
        if not found:
            raise WarehouseError(f"Table {schema}.{name} not found. Call list_tables to see what exists.")
        oid, relkind, est_rows, comment = found[0]

        _, cols = await self._fetch(
            """
            SELECT a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
                   pg_get_expr(d.adbin, d.adrelid), col_description(a.attrelid, a.attnum)
            FROM pg_catalog.pg_attribute a
            LEFT JOIN pg_catalog.pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY a.attnum
            """,
            (oid,),
        )
        _, cons = await self._fetch(
            """
            SELECT contype, pg_get_constraintdef(oid)
            FROM pg_catalog.pg_constraint
            WHERE conrelid = %s AND contype IN ('p', 'f', 'u')
            ORDER BY contype, conname
            """,
            (oid,),
        )
        _, idx = await self._fetch(
            "SELECT indexdef FROM pg_catalog.pg_indexes WHERE schemaname = %s AND tablename = %s ORDER BY indexname",
            (schema, name),
        )
        kind_label = {"p": "primary_key", "f": "foreign_keys", "u": "unique"}
        constraints: dict[str, list[str]] = {"primary_key": [], "foreign_keys": [], "unique": []}
        for contype, definition in cons:
            constraints[kind_label[contype]].append(definition)

        return {
            "schema": schema,
            "table": name,
            "kind": _RELKIND.get(relkind, relkind),
            "estimated_rows": est_rows,
            "description": comment,
            "columns": [
                {"name": n, "type": t, "nullable": nullable, "default": default, "description": c}
                for n, t, nullable, default, c in cols
            ],
            **constraints,
            "indexes": [r[0] for r in idx],
        }

    async def explain(self, query: str) -> dict[str, Any]:
        validated = self._validate(query)
        _, rows = await self._fetch(sql.SQL("EXPLAIN (FORMAT JSON) ") + sql.SQL(validated.sql))  # type: ignore[arg-type]
        plan = rows[0][0][0]["Plan"]

        def walk(node: dict[str, Any], depth: int = 0) -> list[str]:
            label = node["Node Type"]
            if node.get("Relation Name"):
                label += f" on {node['Relation Name']}"
            if node.get("Index Name"):
                label += f" using {node['Index Name']}"
            lines = [f"{'  ' * depth}{label} (cost={node['Total Cost']:.0f}, rows={node['Plan Rows']})"]
            for child in node.get("Plans", []):
                lines.extend(walk(child, depth + 1))
            return lines

        return {
            "total_cost": plan["Total Cost"],
            "estimated_rows": plan["Plan Rows"],
            "plan": walk(plan),
            "tables": validated.tables,
        }

    async def run_query(self, query: str, limit: int | None = None, offset: int = 0) -> QueryPage:
        validated = self._validate(query)
        limit = self.settings.default_page_size if limit is None else limit
        if not 1 <= limit <= self.settings.max_page_size:
            raise WarehouseError(f"limit must be between 1 and {self.settings.max_page_size}.")
        if offset < 0:
            raise WarehouseError("offset must be >= 0.")
        if offset > 0 and not validated.ordered:
            raise WarehouseError(
                "Paging (offset > 0) needs an ORDER BY on a unique column, or pages can skip or repeat rows. "
                "Add ORDER BY and run the query again from offset 0."
            )

        # Wrap the validated query so the row cap is enforced by Postgres, not
        # by trusting the model to add LIMIT. Fetch one extra row to know if
        # there is another page. limit/offset are ints we checked above.
        wrapped = sql.SQL("SELECT * FROM ({q}) AS _q LIMIT {lim} OFFSET {off}").format(
            q=sql.SQL(validated.sql),  # type: ignore[arg-type]
            lim=sql.Literal(limit + 1),
            off=sql.Literal(offset),
        )
        # The cost check EXPLAINs the unwrapped query (LIMIT would hide its real
        # cost) in the same transaction as the query itself.
        cost_check = sql.SQL(validated.sql) if self.settings.max_query_cost > 0 else None  # type: ignore[arg-type]
        started = time.perf_counter()
        try:
            columns, rows = await self._fetch(wrapped, cost_check=cost_check)
        except QueryTooExpensive as e:
            self._audit("run_query", validated.sql, "rejected_cost", cost=e.cost)
            raise
        except WarehouseError as e:
            self._audit("run_query", validated.sql, "error", error=str(e))
            raise
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        has_more = len(rows) > limit
        rows = rows[:limit]
        truncated = 0
        safe_rows: list[list[Any]] = []
        for row in rows:
            out = []
            for value in row:
                safe, cut = _to_json_safe(value, self.settings.max_cell_chars)
                truncated += cut
                out.append(safe)
            safe_rows.append(out)

        self._audit("run_query", validated.sql, "ok", rows=len(safe_rows), elapsed_ms=elapsed_ms)
        return QueryPage(
            columns=columns,
            rows=safe_rows,
            row_count=len(safe_rows),
            offset=offset,
            has_more=has_more,
            next_offset=offset + limit if has_more else None,
            elapsed_ms=elapsed_ms,
            truncated_cells=truncated,
        )

    def _validate(self, query: str):
        try:
            return validate_select(query, self.settings.allowed_schemas)
        except QueryRejected as e:
            self._audit("validate", query, "rejected", error=str(e))
            raise

    @staticmethod
    def _audit(tool: str, query: str, status: str, **extra: Any) -> None:
        audit.info(json.dumps({"tool": tool, "status": status, "sql": redact_literals(query), **extra}, default=str))
