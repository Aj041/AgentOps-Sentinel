"""Integration tests proving live config & rollback adoption on the REAL backend.

Exercises ConfigManager + TargetAgent + TelemetryClient against a live checkout
of Person 1's `origin/backend` (SENTINEL_BACKEND_DIR) with zero restarts.
Measures and prints `adoption_delay_seconds` (labelled MEASURED).
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from client import ConfigManager, ConfigState, TelemetryClient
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

POLL_INTERVAL_SECONDS = 0.25


@pytest.fixture(scope="module")
def real_backend(tmp_path_factory: pytest.TempPathFactory) -> BackendHandle:
    raw_dir = os.getenv("SENTINEL_BACKEND_DIR", "").strip()
    backend_dir = Path(raw_dir) if raw_dir else None
    if backend_dir is None or not (backend_dir / "sentinel" / "api.py").exists():
        pytest.skip("SENTINEL_BACKEND_DIR not set to real backend checkout.")

    tmp_dir = tmp_path_factory.mktemp("sentinel_adopt")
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
    handle.start()
    try:
        yield handle
    finally:
        handle.stop()


@pytest.mark.integration
def test_live_apply_in_flight_isolation_and_rollback_adoption(
    real_backend: BackendHandle, tmp_path: Path
) -> None:
    """Prove live apply v1->v2, in-flight v1 isolation, rollback v2->v3, and edge cases."""
    reg_code, reg = _http_json(
        "POST",
        f"{real_backend.base_url}/api/v1/apps",
        token=real_backend.admin_token,
        payload={"name": f"adopt-{secrets.token_hex(3)}"},
    )
    assert reg_code == 201
    app_id = reg["app_id"]
    app_token = reg["app_token"]

    lkg_path = tmp_path / "lkg_adopt.json"
    cfg_mgr = ConfigManager(
        sentinel_url=real_backend.base_url,
        app_id=app_id,
        app_token=app_token,
        poll_interval_seconds=POLL_INTERVAL_SECONDS,
        lkg_path=lkg_path,
        http_timeout_seconds=2.0,
        jitter_fn=lambda _lo, _hi: 0.0,
    )
    telemetry = TelemetryClient(
        sentinel_url=real_backend.base_url,
        app_id=app_id,
        app_token=app_token,
        config_manager=cfg_mgr,
        max_batch_size=25,
        queue_max_events=500,
        max_retries=1,
    )

    # Gate allows pausing one request in-flight on v1 while v2 is published & adopted.
    in_flight_entered = threading.Event()
    release_in_flight = threading.Event()
    gate_armed = {"value": False}

    base_provider = MockProvider(
        base_latency_ms=10.0,
        latency_jitter_ms=0.0,
        fault_state=FaultState(),
        clock=VirtualClock(),
    )

    class _GatedProvider:
        fault_state = base_provider.fault_state

        def complete(self, messages: Any, tools: Any = None, seed: Any = None) -> Any:
            if gate_armed["value"]:
                gate_armed["value"] = False
                in_flight_entered.set()
                release_in_flight.wait(timeout=5.0)
            return base_provider.complete(messages, tools=tools, seed=seed)

    agent = TargetAgent(
        config_manager=cfg_mgr,
        telemetry_client=telemetry,
        provider=_GatedProvider(),  # type: ignore[arg-type]
        clock=VirtualClock(),
    )
    target_http = TestClient(create_app(agent))

    cfg_mgr.start()
    try:
        # 1. Wait for bootstrap v1 adoption.
        deadline = time.monotonic() + (POLL_INTERVAL_SECONDS * 4)
        while cfg_mgr.current().version != 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert target_http.get("/state").json()["config_version"] == 1

        # Start an in-flight request while active config is v1.
        gate_armed["value"] = True
        in_flight_result: dict[str, Any] = {}

        def _run_in_flight() -> None:
            resp = target_http.post(
                "/ask", json={"question": "In-flight baseline request on v1"}
            )
            in_flight_result.update(resp.json())

        t_req = threading.Thread(target=_run_in_flight)
        t_req.start()
        assert in_flight_entered.wait(timeout=2.0)

        # 2. Apply v2 (cache.enabled=True) on the real backend and measure adoption delay.
        apply_ts = time.monotonic()
        upd_code, upd_body = real_backend.advance_config(
            app_id, expected_version=1, cache_enabled=True
        )
        assert upd_code == 201 and upd_body["version"] == 2

        deadline = time.monotonic() + (POLL_INTERVAL_SECONDS * 2.5)
        while target_http.get("/state").json()["config_version"] != 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert target_http.get("/state").json()["config_version"] == 2

        # Send two identical requests on v2 (second must be a cache hit, no restart!).
        q = "What is the exact-match caching policy in the corpus?"
        v2_first = target_http.post("/ask", json={"question": q}).json()
        adoption_delay_s = round(time.monotonic() - apply_ts, 4)
        v2_second = target_http.post("/ask", json={"question": q}).json()

        print(
            f"\n[adoption-timing] MEASURED adoption_delay_seconds={adoption_delay_s}s "
            f"(poll_interval_seconds={POLL_INTERVAL_SECONDS}s, limit={2 * POLL_INTERVAL_SECONDS}s)"
        )
        assert adoption_delay_s < (POLL_INTERVAL_SECONDS * 2.5)
        assert v2_first["config_version"] == 2
        assert v2_first["cache_hit"] is False
        assert v2_second["config_version"] == 2
        assert v2_second["cache_hit"] is True

        # Release the in-flight request: it MUST finish on v1!
        release_in_flight.set()
        t_req.join(timeout=3.0)
        assert in_flight_result["config_version"] == 1
        assert in_flight_result["cache_hit"] is False

        # Flush telemetry and verify both v1 and v2 events are stored accurately.
        while telemetry.status().queue_depth > 0:
            telemetry.flush_once()
        t_code, stored = _http_json(
            "GET",
            f"{real_backend.base_url}/api/v1/apps/{app_id}/telemetry?limit=100",
            token=app_token,
        )
        assert t_code == 200
        versions_seen = {ev["config_version"] for ev in stored}
        assert {1, 2}.issubset(versions_seen)

        # 3. Rollback to v1 content as NEW higher version v3 (applied_by="rollback").
        rb_code, rb_body = real_backend.advance_config(
            app_id, expected_version=2, rollback_to=1
        )
        assert rb_code == 201 and rb_body["version"] == 3 and rb_body["applied_by"] == "rollback"

        deadline = time.monotonic() + (POLL_INTERVAL_SECONDS * 2.5)
        while target_http.get("/state").json()["config_version"] != 3 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert target_http.get("/state").json()["config_version"] == 3

        # Baseline behavior restored (cache disabled again) & telemetry carries version 3!
        v3_a = target_http.post("/ask", json={"question": q}).json()
        v3_b = target_http.post("/ask", json={"question": q}).json()
        assert v3_a["config_version"] == 3 and v3_a["cache_hit"] is False
        assert v3_b["config_version"] == 3 and v3_b["cache_hit"] is False

        while telemetry.status().queue_depth > 0:
            telemetry.flush_once()
        _, stored_after_rb = _http_json(
            "GET",
            f"{real_backend.base_url}/api/v1/apps/{app_id}/telemetry?limit=100",
            token=app_token,
        )
        assert any(ev["config_version"] == 3 for ev in stored_after_rb)
    finally:
        release_in_flight.set()
        cfg_mgr.stop(timeout=2.0)

    # 4. Edge case: client offline while TWO versions (v4, v5) are published ->
    # jumps directly to v5 without adopting intermediate v4.
    adopted_before_offline = cfg_mgr.status().adopted_count
    assert real_backend.advance_config(app_id, expected_version=3, cache_enabled=True)[0] == 201
    assert real_backend.advance_config(app_id, expected_version=4, cache_enabled=False)[0] == 201

    assert cfg_mgr.poll_once() is True
    assert cfg_mgr.current().version == 5
    assert cfg_mgr.status().adopted_count == adopted_before_offline + 1

    # 5. Edge case: client restart while backend unreachable -> loads v5 from LKG,
    # then catches up to v6 when backend returns.
    restarted = ConfigManager(
        sentinel_url="http://127.0.0.1:1",
        app_id=app_id,
        app_token=app_token,
        poll_interval_seconds=POLL_INTERVAL_SECONDS,
        lkg_path=lkg_path,
        http_timeout_seconds=0.5,
    )
    assert restarted.current().version == 5
    assert restarted.status().state == ConfigState.STALE

    # Malformed version published by mistake -> rejected, v5 kept, status DEGRADED.
    malformed_mgr = ConfigManager(
        sentinel_url=real_backend.base_url,
        app_id=app_id,
        app_token=app_token,
        poll_interval_seconds=POLL_INTERVAL_SECONDS,
        lkg_path=lkg_path,
        http_get=lambda *_a: (200, '{"version": 6, "bad_key": true}'),
    )
    assert malformed_mgr.current().version == 5
    assert malformed_mgr.poll_once() is False
    assert malformed_mgr.current().version == 5
    assert malformed_mgr.status().rejected_count == 1
    assert malformed_mgr.status().state == ConfigState.DEGRADED

    # Catch up to v6 on the real backend.
    assert real_backend.advance_config(app_id, expected_version=5, cache_enabled=True)[0] == 201
    catchup = ConfigManager(
        sentinel_url=real_backend.base_url,
        app_id=app_id,
        app_token=app_token,
        poll_interval_seconds=POLL_INTERVAL_SECONDS,
        lkg_path=lkg_path,
        http_timeout_seconds=2.0,
    )
    assert catchup.current().version == 5
    assert catchup.poll_once() is True
    assert catchup.current().version == 6
    assert catchup.status().state == ConfigState.OK
