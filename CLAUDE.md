# CLAUDE.md

Context for Claude Code when working in this repo.

## What this is

A read-only MCP server (Python, `mcp` SDK v2) that exposes a Postgres warehouse to Claude through four tools: `list_tables`, `describe_table`, `explain_query`, `run_query`. The whole point of the project is safety, so treat any change that weakens a safety layer as a breaking change.

## Who you are working with

Affan, a data engineer learning to be a Forward Deployed Engineer. He uses this repo to learn, not just to ship. When he asks how something works, explain in plain, simple English before changing code. Prefer small steps and show your reasoning. Keep replies short.

## How to work

Four principles from [andrej-karpathy-skills](https://github.com/forrestchang/andrej-karpathy-skills) (by Forrest Chang, based on Andrej Karpathy's notes on LLM coding pitfalls):

1. **Think before coding.** Don't assume. Don't hide confusion. Surface tradeoffs. If unsure, ask; if a simpler approach exists, say so.
2. **Simplicity first.** Minimum code that solves the problem. No features, abstractions or config that weren't asked for. No new files without asking.
3. **Surgical changes.** Touch only what you must. Don't "improve" adjacent code, comments or formatting. Mention unrelated dead code, don't delete it.
4. **Goal-driven execution.** Define success criteria and loop until verified. "Fix the bug" means: write a test that reproduces it, then make it pass.

## Map of the repo (read these before exploring blindly)

- `docs/context-graph.json`: every module, function, tool, test, DB table and safety layer, with `calls`, `tests`, `imports`, `foreign_key` edges. Generated from the code. Use it to answer "what calls X" and "what tests cover X" before grepping.
- `docs/CONTEXT_GRAPH.md`: the same graph as Mermaid diagrams plus a test coverage table.
- `docs/ARCHITECTURE.md`: request flow, safety layers, design decisions and their trade-offs.
- `docs/CODE_TOUR.md`: reading order for a human.
- `docs/KNOWN_ISSUES.md`: confirmed bugs and feature ideas, numbered. Refer to them by number.
- `docs/LEARNING_PATH.md`: Affan's study plan and self-check questions.

After any change to `src/` or `tests/`, run `python scripts/build_context_graph.py` so the graph stays current.

Slash commands in `.claude/commands/`: `/tour`, `/explain <thing>`, `/fix-issue <n>`, `/add-tool <idea>`, `/security-review`, `/refresh-graph`.

## Commands

```bash
docker compose up -d db                      # demo warehouse on localhost:5433
pip install -e ".[dev]"
ruff check . && ruff format .
WAREHOUSE_TEST_DSN=postgresql://claude_readonly:readonly_dev_only@localhost:5433/shop pytest
git archive --format=zip -o dist/safe-warehouse-mcp.zip HEAD .claude-plugin pyproject.toml README.md LICENSE NOTICE src   # plugin zip for manual upload (users normally install from the marketplace: .claude-plugin/marketplace.json)
npx @anthropic-ai/mcpb pack . dist/safe-warehouse-mcp.mcpb   # MCP bundle for other apps
# Keep the version the same in pyproject.toml, .claude-plugin/plugin.json, manifest.json, src/warehouse_mcp/__init__.py and server.py.
```

Without `WAREHOUSE_TEST_DSN`, only the unit tests in `tests/test_sql_guard.py` run.

## Architecture rules

- Three safety layers, in order: `sql_guard.validate_select` -> `READ ONLY` transaction in `db.Warehouse._fetch` -> `claude_readonly` DB role. Never remove a layer to make something work. Layer 3 is the real boundary.
- All DB access goes through `Warehouse._fetch`. Do not open connections elsewhere; that is where the timeout, read-only mode and search_path are set. One exception: `Warehouse._check_can_log_in` logs in once at startup to turn login failures into clear errors. It runs no SQL; keep it that way.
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
