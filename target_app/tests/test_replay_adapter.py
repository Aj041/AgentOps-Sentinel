"""Isolation, determinism, and conformance tests for target_app.replay_adapter."""

from __future__ import annotations

import asyncio
import builtins
import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import pytest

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
    ReplayCase,
    ReplayRequest,
    TargetAgent,
    TargetReplayAdapter,
    VirtualClock,
    run_case,
)


@contextmanager
def isolation_guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail immediately if replay attempts any network socket I/O or file write."""
    real_open = builtins.open
    real_socket = socket.socket

    def _guard_socket(
        family: int = socket.AF_INET, *args: Any, **kwargs: Any
    ) -> Any:
        # Allow asyncio's internal AF_UNIX self-pipe; forbid all IP/network sockets.
        if family != socket.AF_UNIX:
            raise AssertionError(
                f"Replay attempted forbidden network socket access (family={family})!"
            )
        return real_socket(family, *args, **kwargs)

    def _forbid_connect(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("Replay attempted forbidden network connection!")

    def _guard_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if any(flag in mode for flag in ("w", "a", "x", "+")):
            raise AssertionError(
                f"Replay attempted forbidden file write: {file!r} mode={mode!r}"
            )
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(socket, "socket", _guard_socket)
    monkeypatch.setattr(socket, "create_connection", _forbid_connect)
    monkeypatch.setattr(builtins, "open", _guard_open)
    yield


def _cache_enabled_config() -> RuntimeConfig:
    return RuntimeConfig(
        version=2,
        parent_version=1,
        cache=CacheConfig(enabled=True, mode="exact", ttl_s=120),
        agent=AgentConfig(max_iterations=3, token_budget=2048),
        retry=RetryConfig(max_attempts=1, backoff_ms=250),
        provider=ProviderConfig(primary="mock", fallback=None),
        applied_by="operator",
    )


def _sample_case(case_id: str, question: str) -> ReplayCase:
    return ReplayCase(
        case_id=case_id,
        question=question,
        recorded_tool_outputs=(
            {
                "tool": "search_docs",
                "output": "[doc_01] Exact-match caching stores normalized question hashes.",
            },
        ),
        expected_substring="Exact-match caching",
    )


def test_repeated_inputs_hit_isolated_cache_and_unique_never_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = TargetReplayAdapter(use_virtual_clock=True)
    cfg = _cache_enabled_config()

    repeated_req = ReplayRequest(
        cases=(
            _sample_case("c1", "What is the exact-match caching policy?"),
            _sample_case("c2", "What is the exact-match caching policy?"),
            _sample_case("c3", "What is the exact-match caching policy?"),
        ),
        candidate_config=cfg,
        seed=42,
    )
    unique_req = ReplayRequest(
        cases=(
            _sample_case("u1", "What is the exact-match caching policy case 1?"),
            _sample_case("u2", "What is the exact-match caching policy case 2?"),
            _sample_case("u3", "What is the exact-match caching policy case 3?"),
        ),
        candidate_config=cfg,
        seed=42,
    )

    with isolation_guard(monkeypatch):
        rep_results = adapter.run_batch(repeated_req)
        uniq_results = adapter.run_batch(unique_req)

    assert [r.cache_hit for r in rep_results] == [False, True, True]
    assert all(r.quality_passed for r in rep_results)
    assert rep_results[0].answer_hash == rep_results[1].answer_hash
    assert [r.cache_hit for r in uniq_results] == [False, False, False]


def test_production_state_unchanged_before_and_after_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _ProdCfg:
        def current(self) -> RuntimeConfig:
            return BASELINE_TARGET_CONFIG

        def status(self) -> ConfigStatus:
            return ConfigStatus(
                state=ConfigState.OK,
                current_version=1,
                last_success_ts="2026-12-18T00:00:00Z",
                consecutive_failures=0,
                adopted_count=1,
                stale_count=0,
                rejected_count=0,
            )

        def on_config_change(self, _cb: Any) -> None:
            return None

    telemetry = TelemetryClient(
        sentinel_url="http://sentinel.local",
        app_id="11111111-1111-4111-8111-111111111111",
        app_token="secret",
        http_post=lambda *_a: (201, "{}"),
    )
    prod_agent = TargetAgent(
        config_manager=_ProdCfg(),
        telemetry_client=telemetry,
        provider=MockProvider(clock=VirtualClock()),
        clock=VirtualClock(),
    )
    prod_agent.ask("Warm up production agent once.")
    before_state = prod_agent.state_snapshot()
    before_queue = telemetry.status().queue_depth

    adapter = TargetReplayAdapter(use_virtual_clock=True)
    req = ReplayRequest(
        cases=(_sample_case("p1", "What is the exact-match caching policy?"),),
        candidate_config=_cache_enabled_config(),
        seed=99,
    )
    with isolation_guard(monkeypatch):
        results = adapter.run_batch(req)

    assert len(results) == 1
    assert prod_agent.state_snapshot() == before_state
    assert telemetry.status().queue_depth == before_queue


def test_missing_recorded_tool_output_counted_as_miss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = ReplayCase(
        case_id="miss-1",
        question="What is the exact-match caching policy in the corpus?",
        recorded_tool_outputs=(),  # No recorded output for search_docs!
    )
    with isolation_guard(monkeypatch):
        res = run_case(case, BASELINE_TARGET_CONFIG, seed=7)

    assert res.quality_signals["tool_miss_count"] == 1
    assert res.quality_passed is False


def test_determinism_identical_request_and_seed() -> None:
    adapter = TargetReplayAdapter(use_virtual_clock=True)
    req = ReplayRequest(
        cases=(
            _sample_case("d1", "What is the exact-match caching policy?"),
            _sample_case("d2", "What is the exact-match caching policy?"),
        ),
        candidate_config=_cache_enabled_config(),
        seed=123,
    )
    r1 = adapter.run_batch(req)
    r2 = adapter.run_batch(req)
    assert r1 == r2


def test_timeout_returns_timeout_status_without_raising() -> None:
    class _SlowProvider:
        def complete(self, *_args: Any, **_kwargs: Any) -> Any:
            time.sleep(0.25)
            return MockProvider(clock=VirtualClock()).complete(*_args, **_kwargs)

    adapter = TargetReplayAdapter(
        use_virtual_clock=True,
        provider_factory=lambda _ctx, _fs: _SlowProvider(),
    )
    req = ReplayRequest(
        cases=(_sample_case("t1", "Simple ping"),),
        candidate_config=BASELINE_TARGET_CONFIG,
        case_timeout_seconds=0.05,
        total_budget_seconds=1.0,
    )
    results = adapter.run_batch(req)
    assert len(results) == 1
    assert results[0].status == "timeout"
    assert results[0].error_code == "timeout"
    assert results[0].task_completed is False
    assert results[0].usage_known is False
    assert results[0].tokens_in is None


def test_unknown_provider_usage_sets_usage_known_false() -> None:
    @dataclass(frozen=True)
    class _NoUsageResp:
        text: str
        tool_calls: tuple[Any, ...] = ()
        usage: Any = None
        latency_ms: float = 5.0
        provider_label: str = "mock"
        model: str = "mock-v1"

    class _NoUsageProvider:
        def complete(self, *_args: Any, **_kwargs: Any) -> Any:
            return _NoUsageResp(text="Answer with unknown token usage.")

    res = run_case(
        ReplayCase(case_id="u0", question="Hello"),
        BASELINE_TARGET_CONFIG,
        provider=_NoUsageProvider(),
    )
    assert res.status == "ok"
    assert res.usage_known is False
    assert res.tokens_in is None
    assert res.tokens_out is None


def test_adapter_protocol_conformance() -> None:
    adapter = TargetReplayAdapter(use_virtual_clock=True)
    assert adapter.mode == "mock"
    assert adapter.name == "target-rag-agent"
    assert adapter.version == "1"

    ctx_base = adapter.new_context()
    ctx_cand = adapter.new_context()
    assert ctx_base is not ctx_cand

    case = _sample_case("a1", "What is the exact-match caching policy?")
    r_base = asyncio.run(
        adapter.execute(case, BASELINE_TARGET_CONFIG, {"seed": 42}, ctx_base)
    )
    r_cand = asyncio.run(
        adapter.execute(case, _cache_enabled_config(), {"seed": 42}, ctx_cand)
    )
    assert r_base.status == "ok"
    assert r_cand.status == "ok"
    assert r_cand.quality_signals["clock_type"] == "virtual"
