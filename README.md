# metricflow-agent

An LLM analytics agent that answers business questions through governed metrics of a dbt semantic
layer (MetricFlow, open source) on PostgreSQL, measured against a text-to-SQL agent on the same
warehouse, the same questions and the same KPI definitions. It contains the controls a semantic
layer agent needs before it goes into production: name and value validation of every metric query,
a repair turn, a text-to-SQL fallback that is flagged for review, a read-only database role with
column grants, an append-only audit log and an MCP server without a SQL tool.

This is a work sample and a measurement on synthetic data. It is not a customer project.

## Why

"Put a semantic layer between the agent and the warehouse" is the standard advice for analytics
agents in 2026, and companies hire for it:

- Projects on freelancermap (searched 26.12.2026): "Senior AI Architect / Engineer" (Bonn, 100 %
  remote, 4 months from 09/2026) asks for the "Design and implementation of the ontology / semantic
  layer (data and column descriptions for AI consumption) and a corresponding data-access layer for
  agent access control"; "Power BI / Azure Data & AI Expert" (application deadline 27.11.2026) lists
  semantic layers and semantic data models as must-have; "Data Product Engineer (BigQuery, Semantic
  Layer)" (remote, 26.10.2026); "Semantic Layer & Data Platform Architect" for the finance team of an
  energy company (freelancermap.at, 6 months, remote).
