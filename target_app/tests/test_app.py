"""Unit tests for target_app FastAPI service and TargetAgent using TestClient."""

from __future__ import annotations

import json
import logging
from typing import Any

from fastapi.testclient import TestClient

from client import (
    AgentConfig,
    CacheConfig,
    ConfigState,
    ConfigStatus,
    ProviderConfig,
    RetryConfig,
    RuntimeConfig,
    TelemetryClient,
)
from target_app import (
    BASELINE_TARGET_CONFIG,
    FaultState,
    MockProvider,
    TargetAgent,
    VirtualClock,
    create_app,
)


class FakeConfigManager:
    """In-memory ConfigManager test double supporting instant runtime config updates."""

    def __init__(self, initial: RuntimeConfig = BASELINE_TARGET_CONFIG) -> None:
        self._cfg = initial
        self._listeners: list[Any] = []
        self._adopted = 0

    def current(self) -> RuntimeConfig:
        return self._cfg

    def status(self) -> ConfigStatus:
        return ConfigStatus(
            state=ConfigState.OK,
            current_version=self._cfg.version,
            last_success_ts="2026-12-17T00:00:00Z",
            consecutive_failures=0,
            adopted_count=self._adopted,
            stale_count=0,
            rejected_count=0,
        )

    def on_config_change(self, callback: Any) -> None:
        self._listeners.append(callback)

    def push_config(self, new_cfg: RuntimeConfig) -> None:
        self._cfg = new_cfg
        self._adopted += 1
        for cb in list(self._listeners):
            cb(new_cfg)


def _make_harness(
    *,
    fault_state: FaultState | None = None,
    initial_cfg: RuntimeConfig = BASELINE_TARGET_CONFIG,
) -> tuple[TestClient, FakeConfigManager, list[dict[str, Any]], VirtualClock]:
    clock = VirtualClock()
    captured_events: list[dict[str, Any]] = []

    def mock_post(
        url: str, headers: dict[str, str], body: str, timeout: float
    ) -> tuple[int, str]:
        captured_events.append(json.loads(body))
        return 201, "{}"

    cfg_mgr = FakeConfigManager(initial_cfg)
    telemetry = TelemetryClient(
        sentinel_url="http://sentinel.local",
        app_id="11111111-1111-4111-8111-111111111111",
        app_token="test-token-value-not-logged",
        config_manager=cfg_mgr,  # type: ignore[arg-type]
        max_batch_size=50,
        http_post=mock_post,
    )
    provider = MockProvider(
        base_latency_ms=40.0,
        latency_jitter_ms=5.0,
        fault_state=fault_state or FaultState(),
        clock=clock,
    )
    agent = TargetAgent(
        config_manager=cfg_mgr,
        telemetry_client=telemetry,
        provider=provider,
        clock=clock,
    )
    app = create_app(agent)
    client = TestClient(app)
    return client, cfg_mgr, captured_events, clock


def test_baseline_answers_with_sources_and_no_raw_text_in_info_logs(
    caplog: Any,
) -> None:
    http, _cfg_mgr, _events, _clock = _make_harness()
    assert http.get("/health").json() == {"status": "ok"}

    question = "What is the exact-match caching policy in the corpus?"
    with caplog.at_level(logging.INFO, logger="sentinel.target_app.agent"):
        resp = http.post("/ask", json={"question": question})

    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["cache_hit"] is False
    assert body["config_version"] == 1
    assert body["iterations"] == 2
    assert "doc_01" in body["sources"]
    assert "Exact-match caching" in body["answer"]

    # Raw question and answer text must never appear in INFO logs.
    assert question not in caplog.text
    assert body["answer"] not in caplog.text

    state_resp = http.get("/state")
    assert state_resp.status_code == 200
    state = state_resp.json()
    assert state["config_version"] == 1
    assert "cache_stats" in state
    assert "test-token-value-not-logged" not in json.dumps(state)


