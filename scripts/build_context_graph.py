"""Build a context graph of this repo from the source code itself.

Run it after you change code so the graph never goes stale:

    python scripts/build_context_graph.py

It writes two files:
    docs/context-graph.json   machine-readable nodes + edges (feed it to Claude Code)
    docs/CONTEXT_GRAPH.md     the same graph as Mermaid diagrams + a test coverage map

Nothing here is hand-written except the three safety layers, which are a
design idea rather than something you can read off the AST.
"""

from __future__ import annotations

import ast
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "src" / "warehouse_mcp"
TESTS = ROOT / "tests"
SCHEMA_SQL = ROOT / "db" / "init" / "01_schema.sql"
ROLE_SQL = ROOT / "db" / "init" / "03_readonly_role.sql"
OUT_JSON = ROOT / "docs" / "context-graph.json"
OUT_MD = ROOT / "docs" / "CONTEXT_GRAPH.md"

nodes: dict[str, dict] = {}
edges: list[dict] = []


def add_node(node_id: str, kind: str, **attrs) -> None:
    nodes.setdefault(node_id, {"id": node_id, "kind": kind, **attrs})


def add_edge(source: str, target: str, kind: str) -> None:
    edge = {"source": source, "target": target, "kind": kind}
    if edge not in edges:
        edges.append(edge)


def first_doc_line(node: ast.AST) -> str | None:
    doc = (
        ast.get_docstring(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module))
        else None
    )
    return doc.strip().splitlines()[0] if doc else None


def rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def is_tool(fn: ast.AST) -> bool:
    """True if decorated with @mcp.tool(...)."""
    for dec in getattr(fn, "decorator_list", []):
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr == "tool":
            return True
    return False


def own_nodes(fn: ast.AST):
    """Walk a function body without going into functions defined inside it,
    so calls made by a nested tool are not credited to the outer function."""
    stack = list(ast.iter_child_nodes(fn))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            stack.extend(ast.iter_child_nodes(node))


def called_names(fn: ast.AST) -> set[str]:
    """Simple names of everything a function calls: foo() -> foo, x.bar() -> bar."""
    names = set()
    for sub in own_nodes(fn):
        if isinstance(sub, ast.Call):
            if isinstance(sub.func, ast.Name):
                names.add(sub.func.id)
            elif isinstance(sub.func, ast.Attribute):
                names.add(sub.func.attr)
    return names


def callable_from(caller: str, target: str) -> bool:
    """A function nested inside another (like explain.walk) is only reachable
    from its enclosing function. Stops `tree.walk()` matching `explain.walk`."""
    parent = target.rsplit(".", 1)[0]
    if nodes.get(parent, {}).get("kind") in {"function", "method", "tool"}:
        return caller == parent or caller.startswith(parent + ".")
    return True


def tool_calls_in(fn: ast.AST) -> set[str]:
    """Tool names used as client.call_tool("name", ...) in tests."""
    found = set()
    for sub in ast.walk(fn):
        if (
            isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and sub.func.attr == "call_tool"
            and sub.args
            and isinstance(sub.args[0], ast.Constant)
        ):
            found.add(sub.args[0].value)
    return found


# --------------------------------------------------------------------- source

defs_by_name: dict[str, list[str]] = defaultdict(list)  # simple name -> node ids
bodies: dict[str, ast.AST] = {}

for path in sorted(PKG.glob("*.py")):
    module = f"warehouse_mcp.{path.stem}" if path.stem != "__init__" else "warehouse_mcp"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    add_node(module, "module", file=rel(path), doc=first_doc_line(tree))

    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.level == 1 and stmt.module:
            add_edge(module, f"warehouse_mcp.{stmt.module}", "imports")

    def visit(parent_id: str, body: list[ast.stmt], prefix: str, file: str) -> None:
        for stmt in body:
            if isinstance(stmt, ast.ClassDef):
                cid = f"{prefix}.{stmt.name}"
                add_node(cid, "class", file=file, line=stmt.lineno, doc=first_doc_line(stmt))
                add_edge(parent_id, cid, "defines")
                visit(cid, stmt.body, cid, file)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fid = f"{prefix}.{stmt.name}"
                kind = "tool" if is_tool(stmt) else ("method" if nodes[parent_id]["kind"] == "class" else "function")
                add_node(fid, kind, file=file, line=stmt.lineno, doc=first_doc_line(stmt))
                add_edge(parent_id, fid, "exposes" if kind == "tool" else "defines")
                defs_by_name[stmt.name].append(fid)
                bodies[fid] = stmt
                # Tools are defined inside build_server(); walk nested defs too.
                visit(fid, stmt.body, fid, file)

    visit(module, tree.body, module, rel(path))

