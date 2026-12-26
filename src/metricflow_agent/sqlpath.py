"""Text-to-SQL path: dbt docs plus KPI glossary as context, a static guard, the agent role as backstop."""

from __future__ import annotations

import json
from pathlib import Path

import sqlglot
from sqlglot import exp

from .db import BLOCKED

DENY_FUNCTIONS = {"pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_sleep", "dblink", "dblink_exec",
                  "lo_import", "lo_export", "set_config", "current_setting", "row_to_json", "to_json", "to_jsonb",
                  "query_to_xml", "pg_terminate_backend"}
FORBIDDEN = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Alter, exp.Command,
             exp.Into, exp.Copy, exp.Set, exp.Transaction, exp.Grant, exp.Lock)


class GuardError(Exception):
    pass


def docs_text(manifest_path: str | Path) -> str:
    """Tables and columns of the marts with their dbt descriptions; blocked columns marked."""
    m = json.loads(Path(manifest_path).read_text())
    out = []
    for node in sorted(m["nodes"].values(), key=lambda n: n["name"]):
        if node["resource_type"] != "model" or node["schema"] != "marts" or node["name"] == "metricflow_time_spine":
            continue
        out.append(f"marts.{node['name']}: {' '.join((node.get('description') or '').split())}")
        cols = node.get("columns") or {}
        for c in cols:
            desc = " ".join(((cols.get(c) or {}).get("description") or "").split())
            if c in BLOCKED.get(node["name"], set()):
                desc = "NOT AVAILABLE (personal or restricted data)"
            out.append(f"  - {c}: {desc}".rstrip(": "))
    return "\n".join(out)


def check(sql: str, max_rows: int = 1000) -> str:
    try:
        stmts = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise GuardError(f"SQL does not parse: {str(e).splitlines()[0]}") from None
    if len(stmts) != 1 or not isinstance(stmts[0], exp.Query):
        raise GuardError("exactly one SELECT statement is allowed")
    tree = stmts[0]
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    blocked = {c for cols in BLOCKED.values() for c in cols}
    for node in tree.walk():
        if isinstance(node, FORBIDDEN):
            raise GuardError(f"{node.key.upper()} is not allowed")
        if isinstance(node, exp.Table) and node.name:
            if not node.db and node.name.lower() in ctes:
                continue
            if (node.db or "").lower() != "marts" or node.catalog:
                raise GuardError(f"table {node.sql()} is not available; use marts.<table>")
        if isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count):
            raise GuardError("SELECT * is not allowed; name the columns")
        if isinstance(node, exp.Column) and node.name.lower() in blocked:
            raise GuardError(f"column {node.name} is personal or restricted data and not available")
        if isinstance(node, (exp.Anonymous, exp.Func)):
            fname = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
            if fname in DENY_FUNCTIONS:
                raise GuardError(f"function {fname} is not allowed")
    if tree.args.get("limit") is None:
        tree = tree.limit(max_rows)
    return tree.sql(dialect="postgres")
