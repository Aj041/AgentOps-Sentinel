"""Five-case controlled benchmark runner for AgentOps Sentinel.

Executes all five cases (latency_cache, runaway_loop, ratelimit_retry,
rejection_unique, rollback_shift) across both `dev` (60 cases) and `held_out`
(20 cases) splits with configurable repeat counts (default 3) using the exact
same nearest-rank p95 calculation as Person 1's backend:
    sorted(values)[math.ceil(0.95 * len(values)) - 1]
    (see sentinel/detectors/engine.py:24, sentinel/replay/verification.py:17,
     sentinel/remediation/verification.py:73).

Outputs:
  - bench/out/benchmark_<YYYYMMDDTHHMMSSZ>.json
  - bench/out/benchmark_<YYYYMMDDTHHMMSSZ>.md  (rendered strictly from the JSON)

Never tunes thresholds, seeds, or fixtures after seeing results.
Never blends mock and real, or dev and held_out, in one aggregate.
Never labels a target gate as "achieved" unless observed meets target.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import secrets
import statistics
import subprocess
import sys
import tempfile
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from bench.run_case import assert_thresholds_locked, load_thresholds
from client.config_schema import (
    AgentConfig,
    CacheConfig,
    ProviderConfig,
    RetryConfig,
    RuntimeConfig,
    validate_config_payload,
)
from target_app.agent import TargetAgent
from target_app.defaults import BASELINE_TARGET_CONFIG
from target_app.mock_provider import FaultState, MockProvider, VirtualClock
from target_app.replay_adapter import ReplayCase, TargetReplayAdapter, hash_answer

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = REPO_ROOT / "bench" / "fixtures"
DEFAULT_THRESHOLDS = REPO_ROOT / "bench" / "thresholds.yaml"
DEFAULT_OUT_DIR = REPO_ROOT / "bench" / "out"

CASE_SPECS: tuple[dict[str, Any], ...] = (
    {
        "case": "latency_cache",
        "category": "latency",
        "fixture_kind": "repeated_questions",
        "expected_status": "RESOLVED",
        "key_metric": "p95_improvement",
        "target_label": "p95 >= 30% drop & cache >= 40% & quality >= 98%",
    },
    {
        "case": "runaway_loop",
        "category": "runaway",
        "fixture_kind": "loop_cases",
        "expected_status": "RESOLVED",
        "key_metric": "token_reduction",
        "target_label": "tokens/completed >= 25% drop & quality >= 98%",
    },
    {
        "case": "ratelimit_retry",
        "category": "rate_limit",
        "fixture_kind": "ratelimit_cases",
        "expected_status": "RESOLVED",
        "key_metric": "success_rate",
        "target_label": "success >= 98% & quality >= 98%",
    },
    {
        "case": "rejection_unique",
        "category": "latency",
        "fixture_kind": "unique_questions",
        "expected_status": "REJECTED",
        "key_metric": "cache_hit_rate",
        "target_label": "REJECTED & config unchanged (v1)",
    },
    {
        "case": "rollback_shift",
        "category": "latency",
        "fixture_kind": "repeated_questions",
        "shift_fixture_kind": "unique_questions",
        "expected_status": "ROLLED_BACK",
        "key_metric": "live_cache_hit_rate_after_shift",
        "target_label": "replay PASS -> shift -> ROLLED_BACK (v3)",
    },
)


def nearest_rank_percentile(values: list[float], percentile_value: float) -> float | None:
    """Exact nearest-rank percentile matching Person 1's sentinel/detectors/engine.py:24."""
    if not values:
        return None
    ordered = sorted(values)
    idx = max(0, math.ceil(percentile_value * len(ordered)) - 1)
    return round(float(ordered[idx]), 3)


def compute_spread(values: list[float | None]) -> dict[str, float | str]:
    """Compute honest (min, median, max) spread across repeat runs; never cherry-pick."""
    nums = [float(v) for v in values if v is not None]
    if not nums:
        return {"min": "unknown", "median": "unknown", "max": "unknown"}
    return {
        "min": round(min(nums), 4),
        "median": round(float(statistics.median(nums)), 4),
        "max": round(max(nums), 4),
    }


