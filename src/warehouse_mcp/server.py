"""MCP server: exposes a Postgres warehouse to Claude as four read-only tools."""

import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from .config import Settings
from .db import Warehouse, WarehouseError
from .sql_guard import QueryRejected

INSTRUCTIONS = """\
Read-only access to a Postgres data warehouse.

Work in this order so you never pull more schema or data than you need:
1. list_tables: see what tables exist, with row estimates and descriptions.
2. describe_table: get columns, types, keys and indexes for only the tables you need.
3. explain_query (optional): check the plan and cost of a heavy query first.
4. run_query: run one SELECT. Results are paged; aggregate in SQL instead of
   pulling raw rows. Use ORDER BY when you page through results.

Only single SELECT statements are accepted. Writes, DDL and risky functions are rejected.

When a tool returns an error:
- Read the message. It says what went wrong and what to try next. If you can fix the
  query (add filters, narrow the date range, call list_tables), fix it and retry.
- Retry at most twice. Never retry the same query unchanged.
- If you still cannot get an answer, tell the user plainly: what you were trying to
  find, what failed (quote the error), what you already tried, and what they can do
  (for example: ask an admin for access to a schema).
- Never guess or invent numbers to fill the gap. Say the answer is missing.
"""

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


def _result(data: dict[str, Any]) -> CallToolResult:
    """Compact JSON text plus the same data as structured content.

    Returning a plain dict makes the SDK add a text copy with indent=2, and that
    text is what most clients show the model, so the whitespace costs tokens.
    """
    text = json.dumps(data, separators=(",", ":"), ensure_ascii=False, default=str)
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content=data)


def build_server(settings: Settings) -> MCPServer:
    warehouse = Warehouse(settings)

    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[None]:
        await warehouse.open()
        try:
            yield
        finally:
            await warehouse.close()

    mcp = MCPServer(
        name="safe-warehouse",
        title="Safe Warehouse",
        website_url="https://github.com/AffanBasra/safe-warehouse-mcp",
        instructions=INSTRUCTIONS,
        version="0.1.0",
        lifespan=lifespan,
    )

    async def guarded(coro: Any) -> Any:
        try:
            return await coro
        except (QueryRejected, WarehouseError) as e:
            # ToolError puts the message in front of Claude so it can fix the query.
            raise ToolError(str(e)) from None

    @mcp.tool(annotations=READ_ONLY)
    async def list_tables(
        schema: Annotated[
            str | None, Field(description="Only list this schema. Omit to list all exposed schemas.")
        ] = None,
    ) -> CallToolResult:
        """List the tables and views you can query, with estimated row counts and descriptions.

        Call this first. It is cheap and does not return column details.
        """
        tables = await guarded(warehouse.list_tables(schema))
        return _result({"tables": tables, "count": len(tables)})

    @mcp.tool(annotations=READ_ONLY)
    async def describe_table(
        table: Annotated[
            str, Field(description="Table name, optionally schema-qualified, e.g. 'orders' or 'public.orders'.")
        ],
        schema: Annotated[str | None, Field(description="Schema, if not given in the table name.")] = None,
    ) -> CallToolResult:
        """Get one table's columns (name, type, nullable, description), primary key, foreign keys and indexes.

        Use the foreign keys to work out joins. Only describe the tables you need.
        """
        return _result(await guarded(warehouse.describe_table(table, schema)))

    @mcp.tool(annotations=READ_ONLY)
    async def explain_query(
        query: Annotated[str, Field(description="A single SELECT statement.")],
    ) -> CallToolResult:
        """Show the planner's estimated cost, row count and plan for a SELECT without running it.

        Use before a query that scans large tables or joins many tables.
        """
        return _result(await guarded(warehouse.explain(query)))

    @mcp.tool(annotations=READ_ONLY)
    async def run_query(
        query: Annotated[
            str, Field(description="A single read-only SELECT (CTEs and UNION are fine). No trailing LIMIT needed.")
        ],
        limit: Annotated[
            int | None,
            Field(description=f"Rows per page, 1 to {settings.max_page_size}. Default {settings.default_page_size}."),
        ] = None,
        offset: Annotated[int, Field(description="Row offset for paging. Use next_offset from the previous page.")] = 0,
    ) -> CallToolResult:
        """Run one read-only SELECT and return a page of rows as {columns, rows, has_more, next_offset}.

        The server caps rows per page and enforces a timeout. Prefer GROUP BY and
        aggregates over pulling raw rows, and add ORDER BY when paging.
        """
        page = await guarded(warehouse.run_query(query, limit=limit, offset=offset))
        return _result(page.to_dict())

    return mcp


def main() -> None:
    # stdout is the MCP stdio channel. Anything we log must go to stderr.
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    server = build_server(settings)
    if sys.platform == "win32":
        # psycopg's async mode cannot run on Windows' default ProactorEventLoop.
        anyio.run(server.run_stdio_async, backend_options={"loop_factory": asyncio.SelectorEventLoop})
    else:
        server.run()


if __name__ == "__main__":
    main()
