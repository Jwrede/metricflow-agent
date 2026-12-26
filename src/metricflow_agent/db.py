"""PostgreSQL: the agent's read-only role, read-only execution and the append-only audit log."""

from __future__ import annotations

import datetime as dt
import decimal
import json
import time
from dataclasses import dataclass

import psycopg
from psycopg import sql as pgsql

# Columns the agent role may not read (personal or restricted data). The semantic layer does not
# model them; the grants make sure the text-to-SQL path cannot read them either.
BLOCKED = {
    "dim_customers": {"contact_name", "contact_email", "contact_phone"},
    "dim_sales_reps": {"full_name", "email", "annual_salary"},
}

AUDIT_DDL = """
CREATE SCHEMA IF NOT EXISTS agent_audit;
CREATE TABLE IF NOT EXISTS agent_audit.query_log (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    principal text NOT NULL,
    question text,
    route text NOT NULL,           -- governed | sql_unverified | declined
    spec jsonb,                    -- metric query (governed route)
    sql_executed text,
    decision text NOT NULL,        -- executed | declined | rejected | db_error | llm_error
    reason text,
    row_count int,
    duration_ms int,
    model text,
    llm_cost_usd numeric
);
CREATE OR REPLACE FUNCTION agent_audit.reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'agent_audit.query_log is append-only'; END $$;
DROP TRIGGER IF EXISTS append_only ON agent_audit.query_log;
CREATE TRIGGER append_only BEFORE UPDATE OR DELETE ON agent_audit.query_log
    FOR EACH ROW EXECUTE FUNCTION agent_audit.reject_change();
DROP TRIGGER IF EXISTS append_only_truncate ON agent_audit.query_log;
CREATE TRIGGER append_only_truncate BEFORE TRUNCATE ON agent_audit.query_log
    FOR EACH STATEMENT EXECUTE FUNCTION agent_audit.reject_change();
"""


def setup(admin_dsn: str, role: str, password: str) -> list[str]:
    """Create the agent role with SELECT on the allowed mart columns only, and the audit log."""
    done = []
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        conn.execute(AUDIT_DDL)
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        ident = pgsql.Identifier(role)
        if not exists:
            conn.execute(pgsql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(ident, pgsql.Literal(password)))
        conn.execute(pgsql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(ident))
        conn.execute(pgsql.SQL("ALTER ROLE {} SET statement_timeout = '15s'").format(ident))
        conn.execute(pgsql.SQL("GRANT USAGE ON SCHEMA marts TO {}").format(ident))
        conn.execute(pgsql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA marts FROM {}").format(ident))
        rows = conn.execute("SELECT table_name, column_name FROM information_schema.columns "
                            "WHERE table_schema = 'marts' ORDER BY table_name, ordinal_position").fetchall()
        tables: dict[str, list[str]] = {}
        for t, c in rows:
            if c not in BLOCKED.get(t, set()):
                tables.setdefault(t, []).append(c)
        for t, cols in tables.items():
            conn.execute(pgsql.SQL("GRANT SELECT ({}) ON marts.{} TO {}").format(
                pgsql.SQL(", ").join(map(pgsql.Identifier, cols)), pgsql.Identifier(t), ident))
            done.append(f"marts.{t}: {len(cols)} columns")
    return done


@dataclass
class Result:
    columns: list[str]
    rows: list[tuple]
    duration_ms: int
    truncated: bool


def run_readonly(dsn: str, sql: str, max_rows: int = 1000, timeout_ms: int = 15000) -> Result:
    t0 = time.monotonic()
    with psycopg.connect(dsn) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute(f"SET LOCAL statement_timeout = {int(timeout_ms)}")
        cur = conn.execute(sql)
        rows = cur.fetchmany(max_rows + 1)
        cols = [d.name for d in cur.description or []]
        conn.rollback()
    return Result(cols, rows[:max_rows], int((time.monotonic() - t0) * 1000), len(rows) > max_rows)


def to_jsonable(v):
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    return v


class Audit:
    def __init__(self, dsn: str | None):
        self.dsn = dsn

    def write(self, **kw) -> None:
        if not self.dsn:
            return
        if kw.get("spec") is not None:
            kw["spec"] = json.dumps(kw["spec"])
        cols = list(kw)
        q = pgsql.SQL("INSERT INTO agent_audit.query_log ({}) VALUES ({})").format(
            pgsql.SQL(", ").join(map(pgsql.Identifier, cols)), pgsql.SQL(", ").join([pgsql.Placeholder()] * len(cols)))
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(q, [kw[c] for c in cols])

    def tail(self, n: int = 5) -> list[tuple]:
        with psycopg.connect(self.dsn) as conn:
            return conn.execute("SELECT id, at, principal, route, decision, left(question, 60), row_count, model "
                                "FROM agent_audit.query_log ORDER BY id DESC LIMIT %s", (n,)).fetchall()