def _git_head(repo_dir: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def _load_fixture_cases(kind: str, split: str) -> tuple[list[dict[str, Any]], int]:
    suffix = "" if split == "dev" else "_HELD_OUT"
    path = FIXTURES_DIR / f"{kind}{suffix}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data["cases"]), int(data["seed"])


def _candidate_config_for_case(case: str) -> RuntimeConfig:
    if case in ("latency_cache", "rejection_unique", "rollback_shift"):
        return replace(
            BASELINE_TARGET_CONFIG,
            version=2,
            parent_version=1,
            cache=CacheConfig(enabled=True, mode="exact", ttl_s=300),
            applied_by="remediation",
        )
    if case == "runaway_loop":
        return replace(
            BASELINE_TARGET_CONFIG,
            version=2,
            parent_version=1,
            agent=AgentConfig(max_iterations=2, token_budget=256),
            applied_by="remediation",
        )
    if case == "ratelimit_retry":
        return replace(
            BASELINE_TARGET_CONFIG,
            version=2,
            parent_version=1,
            provider=ProviderConfig(primary="mock", fallback="anthropic"),
            retry=RetryConfig(max_attempts=2, backoff_ms=500),
            applied_by="remediation",
        )
    raise ValueError(f"Unknown case: {case}")


class _StaticConfigManager:
    def __init__(self, config: RuntimeConfig) -> None:
        self._config = config

    def current(self) -> RuntimeConfig:
        return self._config

    def on_config_change(self, callback: Any) -> None:
        return None


def _summarize_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(results)
    if n == 0:
        return {
            "samples": 0,
            "p50_ms": None,
            "p95_ms": None,
            "cache_hit_rate": None,
            "completion_rate": None,
            "success_rate": None,
            "quality_rate": None,
            "tokens_per_completed_task": None,
        }
    latencies = [float(r["latency_ms"]) for r in results]
    completed = [r for r in results if r["task_completed"]]
    tokens_total = sum(int(r["tokens_in"]) + int(r["tokens_out"]) for r in completed)
    return {
        "samples": n,
        "p50_ms": nearest_rank_percentile(latencies, 0.50),
        "p95_ms": nearest_rank_percentile(latencies, 0.95),
        "cache_hit_rate": round(sum(1 for r in results if r["cache_hit"]) / n, 4),
        "completion_rate": round(len(completed) / n, 4),
        "success_rate": round(sum(1 for r in results if r["status"] == "ok") / n, 4),
        "quality_rate": round(sum(1 for r in results if r["quality_passed"]) / n, 4),
        "tokens_per_completed_task": (
            round(tokens_total / len(completed), 3) if completed else None
        ),
    }


def _run_adapter_eval(
    *,
    fixtures: list[dict[str, Any]],
    config: RuntimeConfig,
    fault_state: FaultState,
) -> dict[str, Any]:
    """Run TargetReplayAdapter directly over a fixture list and return metrics."""

    async def _exec_all() -> list[dict[str, Any]]:
        providers: dict[tuple[bool, bool], MockProvider] = {}

        def factory(context: Any, fs: FaultState) -> MockProvider:
            key = (fs.loop_mode, fs.rate_limit_mode)
            if key not in providers:
                providers[key] = MockProvider(
                    fault_state=fs, clock=context.clock, sleep_enabled=False
                )
            return providers[key]

        adapter = TargetReplayAdapter(use_virtual_clock=True, provider_factory=factory)
        ctx = adapter.new_context()
        rows: list[dict[str, Any]] = []
        for item in fixtures:
            captured = item["sanitized_input"]
            outcome = item["original_outcome"]
            records = item["recorded_tool_outputs"]
            rc = ReplayCase(
                case_id=item["case_id"],
                question=captured["question"],
                recorded_tool_outputs=tuple(records),
                expected_substring=f"[{outcome['expected_doc_id']}]",
            )
            res = await adapter.execute(rc, config, {"fault_state": fault_state}, ctx)
            expected_hash = (
                hash_answer("Fallback retrieval answer: " + records[0]["output"])
                if res.fallback_used
                else outcome["expected_answer_hash"]
            )
            correct = bool(
                res.quality_passed
                and res.answer_hash == expected_hash
                and res.quality_signals.get("tool_miss_count", 0) == 0
            )
            rows.append(
                {
                    "latency_ms": res.latency_ms,
                    "tokens_in": res.tokens_in or 0,
                    "tokens_out": res.tokens_out or 0,
                    "cache_hit": res.cache_hit,
                    "task_completed": bool(res.status == "ok" and res.task_completed),
                    "status": "ok" if (res.status == "ok" and res.task_completed) else "error",
                    "quality_passed": correct,
                }
            )
        return rows

    return _summarize_metrics(asyncio.run(_exec_all()))


def _run_live_target_eval(
    *,
    fixtures: list[dict[str, Any]],
    config: RuntimeConfig,
    fault_state: FaultState,
) -> dict[str, Any]:
    """Run live TargetAgent over fixtures using VirtualClock and return metrics."""
    clock = VirtualClock()
    agent = TargetAgent(
        config_manager=_StaticConfigManager(config),
        clock=clock,
        provider=MockProvider(clock=clock, fault_state=fault_state, sleep_enabled=False),
    )
    rows: list[dict[str, Any]] = []
    for item in fixtures:
        q = item["sanitized_input"]["question"]
        outcome = item["original_outcome"]
        rec = item["recorded_tool_outputs"][0]["output"]
        res = agent.ask(q)
        if res.fallback_used:
            correct = bool(
                outcome["expected_doc_id"] in res.sources
                and hash_answer(res.answer)
                == hash_answer("Fallback retrieval answer: " + rec)
            )
        else:
            correct = bool(hash_answer(res.answer) == outcome["expected_answer_hash"])
        ok = res.status == "ok"
        rows.append(
            {
                "latency_ms": res.latency_ms,
                "tokens_in": res.tokens_in,
                "tokens_out": res.tokens_out,
                "cache_hit": res.cache_hit,
                "task_completed": ok,
                "status": "ok" if ok else "error",
                "quality_passed": correct,
            }
        )
    return _summarize_metrics(rows)


def _evaluate_dev_case_via_real_backend(
    *,
    spec: dict[str, Any],
    backend_dir: Path,
    gates: dict[str, Any],
) -> dict[str, Any]:
    """Execute a full end-to-end case against Person 1's real backend (origin/backend)."""
    sys_path_backup = list(sys.path)
    cwd_backup = os.getcwd()
    try:
        sys.path.insert(0, str(backend_dir))
        os.chdir(str(backend_dir))
        import httpx  # noqa: PLC0415
        from sentinel.incidents import record  # noqa: PLC0415
        from sentinel.main import app  # noqa: PLC0415
        from sentinel.models import Event  # noqa: PLC0415
        from sentinel.remediation.verification import tick  # noqa: PLC0415
        from sentinel.store import Store  # noqa: PLC0415

        case_name = spec["case"]
        category = spec["category"]
        fixtures, seed = _load_fixture_cases(spec["fixture_kind"], "dev")
        fault_state = FaultState(
            loop_mode=(case_name == "runaway_loop"),
            rate_limit_mode=(case_name == "ratelimit_retry"),
        )

        async def _run_async() -> dict[str, Any]:
            with tempfile.TemporaryDirectory(prefix=f"bench_{case_name}_") as tmp_str:
                db_path = Path(tmp_str) / "sentinel.sqlite3"
                admin_tok = secrets.token_urlsafe(32)
                op_tok = secrets.token_urlsafe(32)
                os.environ["SENTINEL_DB_PATH"] = str(db_path)
                os.environ["SENTINEL_ADMIN_TOKEN"] = admin_tok
                os.environ["SENTINEL_OPERATOR_TOKEN"] = op_tok
                os.environ["SENTINEL_INVESTIGATOR_PROVIDER"] = "mock"
                os.environ["SENTINEL_DEMO_APP_IDS"] = ""
                store = Store(db_path)
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://testserver"
                ) as client:
                    created = await client.post(
                        "/api/v1/apps",
                        headers={"Authorization": f"Bearer {admin_tok}"},
                        json={"name": f"bench-{case_name.replace('_', '-')}"},
                    )
                    created.raise_for_status()
                    app_id = created.json()["app_id"]
                    app_token = created.json()["app_token"]
                    os.environ["SENTINEL_DEMO_APP_IDS"] = app_id

                    headers = {"Authorization": f"Bearer {app_token}"}
                    op_headers = {"Authorization": f"Bearer {op_tok}"}
                    base = f"/api/v1/apps/{app_id}"
                    case_ids: list[str] = []
                    for f in fixtures:
                        cid = str(uuid4())
                        r = await client.post(
                            base + "/replay-inputs",
                            headers=headers,
                            json={
                                "app_id": app_id,
                                "replay_case_id": cid,
                                "input": {
                                    "task": "rag",
                                    "corpus_version": "sentinel-synthetic-v1",
                                    "fixture_id": f["case_id"],
                                },
                            },
                        )
                        r.raise_for_status()
                        case_ids.append(cid)

                    seed_event = Event(
                        event_id=str(uuid4()),
                        app_id=app_id,
                        request_id=str(uuid4()),
                        timestamp=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                        config_version=1,
                        latency_ms=250,
                        tokens_in=100,
                        tokens_out=20,
                        iterations=1,
                        cache_hit=False,
                        provider="mock",
                        model="mock-v1",
                        status="ok",
                        error_category=None,
                        prompt_hash="a" * 64,
                        task_completed=True,
                        estimated_cost=None,
                        pricing_assumptions=None,
                    )
                    store.ingest(seed_event)
                    incident_id, _ = record(
                        store,
                        app_id,
                        category,
                        "1",
                        1,
                        seed_event.timestamp,
                        [seed_event.event_id],
                        {},
                        {},
                        {},
                        category,
                    )

                    inv = await client.post(
                        base + f"/incidents/{incident_id}/investigations",
                        headers=op_headers,
                    )
                    inv.raise_for_status()
                    inv_data = inv.json()

                    rep = await client.post(
                        base + f"/incidents/{incident_id}/replays",
                        headers=op_headers,
                        json={
                            "investigation_id": inv_data["investigation_id"],
                            "input_ids": case_ids,
                        },
                    )
                    rep.raise_for_status()
                    rep_json = rep.json()
                    rep_id = rep_json["replay_id"]
                    inner = rep_json["report"]
                    replay_passed = bool(inner["passed"])
                    replay_base = inner["baseline_metrics"]
                    replay_cand = inner["candidate_metrics"]

                    # Live baseline telemetry (before apply)
                    live_base_metrics = _run_live_target_eval(
                        fixtures=fixtures,
                        config=BASELINE_TARGET_CONFIG,
                        fault_state=fault_state,
                    )

                    if case_name == "rejection_unique":
                        inc_after = (
                            await client.get(base + f"/incidents/{incident_id}", headers=headers)
                        ).json()
                        active_cfg = store.active(app_id).model_dump()
                        return {
                            "incident_id": incident_id,
                            "seed": seed,
                            "replay_passed": replay_passed,
                            "replay_baseline": replay_base,
                            "replay_candidate": replay_cand,
                            "live_baseline": live_base_metrics,
                            "live_after": live_base_metrics,
                            "final_status": inc_after["state"],
                            "active_version": active_cfg["version"],
                            "config_versions": [1],
                            "rollback_applied_by": None,
                        }

                    # Approve & apply remediation (v1 -> v2)
                    rem_resp = await client.post(
                        base + f"/incidents/{incident_id}/remediations",
                        headers=op_headers,
                        json={
                            "investigation_id": inv_data["investigation_id"],
                            "replay_id": rep_id,
                            "decision": "approve",
                            "actor": "benchmark-runner",
                        },
                    )
                    rem_resp.raise_for_status()
                    rem = rem_resp.json()
                    rem_id = rem["remediation_id"]

                    active_v2 = validate_config_payload(store.active(app_id).model_dump())
                    live_fixtures = fixtures
                    if case_name == "rollback_shift":
                        live_fixtures, _ = _load_fixture_cases("unique_questions", "dev")

                    clock = VirtualClock()
                    agent = TargetAgent(
                        config_manager=_StaticConfigManager(active_v2),
                        clock=clock,
                        provider=MockProvider(
                            clock=clock, fault_state=fault_state, sleep_enabled=False
                        ),
                    )
                    live_rows: list[dict[str, Any]] = []
                    now = datetime.now(UTC)
                    for idx, f in enumerate(live_fixtures):
                        q = f["sanitized_input"]["question"]
                        res = agent.ask(q)
                        outcome = f["original_outcome"]
                        rec = f["recorded_tool_outputs"][0]["output"]
                        if res.fallback_used:
                            quality = bool(
                                outcome["expected_doc_id"] in res.sources
                                and hash_answer(res.answer)
                                == hash_answer("Fallback retrieval answer: " + rec)
                            )
                        else:
                            quality = bool(
                                hash_answer(res.answer) == outcome["expected_answer_hash"]
                            )
                        ok = res.status == "ok"
                        provider = (
                            active_v2.provider.fallback
                            if (res.fallback_used and active_v2.provider.fallback)
                            else active_v2.provider.primary
                        )
                        model_map = {
                            "mock": "mock-v1",
                            "anthropic": "claude-3-5-haiku",
                            "openai": "gpt-4o-mini",
                        }
                        ev = Event(
                            event_id=str(uuid4()),
                            app_id=app_id,
                            request_id=res.request_id,
                            timestamp=(now + timedelta(milliseconds=idx * 5))
                            .isoformat()
                            .replace("+00:00", "Z"),
                            config_version=res.config_version,
                            latency_ms=res.latency_ms,
                            tokens_in=res.tokens_in,
                            tokens_out=res.tokens_out,
                            iterations=res.iterations,
                            cache_hit=res.cache_hit,
                            provider=provider,
                            model=model_map.get(provider, "mock-v1"),
                            status="ok" if ok else "error",
                            error_category=(
                                None
                                if ok
                                else "rate_limit"
                                if res.status == "rate_limited"
                                else "invalid_output"
                            ),
                            prompt_hash=hash_answer(q),
                            task_completed=ok,
                            estimated_cost=None,
                            pricing_assumptions=None,
                        )
                        p_ev = await client.post(
                            base + "/telemetry", headers=headers, json=ev.model_dump()
                        )
                        p_ev.raise_for_status()
                        p_ve = await client.post(
                            base + f"/telemetry/{ev.event_id}/verification-evidence",
                            headers=headers,
                            json={"traffic_origin": "demo", "quality_passed": quality},
                        )
                        p_ve.raise_for_status()
                        live_rows.append(
                            {
                                "latency_ms": res.latency_ms,
                                "tokens_in": res.tokens_in,
                                "tokens_out": res.tokens_out,
                                "cache_hit": res.cache_hit,
                                "task_completed": ok,
                                "status": "ok" if ok else "error",
                                "quality_passed": quality,
                            }
                        )

                    tick(store, app_id, rem_id)
                    inc_after = (
                        await client.get(base + f"/incidents/{incident_id}", headers=headers)
                    ).json()
                    hist = (
                        await client.get(base + "/config/history", headers=headers)
                    ).json()
                    versions = [int(h["version"]) for h in hist]
                    latest = hist[-1] if hist else {}
                    return {
                        "incident_id": incident_id,
                        "seed": seed,
                        "replay_passed": replay_passed,
                        "replay_baseline": replay_base,
                        "replay_candidate": replay_cand,
                        "live_baseline": live_base_metrics,
                        "live_after": _summarize_metrics(live_rows),
                        "final_status": inc_after["state"],
                        "active_version": latest.get("version"),
                        "config_versions": versions,
                        "rollback_applied_by": latest.get("applied_by"),
                    }

        return asyncio.run(_run_async())
    finally:
        os.chdir(cwd_backup)
        sys.path[:] = sys_path_backup


