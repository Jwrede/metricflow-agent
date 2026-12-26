"""MCP server (stdio, JSON-RPC 2.0): governed metrics for an external agent.

Tools: list_metrics (catalog: metrics with definitions, group-by fields, entities) and
query_metrics (metrics, group_by, filters, order_by, limit). The server validates the request
against the semantic manifest, MetricFlow writes the SQL, the query runs as the read-only agent
role, and every call goes to the audit log. There is no tool that accepts SQL.
No SDK dependency; implements initialize, ping, tools/list and tools/call.
"""

from __future__ import annotations

import json
import sys

from . import db
from .semantic import SemanticLayer, Spec, SpecError

PROTOCOL_VERSION = "2025-06-18"
TOOLS = [
    {"name": "list_metrics",
     "description": "Governed KPI metrics of the warehouse with their definitions, the fields each metric can be grouped and filtered by, and the entities.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "query_metrics",
     "description": "Query governed metrics. Time: group by metric_time__<day|week|month|quarter|year>; filter with field metric_time and dates YYYY-MM-DD. Filters are {field, op, value} with op in =, !=, >, >=, <, <=, in, not in.",
     "inputSchema": {"type": "object", "properties": {
         "metrics": {"type": "array", "items": {"type": "string"}, "minItems": 1},
         "group_by": {"type": "array", "items": {"type": "string"}},
         "filters": {"type": "array", "items": {"type": "object", "properties": {
             "field": {"type": "string"}, "op": {"type": "string"}, "value": {}}, "required": ["field", "op", "value"]}},
         "order_by": {"type": "array", "items": {"type": "object", "properties": {
             "field": {"type": "string"}, "desc": {"type": "boolean"}}, "required": ["field"]}},
         "limit": {"type": "integer", "minimum": 1, "maximum": 10000}},
         "required": ["metrics"]}},
]


class Server:
    def __init__(self, layer: SemanticLayer, agent_dsn: str, audit: db.Audit, principal: str = "mcp", max_rows: int = 1000):
        self.layer, self.agent_dsn, self.audit = layer, agent_dsn, audit
        self.principal, self.max_rows = principal, max_rows

    def handle(self, msg: dict) -> dict | None:
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if mid is None:  # notification
            return None
        try:
            if method == "initialize":
                result = {"protocolVersion": PROTOCOL_VERSION, "capabilities": {"tools": {}},
                          "serverInfo": {"name": "metricflow-agent", "version": "0.1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                result = self.call(params.get("name"), params.get("arguments") or {})
            else:
                return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"unknown method {method}"}}
        except Exception as e:  # never crash the server on one bad request
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(e)[:300]}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def call(self, name: str, args: dict) -> dict:
        if name == "list_metrics":
            return _text(self.layer.catalog_text())
        if name != "query_metrics":
            return _text(f"unknown tool {name}", error=True)
        spec = Spec.from_dict(args)
        try:
            sql = self.layer.compile(spec)
        except SpecError as e:
            self.audit.write(principal=self.principal, route="declined", spec=spec.to_dict(), decision="rejected", reason=str(e)[:500])
            return _text(f"rejected: {e}", error=True)
        try:
            res = db.run_readonly(self.agent_dsn, sql, self.max_rows)
        except Exception as e:
            reason = str(e).splitlines()[0][:300]
            self.audit.write(principal=self.principal, route="declined", spec=spec.to_dict(), sql_executed=sql,
                             decision="db_error", reason=reason)
            return _text(f"database error: {reason}", error=True)
        self.audit.write(principal=self.principal, route="governed", spec=spec.to_dict(), sql_executed=sql,
                         decision="executed", row_count=len(res.rows), duration_ms=res.duration_ms)
        body = {"columns": res.columns, "rows": [[db.to_jsonable(v) for v in r] for r in res.rows], "truncated": res.truncated}
        return _text(json.dumps(body, ensure_ascii=False))


def _text(s: str, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": s}], "isError": error}


def serve(server: Server, stdin=sys.stdin, stdout=sys.stdout) -> None:
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            resp = server.handle(msg)
        if resp is not None:
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()
