"""Governed metrics: the dbt semantic manifest, compiled to SQL by MetricFlow.

The agent never writes SQL on this path. It proposes a metric query (metrics, group-by items,
structured filters, order, limit); `validate` checks every name against the semantic manifest and
`compile` lets MetricFlow generate the SQL. Filters are built here from field/operator/value
triples with quoted literals, so the model cannot inject SQL through a filter.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path

from dbt_metricflow.cli.dbt_connectors.dbt_config_accessor import parse_manifest_from_dbt_generated_manifest
from metricflow.engine.metricflow_engine import MetricFlowEngine, MetricFlowQueryRequest
from metricflow.protocols.sql_client import SqlEngine
from metricflow.sql.render.postgres import PostgresSQLSqlPlanRenderer
from metricflow_semantics.model.semantic_manifest_lookup import SemanticManifestLookup

TIME_GRAINS = ("day", "week", "month", "quarter", "year")
OPS = ("=", "!=", ">", ">=", "<", "<=", "in", "not in")
NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class SpecError(Exception):
    """The metric query is not valid for this semantic layer (unknown name, bad filter, no join path)."""


class _CompileOnlyClient:
    """MetricFlow needs a SqlClient for the dialect; execution happens elsewhere (agent role)."""

    sql_engine_type = SqlEngine.POSTGRES
    sql_plan_renderer = PostgresSQLSqlPlanRenderer()

    def query(self, *a, **k):  # pragma: no cover - never called by explain()
        raise RuntimeError("compile-only client")

    execute = dry_run = query

    def close(self) -> None:
        pass

    def render_bind_parameter_key(self, key: str) -> str:  # pragma: no cover
        return key


@dataclass
class MetricInfo:
    name: str
    type: str
    description: str
    dimensions: list[str]


@dataclass
class Spec:
    metrics: list[str]
    group_by: list[str] = field(default_factory=list)
    filters: list[dict] = field(default_factory=list)
    order_by: list[dict] = field(default_factory=list)
    limit: int | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "Spec":
        return cls(metrics=list(d.get("metrics") or []), group_by=list(d.get("group_by") or []),
                   filters=list(d.get("filters") or []), order_by=list(d.get("order_by") or []),
                   limit=d.get("limit"))

    def to_dict(self) -> dict:
        return {"metrics": self.metrics, "group_by": self.group_by, "filters": self.filters,
                "order_by": self.order_by, "limit": self.limit}


class SemanticLayer:
    def __init__(self, manifest_path: str | Path):
        raw = Path(manifest_path).read_text()
        self.manifest = parse_manifest_from_dbt_generated_manifest(manifest_json_string=raw)
        self.engine = MetricFlowEngine(semantic_manifest_lookup=SemanticManifestLookup(self.manifest),
                                       sql_client=_CompileOnlyClient())
        self.metrics: dict[str, MetricInfo] = {}
        for m in self.engine.list_metrics(include_dimensions=True):
            dims = sorted({d.dunder_name for d in m.dimensions})
            self.metrics[m.name] = MetricInfo(m.name, str(m.type.value).lower(), " ".join((m.description or "").split()), dims)
        self.dimensions = sorted({d for m in self.metrics.values() for d in m.dimensions})
        self.entities = sorted({e.name for sm in self.manifest.semantic_models for e in sm.entities})
        self._values: dict[tuple[str, str], set] = {}

    # --- catalog shown to the model ---------------------------------------------------------
    def catalog_text(self) -> str:
        groups: dict[tuple, list[MetricInfo]] = {}
        for m in self.metrics.values():
            groups.setdefault(tuple(m.dimensions), []).append(m)
        out = []
        for dims, ms in groups.items():
            out.append("Metrics:")
            out += [f"- {m.name} ({m.type}): {m.description}" for m in ms]
            plain = [d for d in dims if not d.startswith("metric_time")]
            out.append("  Group-by and filter fields for these metrics: metric_time (grains: "
                       + ", ".join(f"metric_time__{g}" for g in TIME_GRAINS) + "), " + ", ".join(plain))
            out.append("")
        out.append("Entities (group by an entity to get one row per id, e.g. customer to keep two accounts with the "
                   "same company name apart): " + ", ".join(self.entities))
        return "\n".join(out).strip()

    def kpi_glossary(self) -> str:
        return "\n".join(f"- {m.name}: {m.description}" for m in self.metrics.values())

    # --- validation and compilation ---------------------------------------------------------
    def _field(self, name: str, for_filter: bool) -> str:
        if not isinstance(name, str) or not all(NAME_RE.match(p) for p in name.split("__")):
            raise SpecError(f"invalid field name {name!r}")
        if name == "metric_time" or (name.startswith("metric_time__") and name.split("__")[1] in TIME_GRAINS):
            if for_filter and name != "metric_time":
                raise SpecError("filter on time with field metric_time and dates YYYY-MM-DD")
            return name
        if name not in self.dimensions and (for_filter or name not in self.entities):
            raise SpecError(f"unknown dimension {name!r}")
        return name

    @staticmethod
    def _literal(v, time: bool) -> str:
        if time:
            if not isinstance(v, str) or not DATE_RE.match(v):
                raise SpecError(f"time filter value must be a date YYYY-MM-DD, got {v!r}")
            dt.date.fromisoformat(v)
            return f"'{v}'"
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return repr(v)
        if isinstance(v, str):
            if "{" in v or "}" in v:  # filters are Jinja templates in MetricFlow; no template syntax in values
                raise SpecError("filter values may not contain { or }")
            return "'" + v.replace("'", "''") + "'"
        raise SpecError(f"unsupported filter value {v!r}")

    def where(self, f: dict) -> str:
        name, op, value = f.get("field"), str(f.get("op", "")).lower(), f.get("value")
        self._field(name, for_filter=True)
        if op not in OPS:
            raise SpecError(f"unsupported operator {op!r}")
        time = name == "metric_time"
        lhs = "{{ TimeDimension('metric_time', 'day') }}" if time else "{{ Dimension('%s') }}" % name
        if op in ("in", "not in"):
            if not isinstance(value, list) or not value:
                raise SpecError(f"operator {op} needs a non-empty list")
            return f"{lhs} {op.upper()} (" + ", ".join(self._literal(v, time) for v in value) + ")"
        if isinstance(value, list):
            raise SpecError(f"operator {op} needs a single value")
        return f"{lhs} {op} {self._literal(value, time)}"

    def validate(self, spec: Spec) -> None:
        if not spec.metrics:
            raise SpecError("at least one metric is required")
        for m in spec.metrics:
            if m not in self.metrics:
                raise SpecError(f"unknown metric {m!r}")
        for g in spec.group_by:
            self._field(g, for_filter=False)
        for f in spec.filters:
            if not isinstance(f, dict):
                raise SpecError("filters are objects with field, op, value")
        for o in spec.order_by:
            n = o.get("field") if isinstance(o, dict) else None
            if n not in spec.metrics and n not in spec.group_by:
                raise SpecError(f"order_by field {n!r} must be one of the metrics or group-by items")
        if spec.limit is not None and (not isinstance(spec.limit, int) or not 1 <= spec.limit <= 10000):
            raise SpecError("limit must be an integer between 1 and 10000")

    def compile(self, spec: Spec) -> str:
        self.validate(spec)
        req = MetricFlowQueryRequest.create(
            metric_names=spec.metrics,
            group_by_names=spec.group_by or None,
            where_constraints=[self.where(f) for f in spec.filters] or None,
            order_by_names=[("-" if o.get("desc") else "") + o["field"] for o in spec.order_by] or None,
            limit=spec.limit,
        )
        try:
            return self.engine.explain(req).sql_statement.sql
        except Exception as e:  # MetricFlow raises several error classes; the message is what the model needs
            msg = " ".join(str(e).split())
            raise SpecError(msg[:700]) from None

    # --- value check (production control added after the first measurement) -----------------
    def check_values(self, spec: Spec, run) -> None:
        """Reject filters on categorical dimensions whose value does not occur in the data.

        A metric query with a misspelt value ('Germany' for 'DE', 0.15 for 15) is valid for the
        semantic layer and returns NULL. `run(sql)` executes a query (as the agent role) and returns
        rows; the distinct values per (metric, dimension) are cached.
        """
        for f in spec.filters:
            name = f.get("field")
            if name == "metric_time" or name in self.entities:
                continue
            key = (spec.metrics[0], name)
            if key not in self._values:
                sql = self.engine.explain_get_dimension_values(metric_names=[spec.metrics[0]],
                                                               get_group_by_values=name).sql_statement.sql
                self._values[key] = {_canon(r[0]) for r in run(sql)}
            known = self._values[key]
            values = f.get("value") if isinstance(f.get("value"), list) else [f.get("value")]
            if str(f.get("op")).lower() in (">", ">=", "<", "<="):
                continue
            missing = [v for v in values if _canon(v) not in known]
            if missing:
                hint = (": known values are " + ", ".join(sorted(map(str, known))) if len(known) <= 30
                        else f" ({len(known)} distinct values)")
                raise SpecError(f"value {missing[0]!r} does not occur in {name}{hint}")


def _canon(v):
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, (int, float)) or type(v).__name__ == "Decimal":
        return float(v)
    return str(v).lower() if str(v).lower() in ("true", "false") else str(v)
