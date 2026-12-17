"""Unit and target_app integration tests for faults/ workloads and runner."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from client import ConfigState, ConfigStatus
from faults import (
    REPEATED_POOL,
    generate_mixed_workload,
    generate_repeated_workload,
    generate_shift_workload,
    generate_unique_workload,
    run_fault_scenario,
)
from target_app import (
    BASELINE_TARGET_CONFIG,
    FaultState,
    MockProvider,
    TargetAgent,
    VirtualClock,
    create_app,
)

FAULT_SECRET = "local-test-fault-secret-1234567890"


class _StaticFakeConfig:
    def current(self) -> Any:
        return BASELINE_TARGET_CONFIG

    def status(self) -> ConfigStatus:
        return ConfigStatus(
            state=ConfigState.OK,
            current_version=1,
            last_success_ts="2026-12-17T00:00:00Z",
            consecutive_failures=0,
            adopted_count=1,
            stale_count=0,
            rejected_count=0,
        )

    def on_config_change(self, _cb: Any) -> None:
        return None


def _make_target_client() -> tuple[TestClient, TargetAgent]:
    clock = VirtualClock()
    provider = MockProvider(
        base_latency_ms=40.0,
        latency_jitter_ms=5.0,
        fault_state=FaultState(),
        clock=clock,
    )
    agent = TargetAgent(
        config_manager=_StaticFakeConfig(),
        provider=provider,
        clock=clock,
    )
    app = create_app(agent, fault_control_secret=FAULT_SECRET)
    return TestClient(app), agent


def _testclient_post_adapter(client: TestClient) -> Any:
    def _post(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> tuple[int, Any]:
        # Extract path from http://testserver/...
        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        resp = client.post(path, headers=headers, json=payload)
        return resp.status_code, resp.json()

    return _post


def test_workloads_are_byte_identical_for_same_seed() -> None:
    for fn in (
        lambda: generate_repeated_workload(30, seed=123, unique_pool_size=3),
        lambda: generate_unique_workload(30, seed=123),
        lambda: generate_mixed_workload(30, seed=123, repeated_ratio=0.5),
        lambda: generate_shift_workload(30, seed=123, switch_at_index=12),
    ):
        a = json.dumps(fn()).encode("utf-8")
        b = json.dumps(fn()).encode("utf-8")
        assert a == b


def test_unique_repeated_and_shift_workload_properties() -> None:
    unique = generate_unique_workload(40, seed=7)
    assert len(unique) == 40
    assert len(set(unique)) == 40

    repeated = generate_repeated_workload(40, seed=7, unique_pool_size=3)
    assert len(repeated) == 40
    assert len(set(repeated)) <= 3
    assert set(repeated).issubset(set(REPEATED_POOL[:3]))

    shifted = generate_shift_workload(20, seed=7, switch_at_index=8, unique_pool_size=3)
    assert len(shifted) == 20
    assert all(q in REPEATED_POOL[:3] for q in shifted[:8])
    assert len(set(shifted[8:])) == 12
    assert all(q not in REPEATED_POOL for q in shifted[8:])


def test_fault_control_endpoint_requires_secret_and_refuses_public_url() -> None:
    # Disabled when no secret configured -> 404.
    disabled_app = create_app()
    disabled_client = TestClient(disabled_app)
    assert disabled_client.post("/_faults", json={"loop_mode": True}).status_code == 404

    # Enabled with secret -> 401 when missing or wrong secret.
    client, _agent = _make_target_client()
    assert client.post("/_faults", json={"loop_mode": True}).status_code == 401
    assert (
        client.post(
            "/_faults",
            headers={"X-Fault-Secret": "wrong-secret"},
            json={"loop_mode": True},
        ).status_code
        == 401
    )

    # Runner refuses non-local URLs by default.
    with pytest.raises(ValueError, match="non-local"):
        run_fault_scenario("latency", target_url="https://example.com", dry_run=True)


def test_dry_run_sends_no_requests() -> None:
    called = False

    def fail_if_called(*_args: Any, **_kwargs: Any) -> tuple[int, Any]:
        nonlocal called
        called = True
        return 500, {}

    rec = run_fault_scenario(
        "latency",
        target_url="http://127.0.0.1:8001",
        requests_count=15,
        dry_run=True,
        out_dir=None,
        http_post_json=fail_if_called,
    )
    assert called is False
    assert rec.dry_run is True
    assert rec.requests_planned == 15
    assert rec.requests_sent == 0


def test_integration_all_three_faults_signal_and_reset_cleanly(tmp_path: Path) -> None:
    client, agent = _make_target_client()
    post = _testclient_post_adapter(client)

    base = run_fault_scenario(
        "baseline",
        target_url="http://testserver",
        fault_secret=FAULT_SECRET,
        seed=42,
        requests_count=15,
        out_dir=tmp_path,
        http_post_json=post,
    )
    assert base.requests_sent == 15
    assert base.fault_reset_ok is True
    assert (tmp_path / f"{base.run_id}.json").exists()

    # 1) Latency fault: p95 increases significantly, then slow_mode resets to False.
    lat = run_fault_scenario(
        "latency",
        target_url="http://testserver",
        fault_secret=FAULT_SECRET,
        seed=42,
        requests_count=15,
        out_dir=tmp_path,
        http_post_json=post,
    )
    assert lat.p95_latency_ms > base.p95_latency_ms + 300.0
    assert lat.fault_reset_ok is True
    assert agent.fault_state() == {
        "slow_mode": False,
        "loop_mode": False,
        "rate_limit_mode": False,
    }

    # 2) Loop fault: iterations jump to baseline cap (8) with truncated status, then reset.
    loop = run_fault_scenario(
        "loop",
        target_url="http://testserver",
        fault_secret=FAULT_SECRET,
        seed=42,
        requests_count=5,
        out_dir=tmp_path,
        http_post_json=post,
    )
    assert loop.avg_iterations == 8.0
    assert loop.status_counts.get("truncated", 0) == 5
    assert loop.fault_reset_ok is True
    assert agent.fault_state()["loop_mode"] is False

    # 3) Rate-limit fault: produces rate_limited errors, then resets cleanly.
    rl = run_fault_scenario(
        "ratelimit",
        target_url="http://testserver",
        fault_secret=FAULT_SECRET,
        seed=42,
        requests_count=6,
        out_dir=tmp_path,
        http_post_json=post,
    )
    assert rl.status_counts.get("rate_limited", 0) >= 3
    assert rl.fault_reset_ok is True
    assert agent.fault_state()["rate_limit_mode"] is False


def test_fault_always_resets_even_on_interrupt() -> None:
    client, agent = _make_target_client()
    real_post = _testclient_post_adapter(client)
    ask_calls = 0

    def interrupting_post(
        url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float
    ) -> tuple[int, Any]:
        nonlocal ask_calls
        if url.endswith("/ask"):
            ask_calls += 1
            if ask_calls == 2:
                raise KeyboardInterrupt("simulated Ctrl+C")
        return real_post(url, headers, payload, timeout)

    with pytest.raises(KeyboardInterrupt):
        run_fault_scenario(
            "loop",
            target_url="http://testserver",
            fault_secret=FAULT_SECRET,
            requests_count=5,
            out_dir=None,
            http_post_json=interrupting_post,
        )

    assert agent.fault_state()["loop_mode"] is False
