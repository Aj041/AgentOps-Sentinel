"""Integration test suite running all five controlled cases twice (flaky guard).

Requires SENTINEL_BACKEND_DIR pointing to Person 1's real `origin/backend`
checkout. Never weakens assertions and attributes failures cleanly to Person 1
or Person 2 with redacted context.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from bench.run_all_cases import FIVE_CASES, run_controlled_case


@pytest.mark.integration
@pytest.mark.parametrize(("case_name", "expected_status"), FIVE_CASES)
def test_five_controlled_cases_stable_twice(
    tmp_path: Path, case_name: str, expected_status: str
) -> None:
    raw_dir = os.getenv("SENTINEL_BACKEND_DIR", "").strip()
    backend_dir = Path(raw_dir) if raw_dir else None
    if backend_dir is None or not (backend_dir / "sentinel" / "api.py").exists():
        pytest.skip("SENTINEL_BACKEND_DIR not set to real backend checkout.")

    run1 = run_controlled_case(
        case_name, backend_dir=backend_dir, seed=42, out_dir=tmp_path
    )
    run2 = run_controlled_case(
        case_name, backend_dir=backend_dir, seed=42, out_dir=tmp_path
    )

    assert run1["final_incident_status"] == run2["final_incident_status"], (
        f"Flaky result on {case_name}: run1={run1['final_incident_status']} "
        f"vs run2={run2['final_incident_status']}"
    )
    assert run1["passed"] and run2["passed"], (
        f"Case {case_name} failed | expected={expected_status} "
        f"got={run1['final_incident_status']} | owner={run1.get('owner_if_failed')} | "
        f"reason={run1.get('failure_reason')}"
    )
    # Config versions must be strictly increasing.
    versions = run1["config_versions"]
    assert versions == sorted(set(versions)) and versions[0] == 1