# Resolve calls. A tool and a Warehouse method can share a name (run_query),
# so a tool's call to `run_query` means the Warehouse method, not itself.
for fid, body in bodies.items():
    for name in sorted(called_names(body)):
        for target in defs_by_name.get(name, []):
            if (
                target != fid
                and not fid.startswith(target + ".")
                and nodes[target]["kind"] != "tool"
                and callable_from(fid, target)
            ):
                add_edge(fid, target, "calls")

# --------------------------------------------------------------------- tests

tools_by_name = {n["id"].rsplit(".", 1)[1]: n["id"] for n in nodes.values() if n["kind"] == "tool"}

for path in sorted(TESTS.glob("test_*.py")):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name.startswith("test_"):
            tid = f"tests.{path.stem}.{stmt.name}"
            add_node(tid, "test", file=rel(path), line=stmt.lineno, doc=first_doc_line(stmt))
            for tool in sorted(tool_calls_in(stmt)):
                if tool in tools_by_name:
                    add_edge(tid, tools_by_name[tool], "tests")
            for name in sorted(called_names(stmt)):
                for target in defs_by_name.get(name, []):
                    if nodes[target]["kind"] != "tool" and callable_from(tid, target):
                        add_edge(tid, target, "tests")

# --------------------------------------------------------------- database

schema_text = SCHEMA_SQL.read_text(encoding="utf-8")
for match in re.finditer(r"CREATE TABLE (\w+(?:\.\w+)?) \((.*?)\n\);", schema_text, re.DOTALL):
    table, body = match.group(1), match.group(2)
    tid = f"table.{table}"
    columns = [line.split()[0] for line in body.strip().splitlines() if line.strip()]
    comment = re.search(rf"COMMENT ON TABLE {re.escape(table)} IS '(.*?)';", schema_text)
    add_node(
        tid,
        "table",
        file=rel(SCHEMA_SQL),
        columns=columns,
        doc=comment.group(1) if comment else None,
        exposed_to_claude="." not in table,
    )
    for ref in re.findall(r"REFERENCES (\w+)", body):
        add_edge(tid, f"table.{ref}", "foreign_key")

add_node("db.claude_readonly", "db_role", file=rel(ROLE_SQL), doc="Login used by the server. SELECT on public only.")
for n in list(nodes.values()):
    if n["kind"] == "table":
        add_edge("db.claude_readonly", n["id"], "can_read" if n["exposed_to_claude"] else "cannot_read")

# ------------------------------------------------------------ safety layers

LAYERS = {
    "safety.layer1_sql_guard": (
        "Parse SQL to an AST and reject anything but one read-only SELECT.",
        ["warehouse_mcp.sql_guard.validate_select"],
    ),
    "safety.layer2_read_only_txn": (
        "BEGIN READ ONLY + statement_timeout + pinned search_path on every call.",
        ["warehouse_mcp.db.Warehouse._fetch", "warehouse_mcp.db.Warehouse._configure"],
    ),
    "safety.layer3_db_role": (
        "Database login that can only SELECT on allowed schemas. The real boundary.",
        ["db.claude_readonly"],
    ),
}
for lid, (doc, targets) in LAYERS.items():
    add_node(lid, "safety_layer", doc=doc)
    for t in targets:
        if t in nodes:
            add_edge(lid, t, "enforced_by")

# ------------------------------------------------------------------ outputs

OUT_JSON.parent.mkdir(exist_ok=True)
OUT_JSON.write_text(
    json.dumps(
        {"generated_by": "scripts/build_context_graph.py", "nodes": list(nodes.values()), "edges": edges}, indent=2
    )
    + "\n",
    encoding="utf-8",
)


