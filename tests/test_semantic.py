import pytest

from metricflow_agent.evaluate import load_questions
from metricflow_agent.semantic import Spec, SpecError

from conftest import ROOT


def test_catalog_lists_metrics_and_fields(layer):
    text = layer.catalog_text()
    for name in ("revenue (simple)", "aov (ratio)", "revenue_ytd (cumulative)", "product__category", "sales_rep__region"):
        assert name in text
    # personal data is not modelled, so it cannot be selected through the semantic layer
    for blocked in ("contact_email", "contact_name", "full_name", "annual_salary"):
        assert blocked not in text


@pytest.mark.parametrize("spec,msg", [
    ({"metrics": []}, "at least one metric"),
    ({"metrics": ["profit"]}, "unknown metric"),
    ({"metrics": ["revenue"], "group_by": ["customer__contact_email"]}, "unknown dimension"),
    ({"metrics": ["revenue"], "filters": [{"field": "customer__country", "op": "like", "value": "D%"}]}, "unsupported operator"),
    ({"metrics": ["revenue"], "filters": [{"field": "metric_time", "op": ">=", "value": "last year"}]}, "YYYY-MM-DD"),
    ({"metrics": ["revenue"], "filters": [{"field": "metric_time__year", "op": "=", "value": "2025-01-01"}]}, "field metric_time"),
    ({"metrics": ["revenue"], "filters": [{"field": "customer__country", "op": "in", "value": []}]}, "non-empty list"),
    ({"metrics": ["revenue"], "order_by": [{"field": "customer__country"}]}, "order_by field"),
    ({"metrics": ["revenue"], "limit": 0}, "limit"),
    ({"metrics": ["revenue"], "group_by": ["x) or (1=1"]}, "invalid field name"),
    ({"metrics": ["revenue"], "filters": [{"field": "customer__country", "op": "=", "value": "{{ Dimension('x') }}"}]}, "may not contain"),
])
def test_invalid_specs_are_rejected(layer, spec, msg):
    with pytest.raises(SpecError, match=msg):
        layer.compile(Spec.from_dict(spec))


def test_no_join_path_is_rejected_with_suggestions(layer):
    # order-level revenue cannot be split by product category (that needs product_revenue)
    with pytest.raises(SpecError, match="product__category|join"):
        layer.compile(Spec.from_dict({"metrics": ["revenue"], "group_by": ["product__category"]}))


def test_filter_values_are_quoted(layer):
    where = layer.where({"field": "customer__country", "op": "=", "value": "DE' OR '1'='1"})
    assert where == "{{ Dimension('customer__country') }} = 'DE'' OR ''1''=''1'"
    sql = layer.compile(Spec.from_dict({"metrics": ["revenue"], "filters": [
        {"field": "customer__country", "op": "=", "value": "DE' OR '1'='1"}]}))
    assert "'DE'' OR ''1''=''1'" in sql


def test_entity_group_by_allowed_but_not_as_filter(layer):
    layer.compile(Spec.from_dict({"metrics": ["revenue"], "group_by": ["customer", "customer__company_name"]}))
    with pytest.raises(SpecError):
        layer.compile(Spec.from_dict({"metrics": ["revenue"], "filters": [{"field": "customer", "op": "=", "value": 5}]}))


def test_every_reference_spec_compiles(layer):
    qs = [q for q in load_questions(ROOT / "eval/questions.yaml") if q["kind"] == "covered"]
    assert len(qs) == 36
    for q in qs:
        assert "SELECT" in layer.compile(Spec.from_dict(q["gold_spec"])), q["id"]
