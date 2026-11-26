# Architecture

How the server works, why it is built this way, and what each choice costs.
For the auto-generated map of every function and test, see [CONTEXT_GRAPH.md](CONTEXT_GRAPH.md).

## The big picture

```mermaid
flowchart LR
    U[User] --> C[Claude]
    C -- "MCP (JSON-RPC over stdio)" --> S[server.py<br/>4 tools]
    S --> W[db.py<br/>Warehouse]
    W --> G[sql_guard.py<br/>validate_select]
    W -- "pool of read-only connections" --> P[(Postgres)]
```

- **Claude** decides which tool to call and writes the SQL.
- **server.py** declares the tools: names, arguments, descriptions. This is the "prompt" Claude reads.
- **db.py** does the work: validation, transactions, paging, output cleanup, audit log.
- **sql_guard.py** is pure logic with no database. Easy to unit test.
- **Postgres** is the final judge. The role it logs in with can only read.

## What happens on one `run_query` call

```mermaid
sequenceDiagram
    autonumber
    participant C as Claude
    participant T as server.run_query (tool)
    participant W as Warehouse.run_query
    participant G as sql_guard.validate_select
    participant P as Postgres

    C->>T: run_query(query, limit, offset)
    T->>W: guarded(warehouse.run_query(...))
    W->>G: validate_select(query, allowed_schemas)
    alt unsafe SQL
        G-->>W: QueryRejected("DELETE is not allowed...")
        W-->>T: raise
        T-->>C: ToolError -> is_error=true + message
    else safe SQL
        G-->>W: ValidatedQuery(normalized sql, tables)
        opt WAREHOUSE_MAX_QUERY_COST > 0
            W->>P: EXPLAIN (FORMAT JSON) ...
            P-->>W: total cost
        end
        W->>P: BEGIN READ ONLY
        W->>P: SET LOCAL statement_timeout, lock_timeout, search_path
        W->>P: SELECT * FROM (<sql>) _q LIMIT n+1 OFFSET m
        P-->>W: rows
        W->>W: has_more = len(rows) > n, make values JSON-safe, truncate cells
        W->>W: audit log line to stderr
        W-->>T: QueryPage
        T-->>C: {columns, rows, has_more, next_offset, ...}
    end
```

## The three safety layers

| Layer | Where | What it stops | Can it be bypassed? |
|---|---|---|---|
| 1. SQL guard | `sql_guard.validate_select` | Writes, DDL, locks, risky functions, other schemas | Yes, if sqlglot parses something differently than Postgres, or a risky function is missing from the deny list. That is why layers 2 and 3 exist. |
| 2. Read-only transaction | `Warehouse._configure` + `Warehouse._fetch` | Any write, even one the guard missed. Long queries. | Only by code that skips `_fetch`. Rule: all DB access goes through `_fetch`. |
| 3. Read-only role | `db/init/03_readonly_role.sql` | Reading or writing anything not granted | Only by a DBA granting more. This is the real boundary. |

**Why keep layer 1 if layer 3 is the real boundary?** Error quality. Without it, Claude gets "permission denied for table orders" or "cannot execute DELETE in a read-only transaction". With it, Claude gets "DELETE is not allowed. This server is read-only." and does not keep retrying.

**Why a deny list for functions instead of an allow list?** An allow list is safer but would block hundreds of normal functions (`date_trunc`, `coalesce`, `percentile_cont`...) until someone adds them. The deny list is a usability trade-off that layers 2 and 3 cover. Switching to an allow list is a good exercise (see [KNOWN_ISSUES.md](KNOWN_ISSUES.md)).

## Key design decisions

### Lazy schema discovery
`list_tables` returns names and row estimates only. `describe_table` returns columns for one table. Claude pulls detail only where it needs it.
**Why:** a real warehouse can have thousands of tables. Dumping the full schema into the prompt wastes tokens and makes Claude worse at picking the right table.

### Row cap enforced by Postgres, not by Claude
The query is wrapped: `SELECT * FROM (<query>) AS _q LIMIT n+1 OFFSET m`.
**Why:** you cannot trust the model to always add `LIMIT`. Fetching `n+1` rows tells us if another page exists without a separate `COUNT(*)`.
**Cost:** `OFFSET` re-runs the query for each page, and without `ORDER BY` page order is not guaranteed. Fine for exploration, not for exporting millions of rows.

### Re-render SQL from the AST
`validate_select` returns `tree.sql(...)`, not the original text.
**Why:** the SQL that runs is exactly the SQL that was checked. Comments and trailing semicolons are gone, so wrapping it in a subquery cannot break.

### Errors are written for Claude
`QueryRejected` and `WarehouseError` messages say what to do next ("Add filters", "Call list_tables"). `server.guarded` converts them to `ToolError`.
**Why:** in MCP SDK v2, only `ToolError` messages reach the model. Any other exception shows Claude a generic "Error executing tool". A good message lets Claude fix itself in one retry.

### Async + connection pool
Tools are `async`, using `psycopg_pool.AsyncConnectionPool`.
**Why:** Claude often fires several tool calls in parallel. A pool reuses connections and caps how many the server opens (`WAREHOUSE_POOL_MAX_SIZE`), so it cannot flood the database.

### Settings are a frozen dataclass from env vars
**Why:** MCP clients pass config as env vars in their JSON config. Frozen means nothing changes a limit at runtime.

### stdout is sacred
With the stdio transport, stdout carries the JSON-RPC protocol. One stray `print()` breaks the connection. All logging goes to stderr.

## Where to extend

| You want to... | Touch |
|---|---|
| Add a tool | `db.py` (logic through `_fetch`) + `server.py` (register) + tests. See `CLAUDE.md`. |
| Support BigQuery / Snowflake | Pull a `Backend` interface out of `Warehouse`. Guard needs `read="bigquery"` dialect. Cost check becomes a dry run. |
| Mask PII columns | `run_query` after fetch, using a column deny list from settings. Better: expose views instead of tables. |
| Serve a team over HTTP | `mcp.run(transport="streamable-http")` + auth. Needs per-user identity in the audit log. |