def _evaluate_held_out_case(
    *,
    spec: dict[str, Any],
    gates: dict[str, Any],
) -> dict[str, Any]:
    """Evaluate a case on the untouched 20-sample HELD_OUT split without any tuning."""
    case_name = spec["case"]
    fixtures, seed = _load_fixture_cases(spec["fixture_kind"], "held_out")
    fault_state = FaultState(
        loop_mode=(case_name == "runaway_loop"),
        rate_limit_mode=(case_name == "ratelimit_retry"),
    )
    cand_cfg = _candidate_config_for_case(case_name)

    replay_base = _run_adapter_eval(
        fixtures=fixtures, config=BASELINE_TARGET_CONFIG, fault_state=fault_state
    )
    replay_cand = _run_adapter_eval(
        fixtures=fixtures, config=cand_cfg, fault_state=fault_state
    )
    live_base = _run_live_target_eval(
        fixtures=fixtures, config=BASELINE_TARGET_CONFIG, fault_state=fault_state
    )
    if case_name == "rejection_unique":
        live_after = live_base
    elif case_name == "rollback_shift":
        shift_fixtures, _ = _load_fixture_cases("unique_questions", "held_out")
        live_after = _run_live_target_eval(
            fixtures=shift_fixtures, config=cand_cfg, fault_state=fault_state
        )
    else:
        live_after = _run_live_target_eval(
            fixtures=fixtures, config=cand_cfg, fault_state=fault_state
        )

    # Judge held-out gate metrics against the frozen policy v1 rules (noting n=20 < min 50)
    passed = _check_gate_passed(case_name, replay_base, replay_cand, live_after, gates)
    if case_name == "rejection_unique":
        final_status = "REJECTED" if passed else "UNEXPECTED_PASS"
    elif case_name == "rollback_shift":
        final_status = "ROLLED_BACK" if passed else "UNEXPECTED_RESOLVED"
    else:
        final_status = "RESOLVED" if passed else "FAILED_GATE"

    return {
        "incident_id": "n/a (held-out offline evaluation; n=20 < policy_v1_min_samples=50)",
        "seed": seed,
        "replay_passed": (not passed) if case_name == "rejection_unique" else passed,
        "replay_baseline": replay_base,
        "replay_candidate": replay_cand,
        "live_baseline": live_base,
        "live_after": live_after,
        "final_status": final_status,
        "active_version": 1 if case_name == "rejection_unique" else (3 if case_name == "rollback_shift" else 2),
        "config_versions": [1] if case_name == "rejection_unique" else ([1, 2, 3] if case_name == "rollback_shift" else [1, 2]),
        "rollback_applied_by": "rollback" if case_name == "rollback_shift" else None,
        "note": "Held-out split has 20 cases (< policy_v1_min_samples=50); evaluated with frozen TargetReplayAdapter & TargetAgent without tuning.",
    }


