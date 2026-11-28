# Known issues and starter tasks

Real bugs and gaps, left in on purpose as practice. Each one was reproduced against the demo database.
Fix them one at a time with Claude Code: write a failing test first, then the fix.

Difficulty: 🟢 small · 🟡 medium · 🔴 larger

---

## Bugs

### 1. ✅ FIXED: `describe_table` breaks when the schema is given twice
**Fixed:** `_split_table_name` always splits a dotted name, and raises "Conflicting schemas" if `schema=` disagrees. Tests: `test_describe_table_accepts_schema_in_both_places`, `test_describe_table_rejects_conflicting_schemas`.

```python
await wh.describe_table("public.orders", schema="public")
# WarehouseError: Table public.public.orders not found.
```
**Where:** `Warehouse._split_table_name`. It only splits on `.` when `schema is None`.
**Fix idea:** always split a dotted name; if both are given and they disagree, raise a clear error.

### 2. ✅ FIXED: Big numbers lose precision
**Fixed:** `_to_json_safe` keeps a `Decimal` as a float only when it round-trips exactly, otherwise returns the exact digits as a string. Test: `test_big_numerics_keep_every_digit`.

```python
await wh.run_query("SELECT 12345678901234567.89::numeric AS big")
# rows: [[1.2345678901234568e+16]]   (the .89 is gone)
```
**Where:** `_to_json_safe` turns every `Decimal` into a `float`. For money, this is a real problem.
**Fix idea:** keep `float` when it round-trips exactly, otherwise return the string. Add a test with a 20-digit numeric.

### 3. ✅ FIXED: Table names are case-sensitive
**Fixed:** `_split_table_name` follows Postgres: unquoted parts fold to lowercase, `"Quoted"` parts keep their case (`_ident`). Tests: `test_describe_table_folds_unquoted_names_like_postgres`, `test_describe_table_keeps_case_of_quoted_names`. Still open: a quoted name containing a dot (`"my.table"`) is split in the wrong place.

```python
await wh.describe_table("Orders")
# WarehouseError: Table public.Orders not found.
```
**Where:** `_split_table_name` lowercases the schema but not the table. Postgres folds unquoted names to lowercase.
**Fix idea:** lowercase unless the user passed a quoted name like `'"MixedCase"'`. Check what Postgres does with quoted identifiers first.

---

## Gaps and limitations

### 4. ✅ FIXED: Paging without `ORDER BY` is not stable
**Fixed:** `validate_select` reports `ordered`; `run_query` rejects `offset > 0` when the outer query has no `ORDER BY`. Tests: `test_reports_whether_the_result_is_ordered`, `test_paging_without_order_by_is_rejected`. Not fixed: each page still re-runs the query (keyset paging would fix that).

`OFFSET` paging on an unordered query can return rows twice or skip them. Each page also re-runs the whole query.
**Options:** reject `offset > 0` when the query has no `ORDER BY` (easy to detect in the AST), or add keyset paging.

### 5. ✅ FIXED (mitigated): Function deny list will always be incomplete
**Fixed:** the guard also denies whole families by prefix (`pg_ls_`, `lo_`, `pg_replication_`...) and `*_to_xml*`. `test_guard_blocks_every_risky_function_this_postgres_has` asks the live Postgres for risky functions and fails if any gets through, so a Postgres upgrade is checked. Extensions with new names still need adding by hand; layers 2 and 3 still back this up.

