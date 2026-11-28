---
description: Add a new MCP tool following the project's rules
---
Add a new MCP tool: $ARGUMENTS

Follow the "Adding a tool" steps in CLAUDE.md exactly:
1. Design first: tool name, arguments, return shape, and the description Claude will read. Explain how it keeps the context window small and how it stays read-only. STOP and wait for my OK.
2. Logic on `Warehouse` in db.py, through `_fetch` only. Any SQL from the model goes through `validate_select`.
3. Register in `build_server` with `annotations=READ_ONLY`.
4. End-to-end tests through the MCP client in tests/test_integration.py, including at least one failure case.
5. Run `ruff check . && ruff format . && pytest`, then `python scripts/build_context_graph.py`.
6. Update the Tools table in README.md.