def mid(node_id: str) -> str:
    return re.sub(r"\W", "_", node_id)


def short(node_id: str) -> str:
    return node_id.replace("warehouse_mcp.", "").replace("build_server.", "")


md: list[str] = [
    "# Context graph",
    "",
    "Generated by `python scripts/build_context_graph.py` from the code itself. Do not edit by hand; rerun the script.",
    "Machine-readable version: [`context-graph.json`](context-graph.json).",
    "",
    f"**{len(nodes)} nodes, {len(edges)} edges.**",
    "",
    "## 1. Modules",
    "",
    "```mermaid",
    "flowchart LR",
]
for n in nodes.values():
    if n["kind"] == "module":
        md.append(f'    {mid(n["id"])}["{short(n["id"]) or n["id"]}"]')
for e in edges:
    if e["kind"] == "imports":
        md.append(f"    {mid(e['source'])} --> {mid(e['target'])}")
md += [
    "```",
    "",
    "## 2. Call graph: tool -> database -> guard",
    "",
    "Follow a tool from left to right to see exactly what code runs when Claude calls it.",
    "",
    "```mermaid",
    "flowchart LR",
]
callers = {e["source"] for e in edges if e["kind"] == "calls"} | {e["target"] for e in edges if e["kind"] == "calls"}
for nid in sorted(callers):
    shape = '(["{}"])' if nodes[nid]["kind"] == "tool" else '["{}"]'
    md.append(f"    {mid(nid)}{shape.format(short(nid))}")
for e in edges:
    if e["kind"] == "calls":
        md.append(f"    {mid(e['source'])} --> {mid(e['target'])}")
for lid in LAYERS:
    md.append(f'    {mid(lid)}{{{{"{lid.split(".")[1]}"}}}}')
    for e in edges:
        if e["source"] == lid and e["target"] in callers:
            md.append(f"    {mid(lid)} -.-> {mid(e['target'])}")
md += ["```", "", "## 3. Demo database", "", "```mermaid", "erDiagram"]
for n in nodes.values():
    if n["kind"] == "table":
        md.append(f"    {n['id'].split('.', 1)[1].replace('.', '_')} {{")
        for col in n["columns"]:
            md.append(f"        col {col}")
        md.append("    }")
for e in edges:
    if e["kind"] == "foreign_key":
        md.append(f"    {e['target'].split('.', 1)[1]} ||--o{{ {e['source'].split('.', 1)[1]} : has")
md += [
    "```",
    "",
    "`hr.salaries` exists but the `claude_readonly` role cannot read it.",
    "",
    "## 4. Test coverage map",
    "",
    "Which tests touch each tool, method and function.",
    "",
    "| Code | Kind | Tests |",
    "|---|---|---|",
]
tested_by: dict[str, list[str]] = defaultdict(list)
for e in edges:
    if e["kind"] == "tests":
        tested_by[e["target"]].append(e["source"].rsplit(".", 1)[1])
untested = []
for n in nodes.values():
    if n["kind"] in {"tool", "method", "function"}:
        tests = tested_by.get(n["id"], [])
        if not tests and n["kind"] != "tool":
            untested.append(n["id"])
        label = (
            f"{len(tests)}: " + ", ".join(f"`{t}`" for t in sorted(tests)[:4]) + (" ..." if len(tests) > 4 else "")
            if tests
            else "none directly"
        )
        md.append(f"| `{short(n['id'])}` ({n['file']}:{n['line']}) | {n['kind']} | {label} |")
md += ["", "Code with no direct test is still covered if a tool that calls it is tested. Check the call graph.", ""]
md += ["## 5. Safety layers", ""]
for lid, (doc, targets) in LAYERS.items():
    md.append(f"- **{lid.split('.')[1]}**: {doc} Code: " + ", ".join(f"`{short(t)}`" for t in targets))
md.append("")
OUT_MD.write_text("\n".join(md), encoding="utf-8")

print(f"Wrote {rel(OUT_JSON)} and {rel(OUT_MD)}: {len(nodes)} nodes, {len(edges)} edges")