def test_runtime_config_flip_enables_cache_without_restart() -> None:
    http, cfg_mgr, _events, _clock = _make_harness()
    q = "What is the exact-match caching policy?"

    # Baseline (cache disabled): two identical requests are both misses.
    r1 = http.post("/ask", json={"question": q}).json()
    r2 = http.post("/ask", json={"question": q}).json()
    assert r1["cache_hit"] is False
    assert r2["cache_hit"] is False
    assert r2["config_version"] == 1

    # Flip cache.enabled=True live at runtime (version 2); no restart needed.
    cfg_mgr.push_config(
        RuntimeConfig(
            version=2,
            parent_version=1,
            cache=CacheConfig(enabled=True, mode="exact", ttl_s=120),
            agent=AgentConfig(max_iterations=8, token_budget=2048),
            retry=RetryConfig(max_attempts=1, backoff_ms=250),
            provider=ProviderConfig(primary="mock", fallback=None),
            applied_by="operator",
        )
    )

    r3 = http.post("/ask", json={"question": q}).json()
    r4 = http.post("/ask", json={"question": q}).json()
    assert r3["config_version"] == 2
    assert r3["cache_hit"] is False  # warms the rebuilt cache
    assert r4["config_version"] == 2
    assert r4["cache_hit"] is True   # exact-match hit!
    assert r4["iterations"] == 0
    assert r4["answer"] == r3["answer"]


def test_loop_mode_stopped_gracefully_by_max_iterations() -> None:
    http, cfg_mgr, _events, _clock = _make_harness(
        fault_state=FaultState(loop_mode=True)
    )
    cfg_mgr.push_config(
        RuntimeConfig(
            version=2,
            parent_version=1,
            cache=CacheConfig(enabled=False, mode="exact", ttl_s=60),
            agent=AgentConfig(max_iterations=3, token_budget=2048),
            retry=RetryConfig(max_attempts=1, backoff_ms=250),
            provider=ProviderConfig(primary="mock", fallback=None),
            applied_by="operator",
        )
    )

    resp = http.post(
        "/ask", json={"question": "Check the runaway loop runbook policy."}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "truncated"
    assert body["iterations"] == 3
    assert body["config_version"] == 2
    assert "Partial answer" in body["answer"]


def test_rate_limit_fails_at_baseline_and_recovers_with_retry_or_fallback() -> None:
    fault = FaultState(
        rate_limit_mode=True,
        rate_limit_window_seconds=0.5,
        rate_limit_max_calls=1,
    )
    http, cfg_mgr, _events, _clock = _make_harness(fault_state=fault)

    # First call uses the 1 allowed call in the 0.5s window.
    first = http.post("/ask", json={"question": "Simple ping"}).json()
    assert first["status"] == "ok"

    # Second call immediately hits rate limit at baseline (max_attempts=1, fallback=None).
    second = http.post("/ask", json={"question": "Simple ping 2"}).json()
    assert second["status"] == "rate_limited"

    # Enable retries with backoff_ms=400 (2nd/3rd attempt clears the 0.5s virtual window).
    cfg_mgr.push_config(
        RuntimeConfig(
            version=2,
            parent_version=1,
            cache=CacheConfig(enabled=False, mode="exact", ttl_s=60),
            agent=AgentConfig(max_iterations=8, token_budget=2048),
            retry=RetryConfig(max_attempts=3, backoff_ms=400),
            provider=ProviderConfig(primary="mock", fallback=None),
            applied_by="operator",
        )
    )
    third = http.post("/ask", json={"question": "Simple ping 3"}).json()
    assert third["status"] == "ok"
    assert third["config_version"] == 2

    # Now make the window long so retries alone cannot wait it out, and enable fallback.
    fault.rate_limit_window_seconds = 60.0
    cfg_mgr.push_config(
        RuntimeConfig(
            version=3,
            parent_version=2,
            cache=CacheConfig(enabled=False, mode="exact", ttl_s=60),
            agent=AgentConfig(max_iterations=8, token_budget=2048),
            retry=RetryConfig(max_attempts=2, backoff_ms=100),
            provider=ProviderConfig(primary="mock", fallback="openai"),
            applied_by="operator",
        )
    )
    fourth = http.post(
        "/ask", json={"question": "What is the rate-limit retry policy?"}
    ).json()
    assert fourth["status"] == "ok"
    assert fourth["config_version"] == 3
    assert "Fallback retrieval answer" in fourth["answer"]
    assert "doc_03" in fourth["sources"]
