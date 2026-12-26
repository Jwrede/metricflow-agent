import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SEMANTIC = ROOT / "warehouse/target/semantic_manifest.json"

needs_db = pytest.mark.skipif(not os.environ.get("MFA_TEST_DB"), reason="set MFA_TEST_DB=1 with a built warehouse")


@pytest.fixture(scope="session")
def layer():
    if not SEMANTIC.exists():
        pytest.skip("run `dbt parse --project-dir warehouse` first")
    from metricflow_agent.semantic import SemanticLayer
    return SemanticLayer(SEMANTIC)
