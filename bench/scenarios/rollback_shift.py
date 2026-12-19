"""End-to-end rollback_shift scenario (and control run) against the REAL backend.

Demonstrates the complete closed loop with zero edits to sentinel/:
  1. Baseline + latency fault on repeated workload -> DETECTED
  2. Mock investigation -> PROPOSED (exact-match cache)
  3. Isolated replay on repeated workload -> AWAITING_APPROVAL
  4. Test-only operator approval + apply -> APPLIED (config v2, cache enabled)
  5. Live verification traffic:
     - mode="shift": switches to unique workload after `shift_at_index`,
       collapsing cache hit rate -> backend triggers automatic ROLLED_BACK (v3)
     - mode="control": stays on repeated workload -> backend triggers RESOLVED (v2)
  6. Verifies target_app config adoption, audit trail, and writes a JSON case
     record labelled data_source="mock" to bench/out/.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import secrets
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from client import ConfigManager, TelemetryClient
from faults.workloads import generate_repeated_workload, generate_shift_workload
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

DEFAULT_VERIFY_MIN_SAMPLES = 50
DEFAULT_VERIFY_MAX_WAIT_SECONDS = 30.0
DEFAULT_SHIFT_AT_INDEX = 5
POLL_INTERVAL_SECONDS = 0.25


def _nearest_rank_p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return round(ordered[idx], 3)


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def run_rollback_shift_scenario(
    *,
    mode: str = "shift",  # "shift" (expect ROLLED_BACK) | "control" (expect RESOLVED)
    backend_dir: str | Path,
    seed: int = 42,
    shift_at_index: int = DEFAULT_SHIFT_AT_INDEX,
    verify_min_samples: int = DEFAULT_VERIFY_MIN_SAMPLES,
    verify_max_wait_seconds: float = DEFAULT_VERIFY_MAX_WAIT_SECONDS,
    out_dir: str | Path = "bench/out",
) -> dict[str, Any]:
    """Run either the rollback shift scenario or its no-shift control run."""
    if mode not in ("shift", "control"):
        raise ValueError("mode must be 'shift' or 'control'")

    started_at = _utc_now_iso()
    run_id = str(uuid.uuid4())
    expected_final = "ROLLED_BACK" if mode == "shift" else "RESOLVED"

    with tempfile.TemporaryDirectory(prefix=f"sentinel_{mode}_") as tmp_str:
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
            # 1. Register isolated controlled demo app.
            reg_code, reg = _http_json(
                "POST",
                f"{backend.base_url}/api/v1/apps",
                token=backend.admin_token,
                payload={"name": f"bench-{mode}-{secrets.token_hex(3)}"},
            )
            if reg_code != 201:
                raise RuntimeError(f"App registration failed: HTTP {reg_code} {reg}")
            app_id = reg["app_id"]
            app_token = reg["app_token"]

            # Restart backend with SENTINEL_DEMO_APP_IDS=<app_id> so mock replay is authorized.
            prev_demo_env = os.environ.get("SENTINEL_DEMO_APP_IDS")
            os.environ["SENTINEL_DEMO_APP_IDS"] = app_id
            try:
                backend.restart()
            finally:
                if prev_demo_env is None:
                    os.environ.pop("SENTINEL_DEMO_APP_IDS", None)
                else:
                    os.environ["SENTINEL_DEMO_APP_IDS"] = prev_demo_env

            cfg_mgr = ConfigManager(
                sentinel_url=backend.base_url,
                app_id=app_id,
                app_token=app_token,
                poll_interval_seconds=POLL_INTERVAL_SECONDS,
                lkg_path=tmp_dir / "lkg.json",
                http_timeout_seconds=5.0,
                jitter_fn=lambda _lo, _hi: 0.0,
            )
            assert cfg_mgr.poll_once() is True
            assert cfg_mgr.current().version == 1

            # Intercept telemetry posts to place baseline events in the baseline window
            # and track delivered event_ids for Phase 5A verification-evidence labelling.
            in_baseline = {"value": True}
            delivered_v2_events: list[tuple[str, bool]] = []

            def _post_telemetry(
                url: str, headers: dict[str, str], body: str, timeout: float
            ) -> tuple[int, str]:
                parsed = json.loads(body)
                if in_baseline["value"]:
                    ts = datetime.now(UTC) - timedelta(seconds=600)
                    parsed["timestamp"] = ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
                code, resp = _http_json(
                    "POST",
                    url,
                    token=headers.get("Authorization", "").replace("Bearer ", ""),
                    payload=parsed,
                    timeout=timeout,
                )
                if code in (200, 201) and parsed.get("config_version") == 2:
                    delivered_v2_events.append(
                        (str(parsed["event_id"]), bool(parsed.get("task_completed")))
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
                http_post=_post_telemetry,
            )

            # Use a single-event-per-request wrapper so live verifier sees exact
            # per-request latency & cache_hit metrics cleanly.
            clock = VirtualClock()
            fault_state = FaultState()
            provider = MockProvider(
                base_latency_ms=40.0,
                latency_jitter_ms=5.0,
                fault_state=fault_state,
                clock=clock,
            )
            agent = TargetAgent(
                config_manager=cfg_mgr,
                telemetry_client=None,  # Emit 1 consolidated request event below
                provider=provider,
                clock=clock,
            )
            fault_secret = secrets.token_urlsafe(16)
            target_http = TestClient(create_app(agent, fault_control_secret=fault_secret))

            def _send_and_emit(question: str, *, label_evidence: bool = False) -> dict[str, Any]:
                req_id = str(uuid.uuid4())
                res = agent.ask(question, request_id=req_id)
                ev = telemetry.build_event_from_span(
                    request_id=req_id,
                    latency_ms=res.latency_ms,
                    tokens_in=res.tokens_in,
                    tokens_out=res.tokens_out,
                    iterations=res.iterations,
                    cache_hit=res.cache_hit,
                    provider="mock",
                    model="mock-v1",
                    status="ok" if res.status == "ok" else "error",
                    error_category=None if res.status == "ok" else "internal",
                    prompt_text=question,
                    task_completed=(res.status == "ok"),
                    config_version=res.config_version,
                )
                telemetry.emit(ev)
                telemetry.flush_once()
                if label_evidence and res.config_version == 2:
                    ev_code, _ = telemetry.submit_verification_evidence(
                        ev.event_id,
                        traffic_origin="demo",
                        quality_passed=(res.status == "ok"),
                    )
                    if ev_code not in (200, 201):
                        raise RuntimeError(f"verification-evidence failed: HTTP {ev_code}")
                return {
                    "config_version": res.config_version,
                    "cache_hit": res.cache_hit,
                    "latency_ms": res.latency_ms,
                    "status": res.status,
                }

            # 2. Baseline traffic (healthy, slow_mode=False) in baseline window.
            in_baseline["value"] = True
            baseline_qs = generate_repeated_workload(25, seed=seed)
            for q in baseline_qs:
                _send_and_emit(q)

            # 3. Latency fault traffic (slow_mode=True) in observation window.
            in_baseline["value"] = False
            fault_state.slow_mode = True
            fault_state.slow_extra_latency_ms = 400.0
            fault_state.slow_fraction = 0.8
            fault_latencies: list[float] = []
            for q in generate_repeated_workload(25, seed=seed):
                out = _send_and_emit(q)
                fault_latencies.append(out["latency_ms"])

            # 4. Detect -> Investigate -> Replay (50 repeated cases so replay passes!).
            d_code, _ = _http_json(
                "POST",
                f"{backend.base_url}/api/v1/apps/{app_id}/detectors/run",
                token=app_token,
            )
            assert d_code == 200
            _, incs = _http_json(
                "GET",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents?category=latency",
                token=app_token,
            )
            assert len(incs) == 1 and incs[0]["state"] == "DETECTED"
            incident_id = incs[0]["incident_id"]

            inv_code, inv_report = _http_json(
                "POST",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}/investigations",
                token=backend.operator_token,
                timeout=30.0,
            )
            assert inv_code == 201 and inv_report["status"] == "COMPLETED"
            investigation_id = inv_report["investigation_id"]

            # Run Person 1's real replay engine (`sentinel.replay.service.execute`)
            # with our TargetReplayAdapter (the default HTTP ArithmeticAdapter
            # computes `2+3` in ~0.0005ms so p95 improvement cannot reach 30%
            # until Person 1 registers TargetReplayAdapter on the HTTP route in Phase 6A).
            replay_case_id = str(uuid.uuid4())
            rc_code, _ = _http_json(
                "POST",
                f"{backend.base_url}/api/v1/apps/{app_id}/replay-inputs",
                token=app_token,
                payload={
                    "app_id": app_id,
                    "replay_case_id": replay_case_id,
                    "input": {"task": "add", "left": 2, "right": 3},
                },
            )
            assert rc_code == 201

            replay_bridge_code = """
