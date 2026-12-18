"""End-to-end Phase 3 integration test: fault -> detection -> investigation -> proposal.

Exercises the REAL Sentinel backend (origin/backend checkout pointed to by
SENTINEL_BACKEND_DIR) with mock investigator provider, real client, real
target_app, and real fault injector. Never applies any proposal and never
alters backend detector thresholds.
"""

from __future__ import annotations

import json
import os
import secrets
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from client import ConfigManager, TelemetryClient
from client.telemetry import redact_text
from faults.run import run_fault_scenario
from target_app import (
    FaultState,
    MockProvider,
    TargetAgent,
    VirtualClock,
    create_app,
)
from tests.integration.test_client_backend_smoke import (
    BackendHandle,
    _free_port,
    _http_json,
)

CASE_TIMEOUT_SECONDS = 30.0

ALLOWED_KEYS_BY_CATEGORY: dict[str, set[str]] = {
    "latency": {"cache"},
    "runaway": {"agent"},
    "rate_limit": {"retry", "provider"},
}


@pytest.fixture(scope="module")
def real_backend(tmp_path_factory: pytest.TempPathFactory) -> BackendHandle:
    raw_dir = os.getenv("SENTINEL_BACKEND_DIR", "").strip()
    backend_dir = Path(raw_dir) if raw_dir else None
    if backend_dir is None or not (backend_dir / "sentinel" / "api.py").exists():
        pytest.skip(
            "SENTINEL_BACKEND_DIR is not set to a real backend checkout; "
            "skipping real-backend fault-to-proposal test."
        )

    tmp_dir = tmp_path_factory.mktemp("sentinel_p3")
    port = _free_port()
    handle = BackendHandle(
        mode="REAL BACKEND",
        base_url=f"http://127.0.0.1:{port}",
        port=port,
        db_path=tmp_dir / "sentinel.sqlite3",
        admin_token=secrets.token_urlsafe(32),
        operator_token=secrets.token_urlsafe(32),
        backend_dir=backend_dir,
        log_path=tmp_dir / "backend.log",
    )
    print(
        f"\n[fault-to-proposal] DATA_SOURCE=MOCK | INVESTIGATOR_PROVIDER=mock | "
        f"REAL BACKEND at {handle.base_url}"
    )
    handle.start()
    try:
        yield handle
    finally:
        handle.stop()