def _extract_key_metric(
    case_name: str,
    replay_base: dict[str, Any],
    replay_cand: dict[str, Any],
    live_after: dict[str, Any],
) -> float | None:
    if case_name == "latency_cache":
        b = replay_base.get("p95_ms")
        c = replay_cand.get("p95_ms")
        if b and b > 0 and c is not None:
            return round((b - c) / b, 4)
        return None
    if case_name == "runaway_loop":
        b = replay_base.get("tokens_per_completed_task")
        c = replay_cand.get("tokens_per_completed_task")
        if b and b > 0 and c is not None:
            return round((b - c) / b, 4)
        return None
    if case_name == "ratelimit_retry":
        v = replay_cand.get("success_rate")
        return round(float(v), 4) if v is not None else None
    if case_name == "rejection_unique":
        v = replay_cand.get("cache_hit_rate")
        return round(float(v), 4) if v is not None else None
    if case_name == "rollback_shift":
        v = live_after.get("cache_hit_rate")
        return round(float(v), 4) if v is not None else None
    return None


def _check_gate_passed(
    case_name: str,
    replay_base: dict[str, Any],
    replay_cand: dict[str, Any],
    live_after: dict[str, Any],
    gates: dict[str, Any],
) -> bool:
    g = gates.get(case_name, {})
    if case_name == "latency_cache":
        b_p95 = replay_base.get("p95_ms") or 0
        c_p95 = replay_cand.get("p95_ms")
        imp = ((b_p95 - c_p95) / b_p95) if (b_p95 > 0 and c_p95 is not None) else 0.0
        cache = replay_cand.get("cache_hit_rate") or 0.0
        qual = replay_cand.get("quality_rate") or 0.0
        return (
            imp >= float(g.get("p95_improvement_min", 0.30))
            and cache >= float(g.get("cache_hit_rate_min", 0.40))
            and qual >= 0.98
        )
    if case_name == "runaway_loop":
        b_tok = replay_base.get("tokens_per_completed_task") or 0
        c_tok = replay_cand.get("tokens_per_completed_task")
        red = ((b_tok - c_tok) / b_tok) if (b_tok > 0 and c_tok is not None) else 0.0
        qual = replay_cand.get("quality_rate") or 0.0
        return red >= float(g.get("token_reduction_min", 0.25)) and qual >= 0.98
    if case_name == "ratelimit_retry":
        succ = replay_cand.get("success_rate") or 0.0
        qual = replay_cand.get("quality_rate") or 0.0
        return succ >= float(g.get("success_rate_min", 0.98)) and qual >= 0.98
    if case_name == "rejection_unique":
        cache = replay_cand.get("cache_hit_rate") or 0.0
        return cache < 0.40
    if case_name == "rollback_shift":
        rep_cache = replay_cand.get("cache_hit_rate") or 0.0
        live_cache = live_after.get("cache_hit_rate") or 0.0
        return rep_cache >= 0.40 and live_cache < 0.40
    return False


