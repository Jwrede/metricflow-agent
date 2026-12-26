"""Integration tests against PostgreSQL with the built warehouse (MFA_TEST_DB=1)."""

import json

import psycopg
import pytest

from metricflow_agent import config, db, evaluate
from metricflow_agent.mcp_server import Server
from metricflow_agent.semantic import Spec

from conftest import ROOT, needs_db

pytestmark = needs_db


@pytest.fixture(scope="module")
def questions():
    return evaluate.load_questions(ROOT / "eval/questions.yaml")


def test_reference_metric_queries_match_reference_sql(layer, questions):
    """The semantic layer and the hand-written SQL agree on every covered question."""
    gold = evaluate.gold_results(config.agent_dsn(), questions)
    for q in questions:
        if q["kind"] != "covered":
            continue
        rows = db.run_readonly(config.agent_dsn(), layer.compile(Spec.from_dict(q["gold_spec"]))).rows
        assert evaluate.results_match(gold[q["id"]], rows, q.get("ordered", False)), q["id"]


def test_agent_role_cannot_read_personal_data_or_write():
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.run_readonly(config.agent_dsn(), "select contact_email from marts.dim_customers limit 1")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.run_readonly(config.agent_dsn(), "select annual_salary from marts.dim_sales_reps limit 1")
    with psycopg.connect(config.agent_dsn()) as conn:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("create table marts.x (i int)")


def test_audit_log_is_append_only():
    audit = db.Audit(config.admin_dsn())
    audit.write(principal="test", route="declined", decision="declined", question="t")
    with psycopg.connect(config.admin_dsn()) as conn:
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("delete from agent_audit.query_log")
    with psycopg.connect(config.admin_dsn()) as conn:
        with pytest.raises(psycopg.errors.RaiseException):
            conn.execute("update agent_audit.query_log set decision = 'x'")


def test_mcp_session(layer):
    srv = Server(layer, config.agent_dsn(), db.Audit(config.admin_dsn()), principal="mcp-test")
    init = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["serverInfo"]["name"] == "metricflow-agent"
    tools = srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
    assert [t["name"] for t in tools] == ["list_metrics", "query_metrics"]
    ok = srv.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "query_metrics", "arguments": {
        "metrics": ["revenue"], "group_by": ["metric_time__year"], "order_by": [{"field": "metric_time__year"}]}}})["result"]
    body = json.loads(ok["content"][0]["text"])
    assert not ok["isError"] and len(body["rows"]) == 2
    bad = srv.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "query_metrics", "arguments": {
        "metrics": ["revenue"], "group_by": ["customer__contact_email"]}}})["result"]
    assert bad["isError"] and "unknown dimension" in bad["content"][0]["text"]
    with psycopg.connect(config.admin_dsn()) as conn:
        rows = conn.execute("select route, decision from agent_audit.query_log where principal = 'mcp-test' order by id").fetchall()
    assert rows[-2:] == [("governed", "executed"), ("declined", "rejected")]


def test_value_check_rejects_values_that_do_not_occur(layer):
    from metricflow_agent.semantic import SpecError
    run = lambda q: db.run_readonly(config.agent_dsn(), q, 100000).rows
    ok = Spec.from_dict({"metrics": ["revenue"], "filters": [{"field": "customer__country", "op": "in", "value": ["DE", "AT"]}]})
    layer.check_values(ok, run)
    for field, value, hint in [("customer__country", "Germany", "known values are AT, BE, CH, DE"),
                               ("customer__segment", "Enterprise", "enterprise"),
                               ("order_line__discount_pct", 0.15, "15")]:
        metric = "product_revenue" if field.startswith("order_line") else "revenue"
        bad = Spec.from_dict({"metrics": [metric], "filters": [{"field": field, "op": "=", "value": value}]})
        with pytest.raises(SpecError, match=hint):
            layer.check_values(bad, run)
    layer.check_values(Spec.from_dict({"metrics": ["product_revenue"], "filters": [
        {"field": "order_line__discount_pct", "op": "=", "value": 15}]}), run)
