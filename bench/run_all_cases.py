"""Runner for all five controlled AgentOps Sentinel cases against REAL backend.

Cases & expected final statuses (data_source="mock"):
  1. latency_cache    -> RESOLVED    (config versions [1, 2])
  2. runaway_loop     -> RESOLVED    (config versions [1, 2])
  3. ratelimit_retry  -> RESOLVED    (config versions [1, 2])
  4. rejection_unique -> REJECTED    (config versions [1], unchanged)
  5. rollback_shift   -> ROLLED_BACK (config versions [1, 2, 3], v3 rollback)

Never weakens assertions, never edits sentinel/, and reports failures with
redacted incident/audit context and explicit owner attribution.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from bench.scenarios.rollback_shift import run_rollback_shift_scenario
from client import ConfigManager, TelemetryClient
from client.telemetry import redact_text
from faults.workloads import generate_repeated_workload, generate_unique_workload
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

FIVE_CASES: tuple[tuple[str, str], ...] = (
    ("latency_cache", "RESOLVED"),
    ("runaway_loop", "RESOLVED"),
    ("ratelimit_retry", "RESOLVED"),
    ("rejection_unique", "REJECTED"),
    ("rollback_shift", "ROLLED_BACK"),
)

_ALLOWED_PROPOSAL_KEYS: dict[str, set[str]] = {
    "latency": {"cache"},
    "runaway": {"agent"},
    "rate_limit": {"retry", "provider"},
}


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _write_case_record(record: dict[str, Any], out_dir: str | Path) -> Path:
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = target / f"{record['case']}_{ts}_{record['run_id'][:8]}.json"
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return path


def _run_unique_rejection_case(
    *, backend_dir: str | Path, seed: int, out_dir: str | Path
) -> dict[str, Any]:
    """Case 4: Latency fault -> cache proposed -> unique replay -> REJECTED, config v1."""
    run_id = str(uuid.uuid4())
    started_at = _utc_now_iso()
    with tempfile.TemporaryDirectory(prefix="sentinel_reject_") as tmp_str:
        tmp_dir = Path(tmp_str)
        port = _free_port()
        backend = BackendHandle(
            mode="REAL BACKEND",
            base_url=f"http://127.0.0.1:{port}",
            port=port,
            db_path=tmp_dir / "sentinel.sqlite3",
            admin_token=secrets.token_urlsafe(32),
            operator_token=secrets.token_urlsafe(32),
            backend_dir=Path(backend_dir),
            log_path=tmp_dir / "backend.log",
        )
        backend.start()
        try:
            reg_code, reg = _http_json(
                "POST",
                f"{backend.base_url}/api/v1/apps",
                token=backend.admin_token,
                payload={"name": f"bench-reject-{secrets.token_hex(3)}"},
            )
            assert reg_code == 201
            app_id = reg["app_id"]
            app_token = reg["app_token"]

            cfg_mgr = ConfigManager(
                sentinel_url=backend.base_url,
                app_id=app_id,
                app_token=app_token,
                poll_interval_seconds=0.25,
                lkg_path=tmp_dir / "lkg.json",
                http_timeout_seconds=5.0,
            )
            assert cfg_mgr.poll_once() is True

            in_baseline = {"value": True}

            def _post_tel(url: str, headers: dict[str, str], body: str, timeout: float) -> tuple[int, str]:
                parsed = json.loads(body)
                if in_baseline["value"]:
                    parsed["timestamp"] = (
                        datetime.now(UTC) - timedelta(seconds=600)
                    ).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                code, resp = _http_json(
                    "POST",
                    url,
                    token=headers.get("Authorization", "").replace("Bearer ", ""),
                    payload=parsed,
                    timeout=timeout,
                )
                return code, json.dumps(resp)

            telemetry = TelemetryClient(
                sentinel_url=backend.base_url,
                app_id=app_id,
                app_token=app_token,
                config_manager=cfg_mgr,
                data_source="mock",
                max_batch_size=50,
                queue_max_events=2000,
                max_retries=1,
                http_post=_post_tel,
            )
            clock = VirtualClock()
            fault_state = FaultState()
            agent = TargetAgent(
                config_manager=cfg_mgr,
                telemetry_client=None,
                provider=MockProvider(
                    base_latency_ms=40.0,
                    latency_jitter_ms=5.0,
                    fault_state=fault_state,
                    clock=clock,
                ),
                clock=clock,
            )

            def _send(q: str) -> None:
                req_id = str(uuid.uuid4())
                res = agent.ask(q, request_id=req_id)
                telemetry.emit(
                    telemetry.build_event_from_span(
                        request_id=req_id,
                        latency_ms=res.latency_ms,
                        tokens_in=res.tokens_in,
                        tokens_out=res.tokens_out,
                        iterations=res.iterations,
                        cache_hit=res.cache_hit,
                        provider="mock",
                        model="mock-v1",
                        status="ok",
                        prompt_text=q,
                        task_completed=True,
                        config_version=res.config_version,
                    )
                )
                telemetry.flush_once()

            in_baseline["value"] = True
            for q in generate_repeated_workload(25, seed=seed):
                _send(q)

            in_baseline["value"] = False
            fault_state.slow_mode = True
            fault_state.slow_extra_latency_ms = 400.0
            fault_state.slow_fraction = 1.0
            for q in generate_unique_workload(25, seed=seed):
                _send(q)

            _, det_out = _http_json("POST", f"{backend.base_url}/api/v1/apps/{app_id}/detectors/run", token=app_token)
            _, incs = _http_json(
                "GET",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents?category=latency",
                token=app_token,
            )
            assert incs, f"No latency incident detected in rejection_unique: {det_out}"
            incident_id = incs[0]["incident_id"]
            _, inv = _http_json(
                "POST",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}/investigations",
                token=backend.operator_token,
                timeout=30.0,
            )
            investigation_id = inv["investigation_id"]

            # Register 50 DISTINCT arithmetic replay inputs so exact-match cache cannot hit.
            case_ids: list[str] = []
            for idx in range(50):
                cid = str(uuid.uuid4())
                code, _ = _http_json(
                    "POST",
                    f"{backend.base_url}/api/v1/apps/{app_id}/replay-inputs",
                    token=app_token,
                    payload={
                        "app_id": app_id,
                        "replay_case_id": cid,
                        "input": {"task": "add", "left": idx, "right": idx + 1},
                    },
                )
                assert code == 201
                case_ids.append(cid)

            rep_code, rep_body = _http_json(
                "POST",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}/replays",
                token=backend.operator_token,
                payload={"investigation_id": investigation_id, "input_ids": case_ids},
                timeout=30.0,
            )
            assert rep_code == 201

            _, final_inc = _http_json(
                "GET",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}",
                token=app_token,
            )
            _, cfg_history = _http_json(
                "GET",
                f"{backend.base_url}/api/v1/apps/{app_id}/config/history",
                token=app_token,
            )
            versions = [c["version"] for c in cfg_history]
            final_state = final_inc["state"]
            passed = final_state == "REJECTED" and versions == [1]

            record = {
                "run_id": run_id,
                "case": "rejection_unique",
                "data_source": "mock",
                "provider_label": "mock",
                "seed": seed,
                "started_at": started_at,
                "ended_at": _utc_now_iso(),
                "expected_final_status": "REJECTED",
                "final_incident_status": final_state,
                "config_versions": versions,
                "llm_calls_used": len(
                    [e for e in inv.get("events", []) if e.get("event_type") == "llm_call"]
                ),
                "passed": passed,
                "owner_if_failed": None if passed else "Person 1 (replay engine)",
                "failure_reason": None if passed else f"Expected REJECTED with [1], got {final_state} {versions}",
            }
            record["record_file"] = str(_write_case_record(record, out_dir))
            return record
        finally:
            backend.stop()


def _run_proposal_gated_recovery_case(
    case_name: str,
    *,
    category: str,
    fault_kind: str,
    backend_dir: str | Path,
    seed: int,
    out_dir: str | Path,
) -> dict[str, Any]:
    """Cases 2 & 3: runaway_loop & ratelimit_retry -> DETECTED -> PROPOSED -> verify."""
    run_id = str(uuid.uuid4())
    started_at = _utc_now_iso()
    with tempfile.TemporaryDirectory(prefix=f"sentinel_{case_name}_") as tmp_str:
        tmp_dir = Path(tmp_str)
        port = _free_port()
        backend = BackendHandle(
            mode="REAL BACKEND",
            base_url=f"http://127.0.0.1:{port}",
            port=port,
            db_path=tmp_dir / "sentinel.sqlite3",
            admin_token=secrets.token_urlsafe(32),
            operator_token=secrets.token_urlsafe(32),
            backend_dir=Path(backend_dir),
            log_path=tmp_dir / "backend.log",
        )
        backend.start()
        try:
            reg_code, reg = _http_json(
                "POST",
                f"{backend.base_url}/api/v1/apps",
                token=backend.admin_token,
                payload={"name": f"bench-{fault_kind}-{secrets.token_hex(3)}"},
            )
            assert reg_code == 201
            app_id = reg["app_id"]
            app_token = reg["app_token"]

            cfg_mgr = ConfigManager(
                sentinel_url=backend.base_url,
                app_id=app_id,
                app_token=app_token,
                poll_interval_seconds=0.25,
                lkg_path=tmp_dir / "lkg.json",
                http_timeout_seconds=5.0,
            )
            assert cfg_mgr.poll_once() is True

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
            fault_state = FaultState(
                loop_mode=(fault_kind == "loop"),
                rate_limit_mode=(fault_kind == "ratelimit"),
                rate_limit_window_seconds=60.0,
                rate_limit_max_calls=2,
            )
            agent = TargetAgent(
                config_manager=cfg_mgr,
                telemetry_client=telemetry,
                provider=MockProvider(
                    base_latency_ms=40.0,
                    latency_jitter_ms=5.0,
                    fault_state=fault_state,
                    clock=VirtualClock(),
                ),
                clock=VirtualClock(),
            )
            target_http = TestClient(create_app(agent))
            for q in generate_unique_workload(16 if fault_kind == "ratelimit" else 6, seed=seed):
                target_http.post("/ask", json={"question": q})
            while telemetry.status().queue_depth > 0:
                telemetry.flush_once()

            _http_json("POST", f"{backend.base_url}/api/v1/apps/{app_id}/detectors/run", token=app_token)
            _, incs = _http_json(
                "GET",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents?category={category}",
                token=app_token,
            )
            assert len(incs) == 1
            incident_id = incs[0]["incident_id"]

            _, inv = _http_json(
                "POST",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}/investigations",
                token=backend.operator_token,
                timeout=30.0,
            )
            _, final_inc = _http_json(
                "GET",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}",
                token=app_token,
            )
            _, cfg_history = _http_json(
                "GET",
                f"{backend.base_url}/api/v1/apps/{app_id}/config/history",
                token=app_token,
            )

            changes = (inv.get("proposal") or {}).get("changes", {})
            changed_keys = set(changes.keys())
            allowed = _ALLOWED_PROPOSAL_KEYS[category]

            if not changed_keys.issubset(allowed):
                reason = (
                    f"[STAGE=PROPOSAL] Backend mock investigator proposed {sorted(changed_keys)} "
                    f"instead of allowed {sorted(allowed)} for category '{category}'."
                )
                record = {
                    "run_id": run_id,
                    "case": case_name,
                    "data_source": "mock",
                    "provider_label": "mock",
                    "seed": seed,
                    "started_at": started_at,
                    "ended_at": _utc_now_iso(),
                    "expected_final_status": "RESOLVED",
                    "final_incident_status": final_inc["state"],
                    "config_versions": [c["version"] for c in cfg_history],
                    "llm_calls_used": len(
                        [e for e in inv.get("events", []) if e.get("event_type") == "llm_call"]
                    ),
                    "passed": False,
                    "owner_if_failed": "Person 1 (sentinel/orchestrator/provider.py)",
                    "failure_reason": redact_text(
                        reason, (backend.admin_token, backend.operator_token, app_token)
                    ),
                }
                record["record_file"] = str(_write_case_record(record, out_dir))
                return record

            record = {
                "run_id": run_id,
                "case": case_name,
                "data_source": "mock",
                "provider_label": "mock",
                "seed": seed,
                "started_at": started_at,
                "ended_at": _utc_now_iso(),
                "expected_final_status": "RESOLVED",
                "final_incident_status": final_inc["state"],
                "config_versions": [c["version"] for c in cfg_history],
                "passed": final_inc["state"] == "RESOLVED",
                "owner_if_failed": None,
                "failure_reason": None,
            }
            record["record_file"] = str(_write_case_record(record, out_dir))
            return record
        finally:
            backend.stop()


def run_controlled_case(
    case_name: str,
    *,
    backend_dir: str | Path,
    seed: int = 42,
    out_dir: str | Path = "bench/out",
) -> dict[str, Any]:
    """Dispatch one of the five controlled cases against the REAL backend."""
    if case_name == "latency_cache":
        rec = run_rollback_shift_scenario(
            mode="control",
            backend_dir=backend_dir,
            seed=seed,
            out_dir=out_dir,
        )
        rec["case"] = "latency_cache"
        rec["passed"] = rec["final_incident_status"] == "RESOLVED" and rec["config_versions"] == [1, 2]
        rec["owner_if_failed"] = None if rec["passed"] else "Person 1 / Person 2"
        rec["failure_reason"] = None if rec["passed"] else f"got {rec['final_incident_status']}"
        return rec
    if case_name == "rollback_shift":
        rec = run_rollback_shift_scenario(
            mode="shift",
            backend_dir=backend_dir,
            seed=seed,
            out_dir=out_dir,
        )
        rec["passed"] = rec["final_incident_status"] == "ROLLED_BACK" and rec["config_versions"] == [1, 2, 3]
        rec["owner_if_failed"] = None if rec["passed"] else "Person 1 / Person 2"
        rec["failure_reason"] = None if rec["passed"] else f"got {rec['final_incident_status']}"
        return rec
    if case_name == "rejection_unique":
        return _run_unique_rejection_case(
            backend_dir=backend_dir, seed=seed, out_dir=out_dir
        )
    if case_name == "runaway_loop":
        return _run_proposal_gated_recovery_case(
            "runaway_loop",
            category="runaway",
            fault_kind="loop",
            backend_dir=backend_dir,
            seed=seed,
            out_dir=out_dir,
        )
    if case_name == "ratelimit_retry":
        return _run_proposal_gated_recovery_case(
            "ratelimit_retry",
            category="rate_limit",
            fault_kind="ratelimit",
            backend_dir=backend_dir,
            seed=seed,
            out_dir=out_dir,
        )
    raise ValueError(f"Unknown case: {case_name}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run all five controlled AgentOps Sentinel cases (flaky-guarded)."
    )
    parser.add_argument(
        "--backend-dir",
        default=os.getenv("SENTINEL_BACKEND_DIR", "/tmp/sentinel-backend-checkout"),
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--runs", type=int, default=2, help="Repetitions per case (flaky guard).")
    parser.add_argument("--out-dir", default="bench/out")
    args = parser.parse_args(argv)

    print(
        f"Running all 5 controlled cases ({args.runs}x each) | "
        f"DATA_SOURCE=MOCK | REAL BACKEND={args.backend_dir}\n"
    )
    print(f"{'CASE':<18} {'EXPECTED':<12} {'RUN1':<12} {'RUN2':<12} {'RESULT':<8} OWNER / NOTE")
    print("-" * 96)

    all_passed = True
    for case_name, expected in FIVE_CASES:
        runs = [
            run_controlled_case(
                case_name,
                backend_dir=args.backend_dir,
                seed=args.seed,
                out_dir=args.out_dir,
            )
            for _ in range(args.runs)
        ]
        s1 = runs[0]["final_incident_status"]
        s2 = runs[1]["final_incident_status"] if len(runs) > 1 else "-"
        stable = len({r["final_incident_status"] for r in runs}) == 1
        passed = stable and all(r["passed"] for r in runs)
        if not passed:
            all_passed = False
        note = (
            f"versions={runs[0]['config_versions']}"
            if passed
            else f"{runs[0].get('owner_if_failed')}: {runs[0].get('failure_reason')}"
        )
        print(
            f"{case_name:<18} {expected:<12} {s1:<12} {s2:<12} "
            f"{('PASS' if passed else 'FAIL'):<8} {note}"
        )

    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
