# Code tour

Read the code in this order. Each stop says what to look at and what concept it teaches.
Line numbers drift as you edit; search for the function name if they are off.

Total: about 700 lines of Python and 200 lines of SQL. Budget 2 to 3 hours.

---

## Stop 1: `src/warehouse_mcp/config.py` (5 min)

**Look at:** `Settings` and `Settings.from_env`.

**Concepts:**
- `@dataclass(frozen=True)`: an immutable settings object. Try `settings.max_page_size = 999` and see it fail.
- Fail fast: a bad env var raises `SystemExit` at startup with a clear message, not a confusing error mid-query.
- `allowed_schemas` is a `frozenset`: fast `in` checks, and immutable.

**Try:** run `python -m warehouse_mcp` with `WAREHOUSE_MAX_PAGE_SIZE=abc` set. Read the error. Then read where settings come from: environment variables, then `~/.safe-warehouse-mcp.env`, then the demo default.

---

## Stop 2: `src/warehouse_mcp/sql_guard.py` (30 min, the most important file)

**Look at:** `_FORBIDDEN_NODES`, `DENIED_FUNCTIONS`, then `validate_select` top to bottom.

**Concepts:**
- **Parsing vs string matching.** A regex like `if "DELETE" in sql` fails on `WITH x AS (DELETE ...)`, on comments, and on column names like `is_deleted`. An AST (abstract syntax tree) understands structure.
- **Walking the whole tree.** `for node in tree.walk()` visits every node, so a `DELETE` hidden in a CTE is caught even though the root is a `SELECT`.
- **`isinstance` on node types.** sqlglot turns each SQL construct into a Python class: `exp.Select`, `exp.Delete`, `exp.Table`, `exp.Func`.
- **CTE names are not tables.** `WITH x AS (...) SELECT * FROM x` has a `Table` node named `x`. The code skips CTE names so it does not report fake tables.

**Try in a Python shell:**
```python
import sqlglot

tree = sqlglot.parse_one("WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x", read="postgres")
print(repr(tree))  # see the tree
print([type(n).__name__ for n in tree.walk()])
```

**Then read:** `tests/test_sql_guard.py`. Every rejection case there is an attack someone could try.

---

## Stop 3: `src/warehouse_mcp/db.py` (45 min)

Read in this order:

1. **`Warehouse.__init__` and `_configure`.** The pool is created closed (`open=False`) and opened in the server lifespan. `_configure` runs on every new connection: `autocommit=True` + `read_only=True` means every `conn.transaction()` starts as `BEGIN READ ONLY`.
2. **`_fetch`.** The single door to the database. Inside one transaction: set timeouts, pin `search_path`, run the query. Then the `except` ladder turns Postgres errors into short messages for Claude.
   - `sql.SQL`, `sql.Identifier`, `sql.Literal` are psycopg's safe way to build SQL. `Identifier` quotes names, `Literal` quotes values. Never use f-strings with user input.
   - `SET LOCAL` only lasts until the transaction ends, so settings never leak to the next query on a reused connection.
3. **`list_tables` and `describe_table`.** Plain catalog queries on `pg_class`, `pg_attribute`, `pg_constraint`. `has_table_privilege(c.oid, 'SELECT')` hides tables the role cannot read.
4. **`run_query`.** Validate, optional cost check, wrap in `LIMIT n+1 OFFSET m`, fetch, clean values, audit. Note `limit + 1`: the trick for `has_more`.
5. **`_to_json_safe`.** Postgres returns `Decimal`, `datetime`, `UUID`, `bytes`. JSON knows none of them. (There is a real bug here; see KNOWN_ISSUES.)
6. **`explain`.** `EXPLAIN (FORMAT JSON)` gives the planner's estimate without running the query. `walk` flattens the plan tree into readable lines.

---

## Stop 4: `src/warehouse_mcp/server.py` (20 min)

**Look at:** `INSTRUCTIONS`, `build_server`, the four `@mcp.tool` functions, `guarded`, `main`.

**Concepts:**
- **Tool descriptions are prompts.** The docstring and the `Field(description=...)` on each argument are what Claude reads to decide how to call the tool. Changing them changes Claude's behaviour.
- **`ToolAnnotations(read_only_hint=True)`** tells clients the tool is safe, so they may skip confirmation prompts.
- **Factory function.** `build_server(settings)` builds a fresh server. Tests call it with test settings; `main` calls it with env settings. No global state.
- **Lifespan.** Opens the pool when the server starts and closes it when it stops.
- **`guarded`.** The one place expected errors become `ToolError`.
- **Why no `from __future__ import annotations`:** the `Field` descriptions use `settings` from the closure. Postponed annotations would be evaluated later, in module scope, where `settings` does not exist.

---

## Stop 5: `db/init/*.sql` (15 min)

- `01_schema.sql`: note the `COMMENT ON` lines. They show up in `describe_table`, so Claude gets documentation for free. Ask yourself: what comments would a real client's warehouse need?
- `02_seed.sql`: `setseed(0.42)` makes `random()` deterministic, so tests can assert exact findings. Find the planted incident (search `paygate`).
- `03_readonly_role.sql`: layer 3. Note `ALTER DEFAULT PRIVILEGES` (future tables get SELECT too) and `default_transaction_read_only = on`.

---

## Stop 6: `tests/` (20 min)

- `conftest.py`: `requires_db` skips integration tests when no database is set. `make_settings` builds settings with small limits so tests run fast.
- `test_integration.py`: tests go through a real MCP `Client`, the same path Claude uses. Read the last two tests: they bypass the guard on purpose to prove layers 2 and 3 work alone.

---

## Stop 7: run it yourself

```bash
docker compose up -d db
pip install -e ".[dev]"
export WAREHOUSE_TEST_DSN=postgresql://claude_readonly:readonly_dev_only@localhost:5433/shop
pytest -v
```

Then connect Claude Desktop (README) and watch the audit log on stderr while you ask questions.