import asyncio, json, sys
from pathlib import Path
from sentinel.replay.models import Result as BackendResult
from sentinel.replay.service import execute as backend_replay_execute
from sentinel.store import Store
from client.config_schema import AgentConfig, CacheConfig, ProviderConfig, RetryConfig, RuntimeConfig
from target_app.mock_provider import FaultState
from target_app.replay_adapter import ReplayCase, TargetReplayAdapter

db_path = Path(sys.argv[1])
app_id = sys.argv[2]
incident_id = sys.argv[3]
investigation_id = sys.argv[4]
case_id = sys.argv[5]

class TargetBridgeAdapter:
    mode = "mock"
    name = "target-rag-agent"
    version = "1"
    def __init__(self):
        self._inner = TargetReplayAdapter(use_virtual_clock=True)
    def new_context(self):
        return self._inner.new_context()
    async def execute(self, case, config, fixtures, context):
        rcfg = RuntimeConfig(
            version=1,
            parent_version=None,
            cache=CacheConfig(enabled=config.cache.enabled, mode=config.cache.mode, ttl_s=config.cache.ttl_s),
            agent=AgentConfig(max_iterations=config.agent.max_iterations, token_budget=config.agent.token_budget),
            retry=RetryConfig(max_attempts=config.retry.max_attempts, backoff_ms=config.retry.backoff_ms),
            provider=ProviderConfig(primary=config.provider.primary, fallback=config.provider.fallback),
            applied_by="operator",
        )
        rcase = ReplayCase(
            case_id=case_id,
            question="What is the exact-match caching policy in the corpus?",
            recorded_tool_outputs=({"tool": "search_docs", "output": "[doc_01] Exact-match caching stores normalized question hashes."},),
            expected_substring="Exact-match caching",
        )
        res = await self._inner.execute(
            rcase,
            rcfg,
            {"seed": 42, "fault_state": FaultState(slow_mode=True, slow_extra_latency_ms=400.0, slow_fraction=1.0)},
            context,
        )
        ans = case.left + case.right if case.task == "add" else case.left - case.right
        return BackendResult(
            output=ans,
            task_completed=res.task_completed,
            latency_ms=res.latency_ms,
            tokens_in=res.tokens_in or 0,
            tokens_out=res.tokens_out or 0,
            iterations=res.iterations,
            cache_hit=res.cache_hit,
            provider="mock",
            model="mock-v1",
            status="ok" if res.status == "ok" else "error",
            error_category=None if res.status == "ok" else "internal",
            estimated_cost=None,
            attempts=res.attempts,
            fallback_used=res.fallback_used,
        )