def _triage_dump(
    backend: BackendHandle,
    app_id: str,
    app_token: str,
    incident_id: str | None,
) -> str:
    secrets_tuple = (backend.admin_token, backend.operator_token, app_token)
    parts: list[str] = []
    if incident_id:
        _, inc = _http_json(
            "GET",
            f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}",
            token=app_token,
        )
        _, tl = _http_json(
            "GET",
            f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}/timeline",
            token=app_token,
        )
        parts.append(f"INCIDENT: {json.dumps(inc)}")
        parts.append(f"TIMELINE: {json.dumps(tl)}")
    return redact_text("\n".join(parts), secrets_tuple)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("fault_name", "expected_category", "baseline_count", "fault_count"),
    [
        ("latency", "latency", 25, 25),
        ("loop", "runaway", 5, 6),
        ("ratelimit", "rate_limit", 5, 16),
    ],
)
def test_fault_to_proposal_loop(
    real_backend: BackendHandle,
    tmp_path: Path,
    fault_name: str,
    expected_category: str,
    baseline_count: int,
    fault_count: int,
) -> None:
    """Verify baseline -> fault -> DETECTED -> investigation -> PROPOSED (not applied)."""
    started = time.monotonic()
    print(
        f"\n[fault-to-proposal] case={fault_name} expected_category={expected_category} "
        "data_source=MOCK investigator_provider=mock"
    )

    # 1. Register isolated app for this fault scenario.
    reg_status, reg_body = _http_json(
        "POST",
        f"{real_backend.base_url}/api/v1/apps",
        token=real_backend.admin_token,
        payload={"name": f"p3-{fault_name}-{secrets.token_hex(3)}"},
    )
    assert reg_status == 201, f"Registration failed (owner: Person 1): {reg_body}"
    app_id = reg_body["app_id"]
    app_token = reg_body["app_token"]

    cfg_mgr = ConfigManager(
        sentinel_url=real_backend.base_url,
        app_id=app_id,
        app_token=app_token,
        poll_interval_seconds=5.0,
        lkg_path=tmp_path / f"lkg_{fault_name}.json",
        http_timeout_seconds=5.0,
    )
    assert cfg_mgr.poll_once() is True
    assert cfg_mgr.current().version == 1

    # Capture events through TelemetryClient; stamp baseline timestamps in the
    # preceding baseline window ([now - 3900s, now - 300s)) so detectors see a
    # real healthy baseline before the current 300s observation window.
    baseline_time_offset_s = 600.0
    in_baseline_phase = True

    def _post_with_window_timestamp(
        url: str, headers: dict[str, str], body: str, timeout: float
    ) -> tuple[int, str]:
        parsed = json.loads(body)
        if in_baseline_phase:
            ts = datetime.now(UTC) - timedelta(seconds=baseline_time_offset_s)
            parsed["timestamp"] = ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        code, resp = _http_json(
            "POST",
            url,
            token=headers.get("Authorization", "").replace("Bearer ", ""),
            payload=parsed,
            timeout=timeout,
        )
        return code, json.dumps(resp)

    telemetry = TelemetryClient(
        sentinel_url=real_backend.base_url,
        app_id=app_id,
        app_token=app_token,
        config_manager=cfg_mgr,
        data_source="mock",
        max_batch_size=50,
        queue_max_events=2000,
        max_retries=1,
        http_post=_post_with_window_timestamp,
    )

    clock = VirtualClock()
    provider = MockProvider(
        base_latency_ms=40.0,
        latency_jitter_ms=5.0,
        fault_state=FaultState(),
        clock=clock,
    )
    agent = TargetAgent(
        config_manager=cfg_mgr,
        telemetry_client=telemetry,
        provider=provider,
        clock=clock,
    )
    fault_secret = secrets.token_urlsafe(16)
    target_http = TestClient(create_app(agent, fault_control_secret=fault_secret))

    def _target_post(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> tuple[int, Any]:
        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        resp = target_http.post(path, headers=headers, json=payload)
        return resp.status_code, resp.json()

    # 2. Run baseline traffic in baseline window, then flush.
    in_baseline_phase = True
    run_fault_scenario(
        "baseline",
        target_url="http://testserver",
        fault_secret=fault_secret,
        seed=42,
        requests_count=baseline_count,
        out_dir=None,
        http_post_json=_target_post,
    )
    while telemetry.status().queue_depth > 0:
        telemetry.flush_once()
    assert telemetry.status().rejected == 0

    # 3. Run fault traffic in current observation window, then flush.
    in_baseline_phase = False
    run_fault_scenario(
        fault_name,
        target_url="http://testserver",
        fault_secret=fault_secret,
        seed=42,
        requests_count=fault_count,
        out_dir=None,
        http_post_json=_target_post,
    )
    while telemetry.status().queue_depth > 0:
        telemetry.flush_once()
    assert telemetry.status().rejected == 0

    # 4. Trigger detection and assert exactly one DETECTED incident of expected_category.
    det_status, det_body = _http_json(
        "POST",
        f"{real_backend.base_url}/api/v1/apps/{app_id}/detectors/run",
        token=app_token,
    )
    assert det_status == 200, (
        f"[STAGE=DETECTION | owner=Person 1] detectors/run failed: {det_status} {det_body}"
    )

    inc_status, incidents = _http_json(
        "GET",
        f"{real_backend.base_url}/api/v1/apps/{app_id}/incidents?category={expected_category}",
        token=app_token,
    )
    assert inc_status == 200
    assert len(incidents) == 1, (
        f"[STAGE=DETECTION | owner=Person 1/2] Expected 1 '{expected_category}' incident, "
        f"got {len(incidents)}. Findings: {json.dumps(det_body)}"
    )
    incident = incidents[0]
    incident_id = incident["incident_id"]
    assert incident["state"] == "DETECTED", (
        f"[STAGE=DETECTION | owner=Person 1] Expected DETECTED, got {incident['state']}.\n"
        f"{_triage_dump(real_backend, app_id, app_token, incident_id)}"
    )

    # 5. Trigger synchronous investigation via privileged operator token.
    inv_status, inv_report = _http_json(
        "POST",
        f"{real_backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}/investigations",
        token=real_backend.operator_token,
        timeout=CASE_TIMEOUT_SECONDS,
    )
    assert inv_status == 201, (
        f"[STAGE=INVESTIGATION | owner=Person 1] POST investigations returned {inv_status}: "
        f"{inv_report}\n{_triage_dump(real_backend, app_id, app_token, incident_id)}"
    )
    assert inv_report["status"] == "COMPLETED", (
        f"[STAGE=INVESTIGATION | owner=Person 1] Investigation did not complete: {inv_report}\n"
        f"{_triage_dump(real_backend, app_id, app_token, incident_id)}"
    )
    assert inv_report["provider"] == "mock"

    # 6. Verify incident reached PROPOSED within time budget.
    assert (time.monotonic() - started) <= CASE_TIMEOUT_SECONDS, (
        f"[STAGE=INVESTIGATION | TIMEOUT]\n{_triage_dump(real_backend, app_id, app_token, incident_id)}"
    )
    _, updated_inc = _http_json(
        "GET",
        f"{real_backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}",
        token=app_token,
    )
    assert updated_inc["state"] == "PROPOSED", (
        f"[STAGE=PROPOSAL | owner=Person 1] Expected PROPOSED, got {updated_inc['state']}.\n"
        f"{_triage_dump(real_backend, app_id, app_token, incident_id)}"
    )

    # 7. Verify proposal exists, touches only allowed runbook keys, and <= 3 LLM calls.
    proposal = inv_report.get("proposal")
    assert proposal is not None, (
        f"[STAGE=PROPOSAL | owner=Person 1] Missing proposal in report: {inv_report}"
    )
    changed_keys = set(proposal.get("changes", {}).keys())
    allowed = ALLOWED_KEYS_BY_CATEGORY[expected_category]
    assert changed_keys and changed_keys.issubset(allowed), (
        f"[STAGE=PROPOSAL | owner=Person 1] Proposal keys {changed_keys} not subset of "
        f"allowed {allowed} for category '{expected_category}'"
    )

    llm_events = [
        e for e in inv_report.get("events", [])
        if e.get("type") in ("llm_call", "model_call") or e.get("event_type") == "llm_call"
    ]
    assert len(llm_events) <= 3, (
        f"[STAGE=INVESTIGATION | owner=Person 1] Exceeded 3-LLM-call cap: {len(llm_events)}"
    )

    # 8. Assert NOTHING was applied: active config is still version 1 and target_app
    # still behaves per baseline (cache disabled).
    cfg_status, active_cfg = _http_json(
        "GET",
        f"{real_backend.base_url}/api/v1/apps/{app_id}/config",
        token=app_token,
    )
    assert cfg_status == 200
    assert active_cfg["version"] == 1
    assert active_cfg["applied_by"] == "bootstrap"

    assert cfg_mgr.poll_once() is False
    assert cfg_mgr.current().version == 1
    q = "What is the exact-match caching policy in the corpus?"
    r1 = target_http.post("/ask", json={"question": q}).json()
    r2 = target_http.post("/ask", json={"question": q}).json()
    assert r1["config_version"] == 1
    assert r2["cache_hit"] is False
