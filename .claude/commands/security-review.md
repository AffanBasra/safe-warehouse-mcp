---
description: Attack the server and look for ways past the safety layers
---
Act as a security reviewer for this MCP server. Goal: find a way for the model to write data, read a schema it should not, or overload the database.

1. Read docs/ARCHITECTURE.md (safety layers) and src/warehouse_mcp/sql_guard.py.
2. List at least 10 attack queries a malicious or confused model might send. Include Postgres-specific tricks.
3. For each, predict which layer stops it, then actually check: run it through `validate_select` in Python, and against the database if WAREHOUSE_TEST_DSN is set.
4. Report a table: attack, expected layer, actual result, and whether any layer let it through.
5. For anything that got past layer 1, propose a guard fix plus a test in tests/test_sql_guard.py. Do not apply fixes until I approve.