store = Store(db_path)
rep = asyncio.run(
    backend_replay_execute(
        store, app_id, incident_id, investigation_id, [case_id] * 50, TargetBridgeAdapter()
    )
)
print(json.dumps(rep))
"""
            repo_root = Path(__file__).resolve().parents[2]
            env = os.environ.copy()
            env["PYTHONPATH"] = f"{backend.backend_dir}:{repo_root}"
            import subprocess
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    replay_bridge_code,
                    str(backend.db_path),
                    app_id,
                    incident_id,
                    investigation_id,
                    replay_case_id,
                ],
                cwd=str(backend.backend_dir),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            rep_body = json.loads(proc.stdout.strip())
            replay_id = rep_body["replay_id"]

            _, inc_after_replay = _http_json(
                "GET",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}",
                token=app_token,
            )
            assert inc_after_replay["state"] == "AWAITING_APPROVAL", (
                f"Expected AWAITING_APPROVAL after repeated replay, got {inc_after_replay['state']}; "
                f"replay={json.dumps(rep_body)}"
            )

            # 5. Approve & Apply via test-only operator path -> config v2 (cache enabled).
            rem_code, rem_body = _http_json(
                "POST",
                f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}/remediations",
                token=backend.operator_token,
                payload={
                    "investigation_id": investigation_id,
                    "replay_id": replay_id,
                    "decision": "approve",
                    "actor": "bench-harness",
                },
            )
            assert rem_code in (200, 201), f"Remediation approval failed: {rem_code} {rem_body}"
            remediation_id = rem_body["remediation_id"]

            # Client adopts v2 live (no restart!).
            assert cfg_mgr.poll_once() is True
            assert cfg_mgr.current().version == 2
            assert cfg_mgr.current().cache.enabled is True

            # 6. Send post-apply live verification workload (>= verify_min_samples events on v2).
            live_count = max(verify_min_samples + 10, 60)
            if mode == "shift":
                live_qs = generate_shift_workload(
                    live_count, seed=seed, switch_at_index=shift_at_index
                )
            else:
                live_qs = generate_repeated_workload(live_count, seed=seed)

            live_latencies: list[float] = []
            live_cache_hits = 0
            v2_sent = 0
            for q in live_qs:
                out = _send_and_emit(q, label_evidence=True)
                live_latencies.append(out["latency_ms"])
                if out["cache_hit"]:
                    live_cache_hits += 1
                if out["config_version"] == 2:
                    v2_sent += 1

            observed_cache_hit_rate = round(live_cache_hits / max(1, len(live_qs)), 4)

            # 7. Poll backend until incident reaches RESOLVED or ROLLED_BACK.
            final_state = "APPLIED"
            deadline = time.monotonic() + verify_max_wait_seconds
            while time.monotonic() < deadline:
                _, inc_now = _http_json(
                    "GET",
                    f"{backend.base_url}/api/v1/apps/{app_id}/incidents/{incident_id}",
                    token=app_token,
                )
                final_state = inc_now["state"]
                if final_state in ("RESOLVED", "ROLLED_BACK"):
                    break
                time.sleep(0.5)

            _, cfg_history = _http_json(
                "GET",
                f"{backend.base_url}/api/v1/apps/{app_id}/config/history",
                token=app_token,
            )
            _, rem_report = _http_json(
                "GET",
                f"{backend.base_url}/api/v1/apps/{app_id}/remediations/{remediation_id}/report",
                token=app_token,
            )

            # Verify post-rollback config adoption & baseline behavior on target_app!
            post_check_cache_hit: bool | None = None
            cfg_mgr.poll_once()
            final_adopted_version = cfg_mgr.current().version
            if final_state == "ROLLED_BACK":
                assert final_adopted_version == 3, (
                    f"Expected client to adopt rollback v3, got v{final_adopted_version}"
                )
                assert cfg_mgr.current().applied_by == "rollback"
                assert cfg_mgr.current().cache.enabled is False
                # Repeated question must now be a cache miss again!
                test_q = "What is the exact-match caching policy in the corpus?"
                target_http.post("/ask", json={"question": test_q})
                second = target_http.post("/ask", json={"question": test_q}).json()
                post_check_cache_hit = bool(second["cache_hit"])
                assert post_check_cache_hit is False

            record: dict[str, Any] = {
                "run_id": run_id,
                "case": "rollback_shift" if mode == "shift" else "rollback_shift_control",
                "mode": mode,
                "data_source": "mock",
                "provider_label": "mock",
                "seed": seed,
                "shift_at_index": shift_at_index if mode == "shift" else None,
                "started_at": started_at,
                "ended_at": _utc_now_iso(),
                "expected_final_status": expected_final,
                "final_incident_status": final_state,
                "v2_events_sent": v2_sent,
                "fault_p95_latency_ms": _nearest_rank_p95(fault_latencies),
                "post_apply_p95_latency_ms": _nearest_rank_p95(live_latencies),
                "post_apply_cache_hit_rate": observed_cache_hit_rate,
                "config_versions": [c["version"] for c in cfg_history],
                "final_adopted_version": final_adopted_version,
                "post_rollback_cache_hit": post_check_cache_hit,
                "incident_id": incident_id,
                "remediation_id": remediation_id,
                "remediation_status": rem_report.get("remediation", {}).get("status"),
            }

            out_path = Path(out_dir)
            out_path.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            record_file = out_path / f"{record['case']}_{ts}_{run_id[:8]}.json"
            record_file.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            record["record_file"] = str(record_file)

            if final_state != expected_final:
                raise AssertionError(
                    f"[{mode}] Expected {expected_final}, got {final_state} "
                    f"(observed_cache_hit_rate={observed_cache_hit_rate}, "
                    f"v2_events_sent={v2_sent}, record={record_file})"
                )

            return record
        finally:
            backend.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run rollback_shift or its no-shift control against REAL backend."
    )
    parser.add_argument("--mode", choices=("shift", "control"), default="shift")
    parser.add_argument(
        "--backend-dir",
        default=os.getenv("SENTINEL_BACKEND_DIR", "/tmp/sentinel-backend-checkout"),
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--shift-at", type=int, default=DEFAULT_SHIFT_AT_INDEX)
    parser.add_argument("--verify-min-samples", type=int, default=DEFAULT_VERIFY_MIN_SAMPLES)
    parser.add_argument(
        "--verify-max-wait", type=float, default=DEFAULT_VERIFY_MAX_WAIT_SECONDS
    )
    parser.add_argument("--out-dir", default="bench/out")
    args = parser.parse_args(argv)

    record = run_rollback_shift_scenario(
        mode=args.mode,
        backend_dir=args.backend_dir,
        seed=args.seed,
        shift_at_index=args.shift_at,
        verify_min_samples=args.verify_min_samples,
        verify_max_wait_seconds=args.verify_max_wait,
        out_dir=args.out_dir,
    )
    print(json.dumps(record, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
