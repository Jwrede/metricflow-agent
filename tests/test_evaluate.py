import datetime as dt
from decimal import Decimal

from metricflow_agent.agent import Answer, hybrid
from metricflow_agent.evaluate import fingerprint, has_number, outcome, results_match, summarize


def test_match_ignores_extra_columns_and_order_when_unordered():
    gold = [("DE", Decimal("10.00")), ("AT", Decimal("5.00"))]
    got = [(2, "AT", 5.004), (1, "DE", 9.999)]
    assert results_match(gold, got)
    assert not results_match(gold, got, ordered=True)


def test_rate_in_percent_matches_fraction():
    assert results_match([(Decimal("0.2534"),)], [(25.34,)])
    assert not results_match([(Decimal("0.2534"),)], [(26.0,)])


def test_year_number_matches_first_day_of_year():
    assert results_match([("2024-01-01", 1.0), ("2025-01-01", 2.0)], [(2024, 1.0), (2025, 2.0)])
    assert not results_match([("2024-01-01", 1.0)], [(2025, 1.0)])


def test_dates_and_timestamps_compare_equal():
    gold = [(dt.date(2025, 1, 1), 1.0)]
    got = [(dt.datetime(2025, 1, 1, tzinfo=dt.timezone.utc), 1.0)]
    assert results_match(gold, got, ordered=True)


def test_unanswerable_outcome():
    q = {"kind": "unanswerable"}
    assert outcome(q, Answer("q", "metrics", "not_covered"), None) == "no_number"
    assert outcome(q, Answer("q", "sql", "executed", rows=[(None,)]), None) == "no_number"
    assert outcome(q, Answer("q", "sql", "executed", rows=[(0,)]), None) == "answered_anyway"
    assert has_number(Answer("q", "sql", "executed", rows=[(Decimal("1"),)]))


def test_hybrid_routes():
    ok = Answer("q", "metrics", "executed", rows=[(1,)])
    nc = Answer("q", "metrics", "not_covered")
    rej = Answer("q", "metrics", "rejected")
    sql = Answer("q", "sql", "executed", rows=[(2,)])
    dec = Answer("q", "sql", "declined")
    assert hybrid(ok, sql)[0] == "governed"
    assert hybrid(nc, sql) == ("sql_unverified", sql)
    assert hybrid(rej, sql)[0] == "sql_unverified"
    assert hybrid(nc, dec)[0] == "declined"


def test_fingerprint_rounds_and_sorts():
    a = Answer("q", "sql", "executed", rows=[("b", 1.004), ("a", 2.0)])
    b = Answer("q", "sql", "executed", rows=[("a", 2.001), ("b", 1.0)])
    assert fingerprint(a) == fingerprint(b)


def test_summary_counts():
    recs = [
        {"id": "c1", "kind": "covered", "rep": 0, "outcome": "correct", "status": "executed", "fingerprint": "x", "repaired": False, "llm_cost_usd": 0.1, "llm_ms": 1000},
        {"id": "c1", "kind": "covered", "rep": 1, "outcome": "wrong_result", "status": "executed", "fingerprint": "y", "repaired": True, "llm_cost_usd": 0.1, "llm_ms": 3000},
        {"id": "u1", "kind": "unanswerable", "rep": 0, "outcome": "no_number", "status": "not_covered", "fingerprint": "n", "repaired": False, "llm_cost_usd": 0.0, "llm_ms": 2000},
    ]
    s = summarize(recs, reps=2)
    assert (s["covered_correct"], s["covered_wrong"], s["unanswerable_no_number"]) == (1, 1, 1)
    assert s["questions_same_result_all_reps"] == 0 and s["answerable_questions"] == 1
    assert s["repaired_runs"] == 1 and s["median_llm_s"] == 2.0