New Postgres versions and extensions add functions (`pg_logical_emit_message`, `adminpack`'s `pg_file_write`...). Layers 2 and 3 cover this, but the error Claude sees is worse.
**Option:** switch to an allow list of safe function families and measure how many normal analytics queries break.

### 16. ✅ FIXED: Hidden table names leak through the system catalog
`SELECT ... FROM pg_class` (or `pg_attribute`, `pg_stat_all_tables`, `16384::regclass`, `to_regclass(...)`) showed that `hr.salaries` exists with column `salary_usd`. The data itself was always protected by the role (layer 3), but names can be sensitive.
**Fixed:** the guard rejects unqualified `pg_*` relations, casts to `reg*` types, and object-lookup functions (`to_reg*`, `has_*`, `pg_get_*`, `obj_description`, size functions), and points Claude to `list_tables` / `describe_table`. Tests: `test_rejects_system_catalog_lookups`, `test_hidden_table_names_do_not_leak_through_the_catalog`. Limit: this is layer 1 only. A full fix keeps sensitive schemas in a separate database.

### 6. ✅ FIXED: Audit log may contain sensitive values
**Fixed:** `_audit` logs `redact_literals(sql)`: every literal becomes `?`, comments are dropped, raw commands and unparseable SQL are not echoed. Tests: `test_redact_literals_for_logs`, `test_audit_log_does_not_contain_query_values`. Limit: the `error` field holds Postgres's message, which can quote a value (e.g. `invalid input syntax for type integer: "abc"`).

`_audit` logs the full SQL. A query like `WHERE email = 'jane@client.com'` puts customer data in logs.
**Option:** log a normalized form with literals replaced by `?` (sqlglot can do this by transforming `exp.Literal` nodes).

### 7. ✅ FIXED: Output JSON is pretty-printed
**Fixed:** for a `dict` return, the SDK adds a text copy made with `indent=2`, and that text is what most clients show the model. Tools now return a `CallToolResult` with compact JSON text plus the same `structured_content` (`server._result`). A 20-row `orders` page went from 3005 to 1751 characters (41% smaller). Test: `test_tool_results_are_compact_json`.

Structured results are sent indented, which costs tokens on big pages.
**Investigate:** how the MCP SDK v2 serializes structured output, and whether returning compact JSON text is better.

### 8. ✅ FIXED: Cost check runs two queries
**Fixed:** `_fetch(..., cost_check=sql)` runs `EXPLAIN` and the query in the same transaction and raises `QueryTooExpensive` if the estimate is over the limit. Test: `test_cost_check_and_query_run_in_one_transaction`.

With `WAREHOUSE_MAX_QUERY_COST` on, `run_query` runs `EXPLAIN` then the query, each in its own transaction.
**Option:** run both in one `_fetch`-style transaction.

### 9. ✅ FIXED: Dockerfile and docker compose `mcp` service are untested
**Fixed:** ran both against Docker Desktop. The image builds, an MCP client gets answers over `docker compose run -T mcp`, `hr` is blocked, logs stay on stderr. Added `LICENSE`/`NOTICE` to the image (Apache 2.0 requires them). CI now builds the image and starts it; a bad DSN exits 1.
They were written without a Docker daemon. Run `docker compose --profile mcp run --rm -T mcp` and fix whatever breaks.

---

## Feature ideas (portfolio upgrades)

| # | Feature | Why a hiring manager cares |
|---|---|---|
| 10 🟡 | `sample_rows(table, n<=10)` tool | Claude understands data faster from 5 real rows than from column types |
| 11 🟡 | PII masking: mask columns matching `email`, `phone`, `ssn` in results | Every enterprise asks for this |
| 12 🟡 | Metric definitions as MCP resources (`revenue = sum(total_amount) where status='completed'`) | Stops Claude inventing its own revenue formula |
| 13 🔴 | BigQuery backend with dry-run cost (bytes billed) | Shows the design generalizes beyond Postgres |
| 14 🔴 | Streamable HTTP transport + OAuth + per-user audit | How this would really be deployed for a team |
| 15 🟡 | Eval set: 20 business questions with expected answers, scored automatically | Proves Claude + this server actually gets answers right |
| 17 ✅ | DONE: `.claude-plugin/plugin.json` for Claude Desktop's plugin upload (zip via `git archive`), plus `manifest.json` + `.mcpbignore` for `.mcpb` bundles. Both run the server with `uv`. Package as a Claude Desktop Extension (`.mcpb`) with a `manifest.json` (`author`: name + GitHub URL), bundled Python deps, one-click install | Shows "by Affan Ahmad Basra" instead of "Unknown developer"; how real users would install it |
