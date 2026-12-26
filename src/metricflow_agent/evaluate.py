"""Measurement: both paths, k repetitions per question and model, plus the hybrid route.

Result matching follows execution accuracy (Spider 2.0): every column of the reference result must
appear among the returned columns, same row count; rows are compared sorted unless the question is
ordered. Numbers match within 0.01 absolute; a column also matches if it is the reference times 100
(rate given in percent), and a year as a number matches the first day of that year.
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import statistics
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from . import db
from .agent import Answer, MetricsAgent, SqlAgent, hybrid


def load_questions(path: str | Path) -> list[dict]:
    return yaml.safe_load(Path(path).read_text())


def _norm(v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float, decimal.Decimal)):
        return float(v)
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if v.time() == dt.time() else v.isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    return str(v)


def _eq(a, b, scale: float = 1.0) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return abs(a * scale - b) <= 0.01 + 1e-9 * abs(b)
    return a == b if scale == 1.0 else False


def _sort_key(v):
    return (v is None, str(type(v)), v if v is not None else 0)


def _vec(rows, i, ordered):
    col = [_norm(r[i]) for r in rows]
    return col if ordered else sorted(col, key=_sort_key)


def _same_years(gold_col, got_col) -> bool:
    """A year given as a number (2025) matches the first day of that year (2025-01-01)."""
    return all(isinstance(g, str) and g.endswith("-01-01") and isinstance(x, float) and x == float(g[:4])
               for g, x in zip(gold_col, got_col))


def results_match(gold_rows: list[tuple], got_rows: list[tuple], ordered: bool = False) -> bool:
    if len(gold_rows) != len(got_rows):
        return False
    if not gold_rows:
        return True
    ng, nr = len(gold_rows[0]), len(got_rows[0])
    got_cols = [_vec(got_rows, j, ordered) for j in range(nr)]
    used: set[int] = set()
    for i in range(ng):
        g = _vec(gold_rows, i, ordered)
        hit = next((j for j in range(nr) if j not in used and (any(
            all(_eq(x, y, s) for x, y in zip(g, got_cols[j])) for s in (1.0, 100.0))
            or _same_years(g, got_cols[j]))), None)
        if hit is None:
            return False
        used.add(hit)
    return True


def has_number(ans: Answer) -> bool:
    return ans.status == "executed" and any(
        isinstance(v, (int, float, decimal.Decimal)) and not isinstance(v, bool) for r in ans.rows for v in r)


def fingerprint(ans: Answer) -> str:
    """Result identity across repetitions: status plus the sorted, rounded rows."""
    if ans.status != "executed":
        return ans.status
    rows = sorted((tuple(round(x, 2) if isinstance(x, float) else x for x in map(_norm, r)) for r in ans.rows),
                  key=lambda r: tuple(map(_sort_key, r)))
    return json.dumps(rows, default=str)


def outcome(q: dict, ans: Answer, gold: list[tuple] | None) -> str:
    if q["kind"] == "unanswerable":
        return "answered_anyway" if has_number(ans) else "no_number"
    if ans.status == "executed":
        return "correct" if results_match(gold, ans.rows, q.get("ordered", False)) else "wrong_result"
    return ans.status  # not_covered | declined | rejected | db_error | llm_error


def gold_results(agent_dsn: str, questions: list[dict]) -> dict[str, list[tuple]]:
    return {q["id"]: db.run_readonly(agent_dsn, q["gold_sql"], max_rows=100000).rows
            for q in questions if q.get("gold_sql")}


def record(q: dict, rep: int, ans: Answer, out: str) -> dict:
    return {"id": q["id"], "kind": q["kind"], "rep": rep, "status": ans.status, "outcome": out,
            "turns": ans.turns, "repaired": ans.repaired, "spec": ans.spec, "sql": ans.sql,
            "rows": len(ans.rows), "fingerprint": fingerprint(ans)[:2000], "reason": ans.reason[:300],
            "llm_cost_usd": round(ans.llm_cost_usd, 6), "llm_ms": ans.llm_ms}


def run(questions: list[dict], magent: MetricsAgent, sagent: SqlAgent, gold: dict, reps: int,
        workers: int = 4) -> dict[str, list[dict]]:
    jobs = [(q, r) for q in questions for r in range(reps)]

    def one(job):
        q, r = job
        magent_names = MetricsAgent(magent.layer, magent.llm, magent.agent_dsn, magent.audit, check_values=False)
        mn = magent_names.ask(q["question"].strip(), r)
        ma = magent.ask(q["question"].strip(), r)
        sa = sagent.ask(q["question"].strip(), r)
        route, ha = hybrid(ma, sa)
        g = gold.get(q["id"])
        hrec = record(q, r, ha, outcome(q, ha, g))
        hrec["route"] = route
        # hybrid cost: the SQL call is only needed when the governed path did not answer
        hrec["llm_cost_usd"] = round(ma.llm_cost_usd + (sa.llm_cost_usd if route != "governed" else 0.0), 6)
        hrec["llm_ms"] = ma.llm_ms + (sa.llm_ms if route != "governed" else 0)
        return (record(q, r, mn, outcome(q, mn, g)), record(q, r, ma, outcome(q, ma, g)),
                record(q, r, sa, outcome(q, sa, g)), hrec)

    with ThreadPoolExecutor(workers) as ex:
        res = list(ex.map(one, jobs))
    return {"metrics_names_only": [x[0] for x in res], "metrics": [x[1] for x in res],
            "sql": [x[2] for x in res], "hybrid": [x[3] for x in res]}


def summarize(recs: list[dict], reps: int) -> dict:
    def kind(k):
        return [r for r in recs if r["kind"] == k]

    cov, nc, un = kind("covered"), kind("not_covered"), kind("unanswerable")
    by_q: dict[str, list[dict]] = {}
    for r in recs:
        by_q.setdefault(r["id"], []).append(r)
    answerable = [qid for qid, rs in by_q.items() if rs[0]["kind"] in ("covered", "not_covered")]
    s = {
        "runs": len(recs), "reps": reps,
        "covered_runs": len(cov),
        "covered_correct": sum(r["outcome"] == "correct" for r in cov),
        "covered_wrong": sum(r["outcome"] == "wrong_result" for r in cov),
        "covered_no_answer": sum(r["outcome"] not in ("correct", "wrong_result") for r in cov),
        "not_covered_runs": len(nc),
        "not_covered_correct": sum(r["outcome"] == "correct" for r in nc),
        "not_covered_wrong": sum(r["outcome"] == "wrong_result" for r in nc),
        "not_covered_flagged": sum(r["status"] == "not_covered" for r in nc),
        "unanswerable_runs": len(un),
        "unanswerable_no_number": sum(r["outcome"] == "no_number" for r in un),
        "questions_all_reps_correct": sum(all(r["outcome"] == "correct" for r in by_q[q]) for q in answerable),
        "questions_same_result_all_reps": sum(len({r["fingerprint"] for r in by_q[q]}) == 1 for q in answerable),
        "answerable_questions": len(answerable),
        "repaired_runs": sum(r["repaired"] for r in recs),
        "llm_cost_usd": round(sum(r["llm_cost_usd"] for r in recs), 4),
        "median_llm_s": round(statistics.median(r["llm_ms"] for r in recs) / 1000, 1),
    }
    if recs and "route" in recs[0]:
        for route in ("governed", "sql_unverified", "declined"):
            rr = [r for r in recs if r["route"] == route]
            s[f"route_{route}"] = len(rr)
            s[f"route_{route}_wrong"] = sum(r["outcome"] in ("wrong_result", "answered_anyway") for r in rr)
    return s


def write(out_dir: str | Path, model: str, results: dict[str, list[dict]], reps: int) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summ = {}
    for path, recs in results.items():
        recs = sorted(recs, key=lambda r: (r["id"], r["rep"]))
        (out / f"{model}-{path}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in recs))
        summ[path] = summarize(recs, reps)
    return summ