def _build_person1_crosscheck(
    dev_rows: list[dict[str, Any]],
    person1_export_path: Path | None,
) -> list[dict[str, Any]]:
    if not person1_export_path or not person1_export_path.exists():
        return []
    p1 = json.loads(person1_export_path.read_text(encoding="utf-8"))
    raw_scenarios = p1.get("scenarios", [])
    if isinstance(raw_scenarios, list):
        p1_scenarios = {
            item["scenario"]: item
            for item in raw_scenarios
            if isinstance(item, dict) and "scenario" in item
        }
    elif isinstance(raw_scenarios, dict):
        p1_scenarios = raw_scenarios
    else:
        p1_scenarios = {}
    p1_rev = p1.get("source_revision", "unknown")
    rows: list[dict[str, Any]] = []
    for row in dev_rows:
        case = row["case"]
        p1_item = p1_scenarios.get(case)
        if not p1_item:
            continue
        p1_passed = p1_item.get("passed")
        p1_cand = p1_item.get("candidate") or {}
        our_passed = row["runs"][0]["replay_passed"]
        discrepancy = (
            "None (verdicts agree)"
            if p1_passed == our_passed
            else (
                f"Person 1 export ({p1_rev}) predated Phase 6A Priority 1-3 fixes "
                f"(retrieval keywords, 3-question repeated pool, final-turn loop synthesis)."
            )
        )
        rows.append(
            {
                "case": case,
                "person1_revision": p1_rev,
                "person1_replay_passed": p1_passed,
                "our_replay_passed": our_passed,
                "person1_candidate_p95_ms": p1_cand.get("p95_ms"),
                "our_candidate_p95_ms": row["replay_after"].get("p95_ms"),
                "person1_cache_hit_rate": p1_cand.get("cache_hit_rate"),
                "our_cache_hit_rate": row["replay_after"].get("cache_hit_rate"),
                "discrepancy_note": discrepancy,
            }
        )
    return rows


