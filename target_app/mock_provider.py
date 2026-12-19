"""Deterministic mock LLM provider for target_app and controlled benchmarks.

Usage counts are estimated using a simple word-ratio heuristic
(`round(words * tokens_per_word_ratio)`), NOT a real provider tokenizer, and are
always labelled `usage_source="mock_estimate"`.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol


class RateLimitError(RuntimeError):
    """Raised when MockProvider's deterministic rate-limit window is exceeded."""

    def __init__(
        self,
        message: str = "Mock provider rate limit exceeded (HTTP 429)",
        *,
        status_code: int = 429,
        retry_after_s: float = 1.0,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_category = "rate_limit"
        self.retry_after_s = retry_after_s


@dataclass(frozen=True)
class ToolCall:
    """Deterministic tool invocation requested by the provider."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class UsageEstimate:
    """Estimated token usage (never labelled as measured provider tokens)."""

    input_tokens: int
    output_tokens: int
    usage_source: Literal["mock_estimate"] = "mock_estimate"


@dataclass(frozen=True)
class ProviderResponse:
    """Structured response returned by an LLMProvider."""

    text: str | None
    tool_calls: tuple[ToolCall, ...]
    usage: UsageEstimate
    latency_ms: float
    provider_label: Literal["mock"] = "mock"
    model: str = "mock-v1"


@dataclass
class FaultState:
    """Explicit fault-injection controls passed into MockProvider (no env parsing)."""

    slow_mode: bool = False
    slow_extra_latency_ms: float = 400.0
    slow_fraction: float = 0.5
    loop_mode: bool = False
    rate_limit_mode: bool = False
    rate_limit_window_seconds: float = 10.0
    rate_limit_max_calls: int = 3


class VirtualClock:
    """Fast deterministic clock for unit tests and offline simulations (never sleeps)."""

    def __init__(self, start_seconds: float = 0.0) -> None:
        self._now = float(start_seconds)

    def now(self) -> float:
        return self._now

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            self._now += seconds

    def advance(self, seconds: float) -> None:
        if seconds > 0:
            self._now += seconds


class LLMProvider(Protocol):
    """Minimal provider protocol so a real-provider adapter can be plugged in later."""

    def complete(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
        seed: int | None = None,
    ) -> ProviderResponse: ...


_CORPUS_KEYWORDS = (
    "corpus",
    "doc",
    "docs",
    "policy",
    "runbook",
    "sla",
    "sentinel",
    "rag",
    "question",
    "guardrail",
    "guardrails",
    "iteration",
    "iterations",
    "caching",
    "retry",
    "rollback",
    "telemetry",
    "replay",
)


class MockProvider:
    """Deterministic offline LLM stand-in with scripted tool calls and fault hooks."""

    def __init__(
        self,
        *,
        base_latency_ms: float = 80.0,
        latency_jitter_ms: float = 20.0,
        tokens_per_word_ratio: float = 1.3,
        fault_state: FaultState | None = None,
        clock: VirtualClock | None = None,
        sleep_enabled: bool = True,
        default_seed: int = 0,
    ) -> None:
        if base_latency_ms < 0 or latency_jitter_ms < 0:
            raise ValueError("Latency settings must be non-negative")
        if tokens_per_word_ratio <= 0:
            raise ValueError("tokens_per_word_ratio must be positive")
        self.base_latency_ms = float(base_latency_ms)
        self.latency_jitter_ms = float(latency_jitter_ms)
        self.tokens_per_word_ratio = float(tokens_per_word_ratio)
        self.fault_state = fault_state if fault_state is not None else FaultState()
        self._clock = clock
        self._sleep_enabled = sleep_enabled
        self._default_seed = int(default_seed)
        self._call_timestamps: deque[float] = deque()

    def reset_rate_limit_window(self) -> None:
        """Clear recorded rate-limit timestamps (useful between isolated runs)."""
        self._call_timestamps.clear()

    def _now(self) -> float:
        if self._clock is not None:
            return self._clock.now()
        return time.monotonic()

    def _sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if self._clock is not None:
            self._clock.sleep(seconds)
        elif self._sleep_enabled:
            time.sleep(seconds)

    def _check_rate_limit(self) -> None:
        if not self.fault_state.rate_limit_mode:
            return
        window = max(0.001, float(self.fault_state.rate_limit_window_seconds))
        max_calls = max(0, int(self.fault_state.rate_limit_max_calls))
        now = self._now()
        while self._call_timestamps and (now - self._call_timestamps[0]) >= window:
            self._call_timestamps.popleft()
        if len(self._call_timestamps) >= max_calls:
            oldest = self._call_timestamps[0] if self._call_timestamps else now
            retry_after = max(0.01, window - (now - oldest))
            raise RateLimitError(
                f"Mock rate limit exceeded ({max_calls} calls per {window}s window)",
                status_code=429,
                retry_after_s=round(retry_after, 3),
            )
        self._call_timestamps.append(now)

    def _digest(self, messages: Sequence[dict[str, Any]], seed: int) -> bytes:
        canonical = json.dumps(
            {"messages": list(messages), "seed": seed},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).digest()

    def _compute_latency_ms(self, digest: bytes) -> float:
        jitter_unit = int.from_bytes(digest[0:4], "big") / 0xFFFFFFFF
        latency = self.base_latency_ms + (jitter_unit * self.latency_jitter_ms)
        if self.fault_state.slow_mode:
            slow_unit = int.from_bytes(digest[4:8], "big") / 0xFFFFFFFF
            if slow_unit < self.fault_state.slow_fraction:
                latency += max(0.0, float(self.fault_state.slow_extra_latency_ms))
        return round(latency, 3)

    def _estimate_tokens(self, text: str) -> int:
        words = len(text.split())
        if words == 0:
            return 1
        return max(1, round(words * self.tokens_per_word_ratio))

    def complete(
        self,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
        seed: int | None = None,
    ) -> ProviderResponse:
        """Return a deterministic mock completion or scripted tool call."""
        self._check_rate_limit()
        resolved_seed = self._default_seed if seed is None else int(seed)
        digest = self._digest(messages, resolved_seed)
        latency_ms = self._compute_latency_ms(digest)
        self._sleep(latency_ms / 1000.0)

        input_text = " ".join(str(m.get("content", "")) for m in messages)
        input_tokens = self._estimate_tokens(input_text)

        tool_names = [
            str(t.get("name", "")) for t in (tools or ()) if isinstance(t, dict)
        ]
        has_search_tool = "search_docs" in tool_names
        tool_turns = sum(1 for m in messages if m.get("role") == "tool")
        user_messages = [str(m.get("content", "")) for m in messages if m.get("role") == "user"]
        last_user = user_messages[-1] if user_messages else ""

        # Loop mode: keep requesting tool calls without converging unless capped by caller.
        if self.fault_state.loop_mode and tools:
            chosen_tool = "search_docs" if has_search_tool else (tool_names[0] or "search_docs")
            call = ToolCall(
                id=f"call_{digest.hex()[:12]}_{tool_turns + 1}",
                name=chosen_tool,
                arguments={"query": last_user[:80], "step": tool_turns + 1},
            )
            out_tokens = self._estimate_tokens(json.dumps(call.arguments, sort_keys=True))
            return ProviderResponse(
                text=None,
                tool_calls=(call,),
                usage=UsageEstimate(
                    input_tokens=input_tokens,
                    output_tokens=out_tokens,
                    usage_source="mock_estimate",
                ),
                latency_ms=latency_ms,
                provider_label="mock",
                model="mock-v1",
            )

        # Normal scripted tool rule: call search_docs once on corpus-related queries.
        lower_q = last_user.lower()
        needs_search = (
            has_search_tool
            and tool_turns == 0
            and any(kw in lower_q for kw in _CORPUS_KEYWORDS)
        )
        if needs_search:
            call = ToolCall(
                id=f"call_{digest.hex()[:12]}_1",
                name="search_docs",
                arguments={"query": last_user[:120]},
            )
            out_tokens = self._estimate_tokens(json.dumps(call.arguments, sort_keys=True))
            return ProviderResponse(
                text=None,
                tool_calls=(call,),
                usage=UsageEstimate(
                    input_tokens=input_tokens,
                    output_tokens=out_tokens,
                    usage_source="mock_estimate",
                ),
                latency_ms=latency_ms,
                provider_label="mock",
                model="mock-v1",
            )

        # Final deterministic answer (incorporating tool output if present).
        tool_outputs = [str(m.get("content", "")) for m in messages if m.get("role") == "tool"]
        if tool_outputs:
            answer = f"Answer based on retrieved evidence: {tool_outputs[-1]}"
        else:
            short_sig = digest.hex()[:8]
            answer = f"Mock answer [{short_sig}] for: {last_user.strip()}"

        output_tokens = self._estimate_tokens(answer)
        return ProviderResponse(
            text=answer,
            tool_calls=(),
            usage=UsageEstimate(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                usage_source="mock_estimate",
            ),
            latency_ms=latency_ms,
            provider_label="mock",
            model="mock-v1",
        )
