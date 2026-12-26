-- One row per day, required by MetricFlow for time grains and cumulative metrics.
select d::date as date_day
from generate_series('2023-01-01'::date, '2026-12-31'::date, interval '1 day') as d
