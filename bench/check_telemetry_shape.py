"""Verify target_app telemetry shape against the real Sentinel backend.

Runs four seeded MOCK scenarios (baseline, latency, loop, ratelimit), flushes
events via TelemetryClient, reads stored events back through
GET /api/v1/apps/{app_id}/telemetry, validates all required v1 contract fields,
and prints per-field coverage plus MOCK run observations (not targets).

Exits 0 iff all four runs pass with zero missing/invalid fields and zero
rejected events; exits non-zero otherwise.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import secrets
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from client import ConfigManager, TelemetryClient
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

_UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VALID_ERROR_CATEGORIES = frozenset(
    {"timeout", "rate_limit", "provider_error", "invalid_output", "internal"}
)
_REQUIRED_V1_FIELDS = (
    "event_id",
    "app_id",
    "request_id",
    "timestamp",
    "config_version",
    "latency_ms",
    "tokens_in",
    "tokens_out",
    "iterations",
    "cache_hit",
    "provider",
    "model",
    "status",
    "error_category",
    "prompt_hash",
    "task_completed",
    "estimated_cost",
    "pricing_assumptions",
    "replay_case_id",
)


def _nearest_rank_p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[idx], 3)


def _validate_event_shape(
    ev: dict[str, Any], *, expected_app_id: str, expected_config_version: int
) -> list[str]:
    errors: list[str] = []
    for field in _REQUIRED_V1_FIELDS:
        if field not in ev:
            errors.append(f"missing field '{field}'")

    if errors:
        return errors

    if not isinstance(ev["event_id"], str) or not _UUID4_RE.match(ev["event_id"]):
        errors.append("event_id is not canonical lowercase UUIDv4")
    if ev["app_id"] != expected_app_id:
        errors.append("app_id mismatch")
    if not isinstance(ev["request_id"], str) or not _UUID4_RE.match(ev["request_id"]):
        errors.append("request_id is not canonical lowercase UUIDv4")
    if isinstance(ev["config_version"], bool) or ev["config_version"] != expected_config_version:
        errors.append(
            f"config_version={ev['config_version']} != expected {expected_config_version}"
        )
    if isinstance(ev["latency_ms"], bool) or not isinstance(ev["latency_ms"], (int, float)):
        errors.append("latency_ms must be numeric")
    for int_field in ("tokens_in", "tokens_out", "iterations"):
        val = ev[int_field]
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            errors.append(f"{int_field} must be non-negative int")
    for bool_field in ("cache_hit", "task_completed"):
        if not isinstance(ev[bool_field], bool):
            errors.append(f"{bool_field} must be bool")
    if ev["provider"] != "mock" or ev["model"] != "mock-v1":
        errors.append(f"unexpected provider/model: {ev['provider']}/{ev['model']}")
    if not isinstance(ev["prompt_hash"], str) or not _SHA256_RE.match(ev["prompt_hash"]):
        errors.append("prompt_hash is not 64-char lowercase SHA-256 hex")
    if ev["status"] == "ok":
        if ev["error_category"] is not None:
            errors.append("status=ok requires error_category=null")
    elif ev["status"] == "error":
        if ev["error_category"] not in _VALID_ERROR_CATEGORIES:
            errors.append(f"invalid error_category={ev['error_category']}")
        if ev["task_completed"] is not False:
            errors.append("status=error requires task_completed=false")
    else:
        errors.append(f"invalid status={ev['status']}")

    return errors


def _run_one_scenario(
    backend: BackendHandle,
    scenario: str,
    *,
    requests_count: int,
    seed: int,
    tmp_dir: Path,
) -> dict[str, Any]:
    app_name = f"shape-{scenario}-{secrets.token_hex(3)}"
    reg_status, reg_body = _http_json(
        "POST",
        f"{backend.base_url}/api/v1/apps",
        token=backend.admin_token,
        payload={"name": app_name},
    )
    if reg_status != 201:
        raise RuntimeError(f"App registration failed for {scenario}: HTTP {reg_status} {reg_body}")
    app_id = reg_body["app_id"]
    app_token = reg_body["app_token"]

    cfg_mgr = ConfigManager(
        sentinel_url=backend.base_url,
        app_id=app_id,
        app_token=app_token,
        poll_interval_seconds=5.0,
        lkg_path=tmp_dir / f"lkg_{scenario}.json",
        http_timeout_seconds=5.0,
    )
    assert cfg_mgr.poll_once() is True
    active_version = cfg_mgr.current().version

    telemetry = TelemetryClient(
        sentinel_url=backend.base_url,
        app_id=app_id,
        app_token=app_token,
        config_manager=cfg_mgr,
        data_source="mock",
        max_batch_size=50,
        queue_max_events=2000,
        max_retries=1,
    )
    clock = VirtualClock()
    provider = MockProvider(
        base_latency_ms=40.0,
        latency_jitter_ms=10.0,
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

    def _adapter(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> tuple[int, Any]:
        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        resp = target_http.post(path, headers=headers, json=payload)
        return resp.status_code, resp.json()

    run_record = run_fault_scenario(
        scenario,
        target_url="http://testserver",
        fault_secret=fault_secret,
        seed=seed,
        requests_count=requests_count,
        out_dir=None,
        http_post_json=_adapter,
    )

    while telemetry.status().queue_depth > 0:
        telemetry.flush_once()

    t_status = telemetry.status()

    # Read back all stored events via paginated GET /api/v1/apps/{app_id}/telemetry.
    stored: list[dict[str, Any]] = []
    offset = 0
    while True:
        code, page = _http_json(
            "GET",
            f"{backend.base_url}/api/v1/apps/{app_id}/telemetry?limit=200&offset={offset}",
            token=app_token,
        )
        if code != 200 or not isinstance(page, list):
            raise RuntimeError(f"GET telemetry failed: HTTP {code} {page}")
        stored.extend(page)
        if len(page) < 200:
            break
        offset += 200

    validation_errors: list[str] = []
    seen_ids: set[str] = set()
    by_request: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for ev in stored:
        eid = ev.get("event_id")
        if eid in seen_ids:
            validation_errors.append(f"duplicate event_id stored: {eid}")
        else:
            seen_ids.add(str(eid))
        by_request[str(ev.get("request_id", ""))].extend([ev])
        ev_errs = _validate_event_shape(
            ev, expected_app_id=app_id, expected_config_version=active_version
        )
        validation_errors.extend(ev_errs)

    if t_status.rejected > 0:
        validation_errors.append(
            f"telemetry rejected {t_status.rejected} events (last_error={t_status.last_error})"
        )
    if len(by_request) != requests_count:
        validation_errors.append(
            f"expected {requests_count} distinct request_ids, found {len(by_request)}"
        )

    # Identify the request-level summary event per request_id (largest latency_ms / final span).
    request_events: list[dict[str, Any]] = []
    for req_evs in by_request.values():
        # Final summary event has the largest latency_ms (or is the only event on rate_limit/cache_hit).
        summary_ev = max(req_evs, key=lambda e: (e["iterations"], e["latency_ms"]))
        request_events.append(summary_ev)

    rate_limit_events = [
        e for e in stored if e["status"] == "error" and e["error_category"] == "rate_limit"
    ]
    if scenario == "ratelimit" and not rate_limit_events:
        validation_errors.append(
            "ratelimit scenario produced zero status=error,error_category=rate_limit events"
        )

    latencies = [float(e["latency_ms"]) for e in request_events]
    completed = [e for e in request_events if e["task_completed"]]
    ok_requests = [e for e in request_events if e["status"] == "ok"]
    total_tokens = sum(int(e["tokens_in"]) + int(e["tokens_out"]) for e in request_events)
    tokens_per_completed = (
        round(total_tokens / len(completed), 2) if completed else None
    )

    return {
        "scenario": scenario,
        "data_source": "MOCK",
        "seed": seed,
        "requests_sent": run_record.requests_sent,
        "stored_events": len(stored),
        "distinct_request_ids": len(by_request),
        "telemetry_rejected": t_status.rejected,
        "p95_latency_ms": _nearest_rank_p95(latencies),
        "tokens_per_completed_task_mock_est": tokens_per_completed,
        "completion_rate": round(len(completed) / max(1, len(request_events)), 4),
        "success_rate": round(len(ok_requests) / max(1, len(request_events)), 4),
        "rate_limit_errors": len(rate_limit_events),
        "validation_errors": validation_errors[:10],
        "passed": len(validation_errors) == 0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify target_app telemetry shape against Sentinel backend."
    )
    parser.add_argument("--requests", type=int, default=20)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)

    raw_dir = os.getenv("SENTINEL_BACKEND_DIR", "").strip()
    backend_dir = Path(raw_dir) if raw_dir else None
    use_real = backend_dir is not None and (backend_dir / "sentinel" / "api.py").exists()
    mode = "REAL BACKEND" if use_real else "MOCK BACKEND"

    with tempfile.TemporaryDirectory(prefix="sentinel_shape_") as tmp_str:
        tmp_dir = Path(tmp_str)
        port = _free_port()
        backend = BackendHandle(
            mode=mode,
            base_url=f"http://127.0.0.1:{port}",
            port=port,
            db_path=tmp_dir / ("sentinel.sqlite3" if use_real else "mock_state.json"),
            admin_token=secrets.token_urlsafe(32),
            operator_token=secrets.token_urlsafe(32),
            backend_dir=backend_dir if use_real else None,
            log_path=tmp_dir / "backend.log",
        )
        print(f"[telemetry-shape] Backend mode: {mode} | Seed: {args.seed} | Requests/scenario: {args.requests}")
        backend.start()
        try:
            results = [
                _run_one_scenario(
                    backend,
                    scenario,
                    requests_count=args.requests,
                    seed=args.seed,
                    tmp_dir=tmp_dir,
                )
                for scenario in ("baseline", "latency", "loop", "ratelimit")
            ]
        finally:
            backend.stop()

    print(json.dumps({"backend_mode": mode, "data_source": "MOCK", "runs": results}, indent=2))
    all_passed = all(r["passed"] for r in results)
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
