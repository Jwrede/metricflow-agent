"""Command line: setup, ask, measure, audit, mcp."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import config, db, sqlpath
from .agent import MetricsAgent, SqlAgent, hybrid
from .llm import LLM
from .semantic import SemanticLayer

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "warehouse/target/manifest.json"
SEMANTIC = ROOT / "warehouse/target/semantic_manifest.json"


def build_agents(model: str, mode: str, recordings: str, effort: str | None, audit: db.Audit, principal="agent"):
    layer = SemanticLayer(SEMANTIC)
    llm = LLM(model, recordings, mode=mode, effort=effort)
    m = MetricsAgent(layer, llm, config.agent_dsn(), audit, principal=principal)
    s = SqlAgent(sqlpath.docs_text(MANIFEST), layer.kpi_glossary(), llm, config.agent_dsn(), audit, principal=principal)
    return layer, m, s


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="metricflow-agent")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup", help="create the read-only agent role (column grants) and the audit log")
    a = sub.add_parser("ask", help="answer one question (governed first, text-to-SQL fallback flagged)")
    a.add_argument("question")
    m = sub.add_parser("measure", help="run the evaluation set")
    m.add_argument("--reps", type=int, default=3)
    m.add_argument("--workers", type=int, default=4)
    m.add_argument("--out", default=str(ROOT / "results"))
    m.add_argument("--questions", default=str(ROOT / "eval/questions.yaml"))
    for p in (a, m):
        p.add_argument("--model", action="append" if p is m else "store", default=None)
        p.add_argument("--mode", choices=["replay", "record"], default="replay")
        p.add_argument("--effort", default=None)
        p.add_argument("--recordings", default=str(ROOT / "recordings"))
    au = sub.add_parser("audit", help="show the last audit log rows")
    au.add_argument("-n", type=int, default=5)
    sub.add_parser("mcp", help="MCP server (stdio) with list_metrics and query_metrics")
    args = ap.parse_args(argv)

    if args.cmd == "setup":
        for line in db.setup(config.admin_dsn(), config.AGENT_ROLE, config.AGENT_PASSWORD):
            print(line)
        return 0
    if args.cmd == "audit":
        for row in db.Audit(config.admin_dsn()).tail(args.n):
            print(" | ".join("" if v is None else str(v) for v in row))
        return 0
    if args.cmd == "mcp":
        from .mcp_server import Server, serve
        serve(Server(SemanticLayer(SEMANTIC), config.agent_dsn(), db.Audit(config.admin_dsn())))
        return 0
    audit = db.Audit(config.admin_dsn())
    if args.cmd == "ask":
        _, magent, sagent = build_agents(args.model or "sonnet", args.mode, args.recordings, args.effort, audit, "cli")
        ma = magent.ask(args.question)
        sa = sagent.ask(args.question) if ma.status != "executed" else None
        route, ans = hybrid(ma, sa)
        print(f"route: {route}")
        if ma.first_error:
            print("repair turn after:", ma.first_error)
        if ma.spec:
            print("metric query:", json.dumps(ma.spec))
        if route == "sql_unverified":
            print("NOTE: not covered by a governed metric; text-to-SQL answer for analyst review")
            print("sql:", ans.sql)
        if ans.status == "executed":
            print(" | ".join(ans.columns))
            for r in ans.rows[:50]:
                print(" | ".join(str(db.to_jsonable(v)) for v in r))
        print("explanation:", ans.explanation or ans.reason)
        return 0
    if args.cmd == "measure":
        from . import evaluate
        qs = evaluate.load_questions(args.questions)
        gold = evaluate.gold_results(config.agent_dsn(), qs)
        summary = {}
        for model in args.model or ["haiku", "sonnet"]:
            _, magent, sagent = build_agents(model, args.mode, args.recordings, args.effort, db.Audit(None))
            res = evaluate.run(qs, magent, sagent, gold, args.reps, args.workers)
            summary[model] = evaluate.write(args.out, model, res, args.reps)
            print(model, json.dumps(summary[model]["hybrid"]), file=sys.stderr)
        Path(args.out, "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
