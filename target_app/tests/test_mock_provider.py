"""Unit tests for target_app.mock_provider using VirtualClock (no sleep, no network)."""

from __future__ import annotations

import math

import pytest

from target_app import (
    FaultState,
    MockProvider,
    RateLimitError,
    VirtualClock,
)

TOOLS = [{"name": "search_docs", "description": "Search synthetic corpus"}]


def _nearest_rank_p95(values: list[float]) -> float:
    ordered = sorted(values)
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return ordered[idx]


def test_identical_input_and_seed_produce_identical_output() -> None:
    clock1 = VirtualClock()
    clock2 = VirtualClock()
    p1 = MockProvider(base_latency_ms=50.0, latency_jitter_ms=25.0, clock=clock1)
    p2 = MockProvider(base_latency_ms=50.0, latency_jitter_ms=25.0, clock=clock2)

    messages = [{"role": "user", "content": "What is the retry backoff policy?"}]
    r1 = p1.complete(messages, tools=TOOLS, seed=42)
    r2 = p2.complete(messages, tools=TOOLS, seed=42)

    assert r1 == r2
    assert r1.provider_label == "mock"
    assert r1.usage.usage_source == "mock_estimate"
    assert r1.tool_calls and r1.tool_calls[0].name == "search_docs"

    # After tool output arrives, both converge to identical final answers.
    followup = [
        *messages,
        {"role": "tool", "content": "Retry backoff is 250ms up to 3 attempts."},
    ]
    a1 = p1.complete(followup, tools=TOOLS, seed=42)
    a2 = p2.complete(followup, tools=TOOLS, seed=42)
    assert a1 == a2
    assert a1.tool_calls == ()
    assert a1.text is not None and "250ms" in a1.text
    assert a1.provider_label == "mock"
    assert a1.usage.usage_source == "mock_estimate"


def test_slow_mode_raises_p95_with_virtual_clock() -> None:
    base_clock = VirtualClock()
    slow_clock = VirtualClock()

    baseline_provider = MockProvider(
        base_latency_ms=60.0,
        latency_jitter_ms=10.0,
        fault_state=FaultState(slow_mode=False),
        clock=base_clock,
    )
    slow_provider = MockProvider(
        base_latency_ms=60.0,
        latency_jitter_ms=10.0,
        fault_state=FaultState(
            slow_mode=True,
            slow_extra_latency_ms=400.0,
            slow_fraction=0.5,
        ),
        clock=slow_clock,
    )

    base_latencies = [
        baseline_provider.complete(
            [{"role": "user", "content": f"hello world {i}"}], seed=i
        ).latency_ms
        for i in range(40)
    ]
    slow_latencies = [
        slow_provider.complete(
            [{"role": "user", "content": f"hello world {i}"}], seed=i
        ).latency_ms
        for i in range(40)
    ]

    assert _nearest_rank_p95(slow_latencies) >= _nearest_rank_p95(base_latencies) + 350.0


def test_loop_mode_never_returns_final_answer_unless_capped() -> None:
    clock = VirtualClock()
    provider = MockProvider(
        fault_state=FaultState(loop_mode=True),
        clock=clock,
    )
    messages: list[dict[str, str]] = [
        {"role": "user", "content": "Check the runbook policy for latency."}
    ]

    for step in range(12):
        resp = provider.complete(messages, tools=TOOLS, seed=7)
        assert resp.provider_label == "mock"
        assert resp.usage.usage_source == "mock_estimate"
        assert resp.text is None
        assert len(resp.tool_calls) == 1
        assert resp.tool_calls[0].arguments["step"] == step + 1
        messages.append({"role": "tool", "content": f"partial result {step + 1}"})


def test_rate_limit_mode_errors_at_limit_and_recovers_after_window() -> None:
    clock = VirtualClock()
    fault = FaultState(
        rate_limit_mode=True,
        rate_limit_window_seconds=10.0,
        rate_limit_max_calls=3,
    )
    provider = MockProvider(
        base_latency_ms=10.0,
        latency_jitter_ms=0.0,
        fault_state=fault,
        clock=clock,
    )
    msg = [{"role": "user", "content": "status check"}]

    for i in range(3):
        resp = provider.complete(msg, seed=i)
        assert resp.provider_label == "mock"

    with pytest.raises(RateLimitError) as exc_info:
        provider.complete(msg, seed=99)
    assert exc_info.value.status_code == 429
    assert exc_info.value.error_category == "rate_limit"

    # Advance virtual clock past the 10s window; provider recovers immediately.
    clock.advance(10.1)
    recovered = provider.complete(msg, seed=100)
    assert recovered.provider_label == "mock"
    assert recovered.text is not None