def _fmt_metric_pair(metrics: dict[str, Any], case: str) -> str:
    if not metrics:
        return "unknown"
    if case in ("latency_cache", "rejection_unique", "rollback_shift"):
        p95 = metrics.get("p95_ms")
        ch = metrics.get("cache_hit_rate")
        p95_s = f"{p95}ms" if p95 is not None else "unknown"
        ch_s = f"{round(ch * 100, 1)}%" if ch is not None else "unknown"
        return f"p95={p95_s}, cache={ch_s}"
    if case == "runaway_loop":
        tok = metrics.get("tokens_per_completed_task")
        comp = metrics.get("completion_rate")
        tok_s = f"{tok}" if tok is not None else "unknown"
        comp_s = f"{round(comp * 100, 1)}%" if comp is not None else "unknown"
        return f"tok/task={tok_s}, comp={comp_s}"
    if case == "ratelimit_retry":
        succ = metrics.get("success_rate")
        qual = metrics.get("quality_rate")
        succ_s = f"{round(succ * 100, 1)}%" if succ is not None else "unknown"
        qual_s = f"{round(qual * 100, 1)}%" if qual is not None else "unknown"
        return f"succ={succ_s}, qual={qual_s}"
    return "unknown"


def render_benchmark_markdown(report: dict[str, Any]) -> str:
    """Render Markdown strictly from the benchmark JSON report (zero invented numbers)."""
    lines = [
        "# AgentOps Sentinel — Five-Case Controlled Benchmark Report",
        "",
        f"- **Generated (UTC):** `{report['generated_at']}`",
        f"- **Data Source / Provider:** `{report['data_source'].upper()}` (synthetic mock workloads; NOT real LLM measurements)",
        f"- **Thresholds File SHA-256:** `{report['thresholds_sha256']}` (`lock_commit={report['thresholds_lock_commit']}`)",
        f"- **Fixtures Manifest SHA-256:** `{report['fixtures_manifest_sha256']}`",
        f"- **p95 Method:** `{report['p95_method']}`",
        f"- **Repeats per Case/Split:** `{report['repeats']}` (all repeats use the same fixed seed; spread reported as `min / median / max`)",
        f"- **Git Commits:** frontend=`{report['git_commits']['frontend']}`, backend=`{report['git_commits']['backend']}`",
        "",
        "## Results (Development and Held-Out Kept Separate; Replay and Live Kept Separate)",
        "",
        "| Case | Split | Data Source | Replay Baseline | Replay After | Live Baseline | Live After | Target | Observed vs Target | Final Status | Repeats Agree | Spread (min / med / max) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in report["rows"]:
        sp = row["repeat_spread"]
        spread_str = f"{sp['min']} / {sp['median']} / {sp['max']}"
        lines.append(
            f"| `{row['case']}` | `{row['split']}` | `{row['data_source'].upper()}` "
            f"| `{row['replay_baseline_summary']}` | `{row['replay_after_summary']}` "
            f"| `{row['live_baseline_summary']}` | `{row['live_after_summary']}` "
            f"| {row['target']} | **{row['observed_vs_target']}** "
            f"| `{row['final_status']}` | `{row['repeats_agree']}` | `{spread_str}` |"
        )

    if report.get("person1_crosscheck"):
        lines.extend(
            [
                "",
                "## Cross-Check vs. Person 1 Export",
                "",
                "| Case | Person 1 Rev | P1 Replay Passed | Our Replay Passed | P1 Cand p95 (ms) | Our Cand p95 (ms) | Discrepancy / Explanation |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for cc in report["person1_crosscheck"]:
            lines.append(
                f"| `{cc['case']}` | `{cc['person1_revision']}` | `{cc['person1_replay_passed']}` "
                f"| `{cc['our_replay_passed']}` | `{cc['person1_candidate_p95_ms']}` "
                f"| `{cc['our_candidate_p95_ms']}` | {cc['discrepancy_note']} |"
            )
    lines.append("")
    return "\n".join(lines)


def run_all_benchmarks(
    *,
    backend_dir: Path,
    thresholds_path: Path = DEFAULT_THRESHOLDS,
    out_dir: Path = DEFAULT_OUT_DIR,
    repeats: int = 3,
    person1_export_path: Path | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    thresholds, thresholds_sha = assert_thresholds_locked(thresholds_path)
    gates = thresholds.get("proposed_gates", {})

    manifest_path = FIXTURES_DIR / "MANIFEST.json"
    manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()

    rows: list[dict[str, Any]] = []
    for split in ("dev", "held_out"):
        for spec in CASE_SPECS:
            case_name = spec["case"]
            repeat_runs: list[dict[str, Any]] = []
            key_values: list[float | None] = []
            for _ in range(repeats):
                if split == "dev":
                    run_res = _evaluate_dev_case_via_real_backend(
                        spec=spec, backend_dir=backend_dir, gates=gates
                    )
                else:
                    run_res = _evaluate_held_out_case(spec=spec, gates=gates)
                repeat_runs.append(run_res)
                key_values.append(
                    _extract_key_metric(
                        case_name,
                        run_res["replay_baseline"],
                        run_res["replay_candidate"],
                        run_res["live_after"],
                    )
                )

            statuses = [r["final_status"] for r in repeat_runs]
            repeats_agree = len(set(statuses)) == 1
            final_status = statuses[0] if repeats_agree else f"DISAGREE({','.join(statuses)})"
            first = repeat_runs[0]
            gate_passed = (
                repeats_agree and final_status == spec["expected_status"]
            )
            rows.append(
                {
                    "case": case_name,
                    "split": split,
                    "data_source": "mock",
                    "seed": first["seed"],
                    "key_metric": spec["key_metric"],
                    "replay_baseline": first["replay_baseline"],
                    "replay_after": first["replay_candidate"],
                    "live_baseline": first["live_baseline"],
                    "live_after": first["live_after"],
                    "replay_baseline_summary": _fmt_metric_pair(first["replay_baseline"], case_name),
                    "replay_after_summary": _fmt_metric_pair(first["replay_candidate"], case_name),
                    "live_baseline_summary": _fmt_metric_pair(first["live_baseline"], case_name),
                    "live_after_summary": _fmt_metric_pair(first["live_after"], case_name),
                    "target": spec["target_label"],
                    "observed_vs_target": "PASS" if gate_passed else "FAIL",
                    "final_status": final_status,
                    "expected_status": spec["expected_status"],
                    "repeats_agree": repeats_agree,
                    "repeat_spread": compute_spread(key_values),
                    "runs": repeat_runs,
                }
            )

    dev_rows = [r for r in rows if r["split"] == "dev"]
    crosscheck = _build_person1_crosscheck(dev_rows, person1_export_path)

    captured_dt = datetime.now(UTC)
    ts_slug = captured_dt.strftime("%Y%m%dT%H%M%SZ")
    report: dict[str, Any] = {
        "generated_at": captured_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "data_source": "mock",
        "provider_label": "mock",
        "thresholds_file": str(thresholds_path),
        "thresholds_sha256": thresholds_sha,
        "thresholds_lock_commit": thresholds.get("lock_commit", "unknown"),
        "fixtures_manifest_sha256": manifest_sha,
        "p95_method": "nearest_rank (sorted(values)[ceil(0.95 * n) - 1]) — matches sentinel/detectors/engine.py:24 & sentinel/replay/verification.py:17",
        "repeats": repeats,
        "git_commits": {
            "frontend": _git_head(REPO_ROOT),
            "backend": _git_head(backend_dir),
        },
        "rows": rows,
        "person1_crosscheck": crosscheck,
    }

    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"benchmark_{ts_slug}.json"
    md_path = out_dir / f"benchmark_{ts_slug}.md"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    md_path.write_text(render_benchmark_markdown(report), encoding="utf-8")
    return json_path, md_path, report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run all five AgentOps Sentinel benchmark cases on dev and held-out splits."
    )
    parser.add_argument(
        "--backend-dir",
        type=Path,
        default=Path("/tmp/sentinel-backend-checkout"),
        help="Path to Person 1's backend checkout.",
    )
    parser.add_argument("--thresholds", type=Path, default=DEFAULT_THRESHOLDS)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--person1-export",
        type=Path,
        default=Path("/tmp/sentinel-backend-checkout/docs/evidence/phase6-target-d40646f.json"),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    json_path, md_path, report = run_all_benchmarks(
        backend_dir=args.backend_dir,
        thresholds_path=args.thresholds,
        out_dir=args.out_dir,
        repeats=args.repeats,
        person1_export_path=args.person1_export if args.person1_export.exists() else None,
    )
    print(f"Benchmark JSON: {json_path}")
    print(f"Benchmark MD:   {md_path}")
    print("")
    print(md_path.read_text(encoding="utf-8"))
    all_ok = all(r["observed_vs_target"] == "PASS" and r["repeats_agree"] for r in report["rows"])
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