- dbt Labs, [Semantic Layer vs. Text-to-SQL: 2026 benchmark](https://docs.getdbt.com/blog/semantic-layer-vs-text-to-sql-2026)
  (07.04.2026, ACME Insurance data set, 11 questions, 20 runs each): after three more dbt models,
  text-to-SQL 90.0 % (Sonnet 4.6) and 84.1 % (GPT-5.3 Codex), semantic layer 98.2 % and 100 %.
  Before that modelling the semantic layer scored 0 % on questions that needed too many entity hops.
  The text-to-SQL agent saw the whole schema, which the authors call impractical for larger
  warehouses. "With text-to-SQL, failure looks like a plausible but incorrect answer. With the
  Semantic Layer, failure looks like an error message." This is a vendor benchmark.
- Rumiantsau and Fokeev, [Semantic Layers for Reliable LLM-Powered Data Analytics](https://arxiv.org/abs/2604.25149)
  (arXiv, 28.04.2026, Contoso retail data in ClickHouse, 100 questions, three frontier models): a
  4 KB document with measures and disambiguation rules raised accuracy by 17 to 23 points (from
  45.5 to 50.5 % to 67.7 to 68.7 %).
- Microsoft builds the same pattern into Fabric (Fabric Data Agents answer over Power BI semantic
  models; [Semantic layers: the foundation of enterprise AI](https://powerbi.microsoft.com/en-us/blog/semantic-layers-the-foundation-of-enterprise-ai/)).

What these sources do not show is what goes wrong when such an agent runs: which errors the
semantic layer does not catch, how often a question falls outside the modelled metrics, and what the
fallback does. This repository measures that.

## What it does

```
question --> LLM (claude -p, no tools) --> metric query {metrics, group_by, filters, order_by, limit}
                                              |
semantic manifest (dbt) ----------------> validate: metric and field names, operators, dates,
  28 metrics, 6 semantic models               quoted literals, no template syntax in values
                                              |
                                          MetricFlow compiles SQL (join paths, time spine,
                                              ratio/derived/cumulative metrics)
                                              |
                                          value check: every categorical filter value must occur
                                              in the data ('Germany' is rejected, DE accepted)
                                              |  rejected: error goes back to the LLM once
                                              v
                                PostgreSQL as read-only agent role --> rows, route "governed"

covered = false, or still rejected --> text-to-SQL agent (dbt docs + same KPI glossary,
                                       SQL guard, same role) --> rows, route "sql_unverified"
every answer --> agent_audit.query_log (append-only: route, metric query, SQL, decision, model, cost)
```

- **Semantic layer** (`warehouse/models/semantic/`): MetricFlow semantic models over the marts of a
  dbt project (orders, order lines, customers, products, sales reps, payments) and 28 metrics: simple
  (revenue, orders, units), ratio (AOV, gross margin rate, discount rate, cancellation rate,
  revenue per active customer, days to pay), derived (return rate, year-over-year growth with
  `offset_window`, product margin) and cumulative (revenue year to date). Contact persons, employee
  names and salaries are not modelled, so no metric query can return them.
- **Metric query validation** (`semantic.py`): names are checked against the semantic manifest;
  filters are `{field, op, value}` triples turned into MetricFlow where-templates with quoted
  literals; values with `{` or `}` are refused, because MetricFlow filters are Jinja templates.
  MetricFlow then rejects queries without a join path (for example order-level revenue by product
  category) and the message goes back to the model.
- **Value check**: added after the first measurement (see below). The distinct values of each
  filtered dimension are read once through MetricFlow's dimension-values query and cached; a value
  that does not occur is rejected with the list of known values.
- **Text-to-SQL path** (`sqlpath.py`): the model gets the dbt table and column descriptions (blocked
  columns marked NOT AVAILABLE) plus the KPI glossary generated from the metric descriptions. A
  sqlglot guard allows one SELECT over `marts.*` without blocked columns, star selects or
  file/sleep/connection functions, and adds a LIMIT.
- **Database role** (`db.py`): `metricflow-agent setup` creates `mfa_agent` with
  `default_transaction_read_only`, a statement timeout and `GRANT SELECT (columns)` without the
  personal and restricted columns. Both paths run as this role.
- **MCP server** (`metricflow-agent mcp`, stdio JSON-RPC, no SDK dependency): `list_metrics` and
  `query_metrics` with the same validation, role and audit log. There is no tool that takes SQL.

## Measurement

Setup: `eval/questions.yaml`, 48 questions about a fictional B2B wholesaler (400 customer accounts,
5466 orders, 2024 to 2025, synthetic): 36 that the governed metrics cover (each with reference SQL
and a reference metric query; a test checks that both return the same result), 8 that are
answerable from the warehouse but not with any metric (median, top product per category, share of
the top ten customers, customers without orders, shipping fees), and 4 the warehouse has no data
for. Each question ran 3 times per model and path. Models: Claude Haiku 5.5 (`claude-haiku-5-5`)
and Sonnet 5.6 (`claude-sonnet-5-6`, the `sonnet` alias on 26.12.2026) through `claude -p` (Claude
Code 2.1.358, default effort, no tools, JSON schema output). 591 LLM calls, about 8 minutes wall
time at 6 in parallel, 3.30 USD at list price as reported by Claude Code. PostgreSQL 16,
dbt-core 1.12.8, dbt-metricflow 0.16.0, MetricFlow 0.214.0.

Paths: **metrics, names checked** is the semantic layer agent with name validation only;
**names and values checked** adds the value check (same first answers, plus a repair turn where a
value was rejected); **text-to-SQL** is the other agent; **hybrid** takes the governed answer when
the metric query ran, otherwise the text-to-SQL answer flagged for review.

Raw data: one line per run in `results/<model>-<path>.jsonl` (outcome, metric query, SQL as
executed, result fingerprint, cost, time), every LLM answer in `recordings/`, the table is generated
by `scripts/table.py` from `results/summary.json`, and the CI replays all runs and requires identical
results.

| | Haiku 5.5, metrics, names checked | Haiku 5.5, metrics, names and values checked | Haiku 5.5, text-to-SQL | Haiku 5.5, hybrid | Sonnet 5.6, metrics, names checked | Sonnet 5.6, metrics, names and values checked | Sonnet 5.6, text-to-SQL | Sonnet 5.6, hybrid |
|---|---|---|---|---|---|---|---|---|
| Covered questions, runs (108): correct | 97 | 103 | 108 | 103 | 97 | 102 | 108 | 105 |
| &nbsp;&nbsp;wrong result | 11 | 5 | 0 | 5 | 11 | 3 | 0 | 3 |
| &nbsp;&nbsp;no answer (not covered, declined, rejected) | 0 | 0 | 0 | 0 | 0 | 3 | 0 | 0 |
| Not covered by a metric, runs (24): correct | 0 | 0 | 24 | 18 | 0 | 0 | 24 | 20 |
| &nbsp;&nbsp;wrong result | 6 | 6 | 0 | 6 | 4 | 4 | 0 | 4 |
| &nbsp;&nbsp;reported as not covered | 18 | 18 |  |  | 20 | 20 |  |  |
| No data in the warehouse, runs (12): no number given | 12 | 12 | 12 | 12 | 12 | 12 | 12 | 12 |
| Questions correct in all 3 runs (of 44) | 32 | 34 | 44 | 40 | 32 | 34 | 44 | 41 |
| Questions with identical output (columns and rows) in all 3 runs | 40 | 40 | 35 | 39 | 41 | 42 | 44 | 42 |
| Runs that needed the repair turn | 0 | 6 | 0 | 6 | 0 | 6 | 0 | 6 |
| Hybrid: answered as governed (of which wrong) |  |  |  | 116 (11) |  |  |  | 109 (7) |
| Hybrid: answered by text-to-SQL, flagged for review (wrong) |  |  |  | 18 (0) |  |  |  | 23 (0) |
| Hybrid: declined |  |  |  | 10 |  |  |  | 12 |
| LLM cost, all runs (USD, list price) | 0.08 | 0.08 | 0.10 | 0.10 | 1.34 | 1.47 | 1.65 | 1.86 |
| Median LLM time per run (s) | 2.4 | 2.4 | 3.0 | 2.7 | 2.4 | 2.4 | 2.3 | 2.4 |

What the numbers say:

- On this warehouse text-to-SQL was the more accurate path: all 132 answerable runs correct with both
  models. The prompt holds the full dbt documentation (4.9 KB) and the KPI glossary, and the schema
  has six tables. This is the situation in which the dbt benchmark also expects text-to-SQL to do
  well; it does not tell how either path behaves on a schema with hundreds of tables.
- The semantic layer did not catch wrong filter values. With names checked only, 11 of 108 covered
  runs per model returned a wrong number, and most of them were NULL: the model filtered
  `country = 'Germany'` (the data has `DE`), `segment = 'Enterprise'`, category `Electronics`, or a
  discount of `0.15` where the dimension holds `15`. The query is valid for MetricFlow and returns
  an empty aggregate. The value check rejected these values and sent the list of known values back;
  wrong results fell from 11 to 5 (Haiku) and from 11 to 3 (Sonnet). Sonnet kept `0.15` in the
  repair turn for one question in all 3 runs, which the hybrid then answered by text-to-SQL.
- The remaining governed errors are of three kinds. Year-over-year growth: both models grouped by
  year without restricting the output to 2025, and MetricFlow returned the 2024 row (no prior year) and,
  for Sonnet, a 2026 row created by the one-year offset; the 2025 value was right, the result has
  extra rows (counted as wrong, 3 runs per model). Grain: Haiku grouped the top-five customers by
  company name only in 2 of 3 runs; 30 company names occur twice in the data, so two accounts were
  merged into one line. Near questions: for "top product per category" and "share of revenue of the
  top ten customers" the models returned a related metric query (all products by category, the ten
  customers) instead of reporting that no metric covers the question (6 of 24 runs for Haiku, 4 of
  24 for Sonnet).
- The other 18 and 20 not-covered runs were reported as not covered; the hybrid then answered them
  by text-to-SQL, all correctly, and flagged them for review. In this run the flag was on the wrong
  side: every wrong answer of the hybrid (11 for Haiku, 7 for Sonnet) carried the route "governed",
  none of the 41 flagged answers was wrong. A "governed" route says which definition was used, not
  that the query answered the question.
- Validating the reference queries found two MetricFlow pitfalls in the metric definitions. A
  cumulative metric with the filter on its measure input (`type_params.measure.filter`) summed all
  orders; MetricFlow 0.214 dropped the filter without an error. Moved to the metric level, it works.
  And a cumulative metric queried by month returns the value of the first day of the month unless
  `period_agg: last` is set. Both produced plausible numbers.
- Repetition: the text-to-SQL answers varied in shape (extra columns, rounding) more often than the
  metric queries (Haiku 35 of 44 questions with identical output against 40), but not in
  correctness. Cost per run is similar on both paths, because the metric catalog (4.7 KB) is about as
  long as the dbt docs.

## Limits

- Synthetic data, one small warehouse, 48 questions written by the author of the semantic layer.
  The 36 covered questions match the modelled metrics by construction; real users ask more questions
  outside the layer.
- Two models, one effort level, 3 runs per question. Single-shot JSON output without a tool loop;
  an agent that can list dimension values itself would make fewer value errors.
- The value check reads distinct values per dimension; for high-cardinality dimensions (company
  names) it only says that the value is unknown. It does not catch a valid but wrong value.
- The KPI glossary given to the text-to-SQL path is derived from the metric descriptions and still
  contains MetricFlow wording (for example "group by metric_time").
- Results are matched by execution accuracy: every reference column must appear among the returned
  columns with the same number of rows; numbers within 0.01, rates as fraction or percent, a year as
  number or as the first day of the year. A correct value with extra rows counts as wrong.
- No dbt Cloud Semantic Layer API, no saved queries, no caching layer, no BI tool. PostgreSQL only.

## Installation

```bash
docker run --rm -d --name mfa-pg -e POSTGRES_PASSWORD=pw -p 127.0.0.1:5432:5432 postgres:16-alpine
python -m venv .venv && . .venv/bin/activate
pip install -e .[dev] -c ci-constraints.txt
export DBT_PROFILES_DIR=warehouse MFA_PGPORT=5432
dbt build --project-dir warehouse            # seeds, marts, time spine, data tests
(cd warehouse && DBT_PROFILES_DIR=. mf validate-configs)   # semantic layer against the warehouse
metricflow-agent setup                       # agent role with column grants, audit log
MFA_TEST_DB=1 pytest                         # 40 tests
```

Run `metricflow-agent setup` again after every `dbt build`, because the marts are recreated.
Replay of the recorded measurement: `metricflow-agent measure --mode replay`. A new measurement
needs Claude Code logged in: `metricflow-agent measure --mode record --model haiku --model sonnet`.
MCP client configuration: command `metricflow-agent`, argument `mcp`, with the same environment.

## Example

Replayed from the recordings (`metricflow-agent ask ... --model sonnet`):

```
$ metricflow-agent ask "What was the revenue from customers in Germany in the fourth quarter of 2025?"
route: governed
repair turn after: value 'Germany' does not occur in customer__country: known values are AT, BE, CH, DE, FR, NL, PL
metric query: {"metrics": ["revenue"], "group_by": [], "filters": [{"field": "customer__country", "op": "=", "value": "DE"}, {"field": "metric_time", "op": ">=", "value": "2025-10-01"}, {"field": "metric_time", "op": "<=", "value": "2025-12-31"}], "order_by": [], "limit": null}
revenue
600416.65
explanation: Net revenue of completed orders from customers in Germany (country code DE), 1 October to 31 December 2025.

$ metricflow-agent ask "How many customers have never placed a completed order?"
route: sql_unverified
NOTE: not covered by a governed metric; text-to-SQL answer for analyst review
sql: SELECT COUNT(*) AS customers_without_completed_order FROM marts.dim_customers AS c WHERE c.lifetime_orders = 0 LIMIT 1000
customers_without_completed_order
25

$ metricflow-agent audit -n 3
13 | 2026-12-26 05:24:17.756470+00:00 | cli | sql_unverified | executed | How many customers have never placed a completed order? | 1 | sonnet
12 | 2026-12-26 05:24:17.667719+00:00 | cli | declined | not_covered | How many customers have never placed a completed order? |  | sonnet
11 | 2026-12-26 05:24:12.820240+00:00 | cli | governed | executed | What was the revenue from customers in Germany in the fourth | 1 | sonnet
```

## Layout

```
warehouse/            dbt project: seeds (scripts/gen_seeds.py), staging, marts, semantic models, metrics
src/metricflow_agent/ semantic.py (validation, MetricFlow compile, value check), agent.py (both paths,
                      hybrid), sqlpath.py (docs, guard), db.py (role, audit), mcp_server.py, evaluate.py, cli.py
eval/questions.yaml   48 questions with reference SQL and reference metric queries
recordings/           every LLM answer (replayed in tests and CI)
results/              raw results per model and path, summary.json
```

The warehouse and the text-to-SQL guard are adapted from
[dbt-sql-agent](https://github.com/Jwrede/dbt-sql-agent), which measures the text-to-SQL path with
access rules on its own.

## License

MIT
