"""Connection settings from the environment (same variables as warehouse/profiles.yml)."""

from __future__ import annotations

import os

AGENT_ROLE = "mfa_agent"
AGENT_PASSWORD = os.environ.get("MFA_AGENT_PASSWORD", "agent-pw")


def _base() -> str:
    host = os.environ.get("MFA_PGHOST", "127.0.0.1")
    port = os.environ.get("MFA_PGPORT", "5432")
    db = os.environ.get("MFA_PGDATABASE", "postgres")
    return f"host={host} port={port} dbname={db}"


def admin_dsn() -> str:
    return f"{_base()} user={os.environ.get('MFA_PGUSER', 'postgres')} password={os.environ.get('MFA_PGPASSWORD', 'pw')}"


def agent_dsn() -> str:
    return f"{_base()} user={AGENT_ROLE} password={AGENT_PASSWORD}"
