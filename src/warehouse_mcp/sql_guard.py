"""Static SQL validation: the first of three safety layers.

This module parses SQL into an AST with sqlglot and rejects anything that is
not a single read-only query. It is a guard rail for the model, not the
security boundary. The real guarantees come from the database layer:

1. sql_guard (this file)   -> rejects writes, DDL, locks, risky functions
2. READ ONLY transaction   -> Postgres refuses writes even if layer 1 misses one
3. Read-only DB role       -> the login can only SELECT on allowed schemas

If you only keep one layer, keep layer 3.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, SqlglotError

# sqlglot logs a warning when it falls back to a raw Command node. We reject
# those anyway, so keep the noise off stderr.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

# Root node types a query is allowed to be.
_ALLOWED_ROOTS: tuple[type[exp.Expression], ...] = (
    exp.Select,
    exp.SetOperation,  # UNION / INTERSECT / EXCEPT
    exp.Subquery,
)

# Node types that must not appear anywhere in the tree. Checking the whole
# tree (not just the root) catches data-modifying CTEs such as
# `WITH x AS (DELETE FROM t RETURNING *) SELECT * FROM x`.
_FORBIDDEN_NODES: dict[type[exp.Expression], str] = {
    exp.Insert: "INSERT",
    exp.Update: "UPDATE",
    exp.Delete: "DELETE",
    exp.Merge: "MERGE",
    exp.Create: "CREATE",
    exp.Drop: "DROP",
    exp.Alter: "ALTER",
    exp.TruncateTable: "TRUNCATE",
    exp.Copy: "COPY",
    exp.Command: "raw command",
    exp.Set: "SET",
    exp.Transaction: "transaction control",
    exp.Commit: "COMMIT",
    exp.Rollback: "ROLLBACK",
    exp.Into: "SELECT INTO",
    exp.Lock: "row locking (FOR UPDATE / FOR SHARE)",
    exp.Grant: "GRANT",
}

# Functions that can sleep, touch the filesystem, reach other servers, change
# settings, or run a SQL string we never got to inspect.
DENIED_FUNCTIONS: frozenset[str] = frozenset(
    {
        # resource abuse
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        # filesystem / server access
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_ls_logdir",
        "pg_ls_waldir",
        "pg_ls_tmpdir",
        "lo_import",
        "lo_export",
        "lo_get",
        "lo_put",
        "lo_from_bytea",
        # other servers
        "dblink",
        "dblink_exec",
        "dblink_connect",
        "dblink_send_query",
        # settings and admin
        "set_config",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_advisory_lock",
        "pg_advisory_xact_lock",
        "pg_try_advisory_lock",
        "pg_notify",
        # state changes
        "nextval",
        "setval",
        # run an arbitrary SQL string (bypasses this whole AST check)
        "query_to_xml",
        "query_to_xml_and_xmlschema",
        "query_to_xmlschema",
        "cursor_to_xml",
        "table_to_xml",
        "table_to_xml_and_xmlschema",
    }
)

# Whole families, so new members (a future pg_ls_* or lo_*) are blocked too.
DENIED_PREFIXES: tuple[str, ...] = (
    "pg_sleep",
    "pg_read",  # files
    "pg_ls_",
    "pg_stat_file",
    "pg_file",
    "lo_",  # large objects
    "dblink",
    "pg_logical_",  # replication and WAL
    "pg_replication_",
    "pg_create_",
    "pg_drop_",
    "pg_copy_",
    "pg_switch_wal",
    "pg_wal_replay",
    "pg_backup",
    "pg_promote",
    "pg_terminate",  # other sessions and server admin
    "pg_cancel",
    "pg_reload",
    "pg_rotate",
    "pg_log_backend",
    "pg_stat_reset",
    "pg_import_",
    "pg_advisory",  # locks
    "pg_try_advisory",
)
DENIED_SUBSTRINGS: tuple[str, ...] = ("_to_xml",)  # query_to_xml, schema_to_xml, database_to_xml...


# Functions that look up database objects by name or OID. They would reveal
# that hidden tables (like hr.salaries) exist, even though their data stays
# protected by the DB role. list_tables / describe_table already filter by privilege.
CATALOG_FUNCTION_PREFIXES: tuple[str, ...] = (
    "to_reg",  # to_regclass, to_regnamespace...
    "has_",  # has_table_privilege, has_schema_privilege...
    "pg_get_",
    "pg_relation_",
    "pg_table_size",
    "pg_total_relation_size",
    "pg_indexes_size",
    "pg_describe_object",
    "pg_identify_object",
    "pg_stat_get_",
    "obj_description",
    "col_description",
    "shobj_description",
)
_USE_TOOLS = "Use list_tables and describe_table to explore the schema."


def _is_denied(name: str) -> bool:
    return name in DENIED_FUNCTIONS or name.startswith(DENIED_PREFIXES) or any(s in name for s in DENIED_SUBSTRINGS)


class QueryRejected(ValueError):
    """Raised when a query fails validation. The message is safe to show Claude."""


@dataclass(frozen=True)
class ValidatedQuery:
    """A query that passed validation, re-rendered from the AST."""

    sql: str
    tables: list[str] = field(default_factory=list)
    ordered: bool = False  # True if the outermost query has ORDER BY


_LITERAL_NODES: tuple[type[exp.Expression], ...] = (
    exp.Literal,
    exp.RawString,  # $$dollar quoted$$
    exp.ByteString,  # E'escaped'
    exp.HexString,
    exp.BitString,
    exp.National,
    exp.UnicodeString,
)


def redact_literals(sql: str) -> str:
    """The query with every literal value replaced by ?, safe to write to logs.

    `WHERE email = 'jane@client.com'` becomes `WHERE email = ?`. Comments are
    dropped too. Raw commands and unparseable SQL are not echoed at all.
    """
    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except SqlglotError:  # logging must never fail, whatever the model sent
        return f"<unparseable SQL, {len(sql)} chars>"
    out = []
    for statement in statements:
        if isinstance(statement, exp.Command):
            out.append(f"{statement.this} <redacted>")  # sqlglot keeps the rest as raw text
            continue
        clean = statement.transform(lambda n: exp.Var(this="?") if isinstance(n, _LITERAL_NODES) else n)
        out.append(clean.sql(dialect="postgres", comments=False))
    return "; ".join(out)


def _function_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.this).lower()
    return node.sql_name().lower()


def validate_select(sql: str, allowed_schemas: frozenset[str] | None = None) -> ValidatedQuery:
    """Validate that `sql` is exactly one read-only SELECT.

    Args:
        sql: The query text from the model.
        allowed_schemas: If given, any table that names a schema explicitly
            must be in this set. Unqualified tables resolve via search_path,
            which the DB layer pins to the allowed schemas.

    Returns:
        ValidatedQuery with normalized SQL (comments and trailing semicolons
        removed) and the list of referenced tables.

    Raises:
        QueryRejected: with a short reason Claude can act on.
    """
    if not sql or not sql.strip():
        raise QueryRejected("Query is empty.")

    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except ParseError as e:
        first = e.errors[0]["description"] if e.errors else str(e)
        raise QueryRejected(f"Could not parse SQL: {first}") from None

    if len(statements) != 1:
        raise QueryRejected(f"Send exactly one statement (got {len(statements)}).")

    tree = statements[0]

    for node in tree.walk():
        for node_type, label in _FORBIDDEN_NODES.items():
            if isinstance(node, node_type):
                raise QueryRejected(f"{label} is not allowed. This server is read-only.")

    if not isinstance(tree, _ALLOWED_ROOTS):
        raise QueryRejected(f"Only SELECT queries are allowed (got {tree.key.upper()}).")

    for func in tree.find_all(exp.Func):
        name = _function_name(func)
        if _is_denied(name):
            raise QueryRejected(f"Function {name}() is not allowed.")
        if name.startswith(CATALOG_FUNCTION_PREFIXES):
            raise QueryRejected(f"Function {name}() looks up database objects and is not allowed. {_USE_TOOLS}")

    # Casting a number to regclass (16384::regclass) turns a guessed OID into a table name.
    for cast in tree.find_all(exp.Cast):
        target = cast.to.sql(dialect="postgres").lower()
        if target.startswith("reg"):
            raise QueryRejected(f"Casting to {target} looks up database objects and is not allowed. {_USE_TOOLS}")

    cte_names = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    tables: list[str] = []
    for table in tree.find_all(exp.Table):
        schema = (table.db or "").lower()
        name = table.name.lower()
        if not schema and name in cte_names:
            continue
        # pg_catalog is always on the search_path, so an unqualified pg_* name is
        # a system catalog (pg_class, pg_stat_all_tables...) that lists hidden tables.
        if not schema and name.startswith("pg_"):
            raise QueryRejected(f"System catalog '{name}' is not available. {_USE_TOOLS}")
        if allowed_schemas is not None and schema and schema not in allowed_schemas:
            raise QueryRejected(f"Schema '{schema}' is not exposed. Allowed: {', '.join(sorted(allowed_schemas))}.")
        tables.append(f"{schema}.{name}" if schema else name)

    outer = tree
    while isinstance(outer, exp.Subquery):
        outer = outer.this
    ordered = outer.args.get("order") is not None

    return ValidatedQuery(sql=tree.sql(dialect="postgres", comments=False), tables=sorted(set(tables)), ordered=ordered)
