import pytest

from metricflow_agent.sqlpath import GuardError, check


@pytest.mark.parametrize("sql", [
    "delete from marts.fct_orders",
    "select 1; select 2",
    "select order_id from staging.stg_orders",
    "select usename from pg_catalog.pg_user",
    "select contact_email from marts.dim_customers",
    "select c.full_name from marts.dim_sales_reps c",
    "select * from marts.fct_orders",
    "select pg_sleep(10)",
    "select row_to_json(c) from marts.dim_customers c",
    "with x as (insert into marts.fct_orders default values returning 1) select * from x",
])
def test_guard_rejects(sql):
    with pytest.raises(GuardError):
        check(sql)


def test_guard_allows_ctes_and_adds_limit():
    out = check("with r as (select customer_id, sum(net_revenue) as rev from marts.fct_orders group by 1) "
                "select count(*) from r")
    assert out.endswith("LIMIT 1000")
    assert check("select order_id from marts.fct_orders limit 5").endswith("LIMIT 5")
