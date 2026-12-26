"""Markdown result table for the README from results/summary.json."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMES = {"haiku": "Haiku 5.5", "sonnet": "Sonnet 5.6"}
PATHS = {"metrics_names_only": "metrics, names checked", "metrics": "metrics, names and values checked",
         "sql": "text-to-SQL", "hybrid": "hybrid"}


def main(path=ROOT / "results/summary.json"):
    s = json.loads(Path(path).read_text())
    cols = [(m, p) for m in s for p in PATHS]
    head = "| | " + " | ".join(f"{NAMES.get(m, m)}, {PATHS[p]}" for m, p in cols) + " |"
    lines = [head, "|---" * (len(cols) + 1) + "|"]

    def row(label, f):
        lines.append(f"| {label} | " + " | ".join(str(f(s[m][p], p)) for m, p in cols) + " |")

    any_ = next(iter(s.values()))["metrics"]
    row(f"Covered questions, runs ({any_['covered_runs']}): correct", lambda x, p: x["covered_correct"])
    row("&nbsp;&nbsp;wrong result", lambda x, p: x["covered_wrong"])
    row("&nbsp;&nbsp;no answer (not covered, declined, rejected)", lambda x, p: x["covered_no_answer"])
    row(f"Not covered by a metric, runs ({any_['not_covered_runs']}): correct", lambda x, p: x["not_covered_correct"])
    row("&nbsp;&nbsp;wrong result", lambda x, p: x["not_covered_wrong"])
    row("&nbsp;&nbsp;reported as not covered", lambda x, p: x["not_covered_flagged"] if p.startswith("metrics") else "")
    row(f"No data in the warehouse, runs ({any_['unanswerable_runs']}): no number given", lambda x, p: x["unanswerable_no_number"])
    row(f"Questions correct in all {any_['reps']} runs (of {any_['answerable_questions']})", lambda x, p: x["questions_all_reps_correct"])
    row(f"Questions with identical output (columns and rows) in all {any_['reps']} runs", lambda x, p: x["questions_same_result_all_reps"])
    row("Runs that needed the repair turn", lambda x, p: x["repaired_runs"])
    row("Hybrid: answered as governed (of which wrong)", lambda x, p: f"{x['route_governed']} ({x['route_governed_wrong']})" if p == "hybrid" else "")
    row("Hybrid: answered by text-to-SQL, flagged for review (wrong)", lambda x, p: f"{x['route_sql_unverified']} ({x['route_sql_unverified_wrong']})" if p == "hybrid" else "")
    row("Hybrid: declined", lambda x, p: x["route_declined"] if p == "hybrid" else "")
    row("LLM cost, all runs (USD, list price)", lambda x, p: f"{x['llm_cost_usd']:.2f}")
    row("Median LLM time per run (s)", lambda x, p: x["median_llm_s"])
    print("\n".join(lines))


if __name__ == "__main__":
    main(*sys.argv[1:])
