# CLAUDE.md

Context for Claude Code when working in this repo.

## What this is

A read-only MCP server (Python, `mcp` SDK v2) that exposes a Postgres warehouse to Claude through four tools: `list_tables`, `describe_table`, `explain_query`, `run_query`. The whole point of the project is safety, so treat any change that weakens a safety layer as a breaking change.

## Commands

```bash
docker compose up -d db                      # demo warehouse on localhost:5432
pip install -e ".[dev]"
ruff check . && ruff format .
WAREHOUSE_TEST_DSN=postgresql://claude_readonly:readonly_dev_only@localhost:5432/shop pytest
```

Without `WAREHOUSE_TEST_DSN`, only the unit tests in `tests/test_sql_guard.py` run.

## Architecture rules

- Three safety layers, in order: `sql_guard.validate_select` -> `READ ONLY` transaction in `db.Warehouse._fetch` -> `claude_readonly` DB role. Never remove a layer to make something work. Layer 3 is the real boundary.
- All DB access goes through `Warehouse._fetch`. Do not open connections elsewhere; that is where the timeout, read-only mode and search_path are set.
- Run `validate_select` on any SQL that came from the model. Use the `sql` it returns (normalized, comments stripped), never the raw input.
- Errors meant for Claude are `QueryRejected` or `WarehouseError`; `server.guarded` turns them into `ToolError`. Any other exception shows Claude only a generic failure, so wrap expected failures.
- Error messages should tell Claude what to do next ("add filters", "call list_tables").
- stdout is the MCP channel. Log only to stderr.
- `limit`/`offset` are validated ints before they are put into SQL with `sql.Literal`. Keep it that way.

## MCP SDK v2 notes

- Server class is `mcp.server.mcpserver.MCPServer` (v1's `FastMCP` is gone).
- Do not add `from __future__ import annotations` to `server.py`: the tool signatures use closures in `Annotated[...]` and must be evaluated eagerly.
- Tests use the in-memory client: `async with mcp.Client(build_server(settings)) as client`.

## Adding a tool

1. Implement it on `Warehouse` in `db.py`, going through `_fetch`.
2. Register it in `build_server` with `annotations=READ_ONLY` and a description written for Claude.
3. Add an end-to-end test in `tests/test_integration.py` through the MCP client.
4. If it accepts SQL, add guard cases to `tests/test_sql_guard.py`.

## Demo data

`db/init/02_seed.sql` is deterministic (`setseed(0.42)`). The planted incident: Oct 14-17 2026, Android 5.2.0 card payments via `paygate` fail with `3ds_timeout`. `test_finds_the_planted_incident` depends on it, so update that test if you change the seed.
