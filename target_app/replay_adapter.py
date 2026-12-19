"""Isolated replay execution adapter for target_app (no network, no disk, no prod state).

Implements:
- Pure function `run_case(...)` with all dependencies injected.
- `TargetReplayAdapter` compatible with Person 1's `sentinel/replay/models.py`
  `Adapter` protocol (`mode`, `name`, `version`, `new_context()`, `async execute()`),
  plus `run_batch(ReplayRequest)` with per-case timeout and total time budget.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from client.config_schema import RuntimeConfig
from target_app.agent import AGENT_TOOLS, _model_for_provider
from target_app.cache import ExactMatchCache
from target_app.defaults import DEFAULT_CACHE_MAX_ENTRIES
from target_app.mock_provider import (
    FaultState,
    LLMProvider,
    MockProvider,
    RateLimitError,
    VirtualClock,
)

DEFAULT_CASE_TIMEOUT_SECONDS = 5.0
DEFAULT_MAX_CASES_PER_RUN = 200
DEFAULT_TOTAL_BUDGET_SECONDS = 30.0


def hash_answer(answer: str | None) -> str | None:
    """Return deterministic SHA-256 digest of a normalized answer string."""
    if answer is None:
        return None
    normalized = " ".join(answer.strip().lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ReplayCase:
    """Single sanitized captured input case for isolated replay."""

    case_id: str
    question: str
    recorded_tool_outputs: tuple[dict[str, Any], ...] = ()
    expected_substring: str | None = None
    expected_answer_hash: str | None = None


@dataclass(frozen=True)
class ReplayRequest:
    """Batch replay execution request."""

    cases: tuple[ReplayCase, ...]
    candidate_config: RuntimeConfig
    seed: int = 42
    fault_state: FaultState | None = None
    case_timeout_seconds: float = DEFAULT_CASE_TIMEOUT_SECONDS
    total_budget_seconds: float = DEFAULT_TOTAL_BUDGET_SECONDS
    max_cases_per_run: int = DEFAULT_MAX_CASES_PER_RUN


@dataclass(frozen=True)
class ReplayResult:
    """Deterministic per-case replay measurement and quality signals."""

    case_id: str
    status: Literal["ok", "truncated", "rate_limited", "timeout", "error"]
    task_completed: bool
    latency_ms: float
    tokens_in: int | None
    tokens_out: int | None
    usage_known: bool
    iterations: int
    cache_hit: bool
    answer_hash: str | None
    quality_passed: bool
    error_code: str | None
    provider: str
    model: str
    estimated_cost: float | None
    attempts: int
    fallback_used: bool
    quality_signals: dict[str, Any] = field(default_factory=dict)


class ReplayContext:
    """Isolated per-run in-memory state (fresh cache + fresh virtual clock)."""

    def __init__(
        self,
        *,
        ttl_s: int = 60,
        max_entries: int = DEFAULT_CACHE_MAX_ENTRIES,
        clock: VirtualClock | None = None,
        use_virtual_clock: bool = True,
    ) -> None:
        self.clock: VirtualClock | None = (
            clock if clock is not None else (VirtualClock() if use_virtual_clock else None)
        )
        self.clock_type: Literal["virtual", "monotonic"] = (
            "virtual" if self.clock is not None else "monotonic"
        )
        self.cache = ExactMatchCache(
            ttl_s=ttl_s,
            max_entries=max_entries,
            clock_fn=self.now,
        )
        self._cache_ttl_s = ttl_s

    def now(self) -> float:
        return self.clock.now() if self.clock is not None else time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if self.clock is not None:
            self.clock.sleep(seconds)
        else:
            time.sleep(seconds)

    def ensure_cache_for_config(self, config: RuntimeConfig) -> ExactMatchCache:
        """Ensure the isolated cache respects the candidate config TTL."""
        if self._cache_ttl_s != config.cache.ttl_s:
            self.cache = ExactMatchCache(
                ttl_s=config.cache.ttl_s,
                max_entries=DEFAULT_CACHE_MAX_ENTRIES,
                clock_fn=self.now,
            )
            self._cache_ttl_s = config.cache.ttl_s
        return self.cache


def _lookup_recorded_tool_output(
    recorded: Sequence[dict[str, Any]],
    tool_name: str,
    used_indices: set[int],
) -> tuple[str | None, bool]:
    """Return the next unused recorded tool output matching `tool_name` (never calls real tools).

    If all recorded entries for `tool_name` were already consumed on earlier
    iterations of a loop, reuses the last recorded entry for `tool_name` rather
    than fabricating output or falsely counting a missing fixture.
    """
    last_match: str | None = None
    for idx, entry in enumerate(recorded):
        if entry.get("tool") == tool_name:
            last_match = str(entry.get("output", ""))
            if idx not in used_indices:
                used_indices.add(idx)
                return last_match, True
    if last_match is not None:
        return last_match, True
    return None, False


def _evaluate_quality(
    *,
    status: str,
    answer: str | None,
    answer_digest: str | None,
    tool_miss_count: int,
    expected_substring: str | None,
    expected_answer_hash: str | None,
) -> bool:
    if status != "ok" or answer is None or tool_miss_count > 0:
        return False
    if expected_answer_hash is not None:
        return answer_digest == expected_answer_hash
    if expected_substring is not None:
        return expected_substring.lower() in answer.lower()
    return len(answer.strip()) > 0


def run_case(
    sanitized_input: ReplayCase,
    config: RuntimeConfig,
    tool_outputs: Sequence[dict[str, Any]] | None = None,
    *,
    seed: int = 42,
    context: ReplayContext | None = None,
    provider: LLMProvider | None = None,
    fault_state: FaultState | None = None,
) -> ReplayResult:
    """Execute one sanitized case purely in memory with zero side effects.

    Never accesses network, filesystem, TelemetryClient, ConfigManager, or
    production caches. Tools return ONLY recorded outputs; missing recordings
    produce a structured miss counted in `quality_signals["tool_miss_count"]`.
    """
    ctx = context if context is not None else ReplayContext(ttl_s=config.cache.ttl_s)
    cache = ctx.ensure_cache_for_config(config)
    recorded = (
        tuple(tool_outputs)
        if tool_outputs is not None
        else sanitized_input.recorded_tool_outputs
    )
    resolved_provider: LLMProvider = (
        provider
        if provider is not None
        else MockProvider(
            base_latency_ms=40.0,
            latency_jitter_ms=10.0,
            fault_state=fault_state if fault_state is not None else FaultState(),
            clock=ctx.clock,
            sleep_enabled=(ctx.clock is None),
        )
    )

    started = ctx.now()

    # 1. Exact-match isolated cache check (only when candidate config enables cache).
    if config.cache.enabled:
        cached = cache.get(sanitized_input.question)
        if cached is not None:
            elapsed_ms = max(0.01, round((ctx.now() - started) * 1000.0, 3))
            digest = hash_answer(cached.answer)
            quality_ok = _evaluate_quality(
                status="ok",
                answer=cached.answer,
                answer_digest=digest,
                tool_miss_count=0,
                expected_substring=sanitized_input.expected_substring,
                expected_answer_hash=sanitized_input.expected_answer_hash,
            )
            return ReplayResult(
                case_id=sanitized_input.case_id,
                status="ok",
                task_completed=True,
                latency_ms=elapsed_ms,
                tokens_in=0,
                tokens_out=0,
                usage_known=True,
                iterations=0,
                cache_hit=True,
                answer_hash=digest,
                quality_passed=quality_ok,
                error_code=None,
                provider="mock",
                model="mock-v1",
                estimated_cost=None,
                attempts=1,
                fallback_used=False,
                quality_signals={
                    "tool_miss_count": 0,
                    "truncated": False,
                    "retries_used": 0,
                    "fallback_used": False,
                    "clock_type": ctx.clock_type,
                    "usage_source": "cache_hit",
                },
            )

    # 2. Pure in-memory agent loop using recorded tool outputs only.
    messages: list[dict[str, Any]] = [{"role": "user", "content": sanitized_input.question}]
    used_tool_indices: set[int] = set()
    tool_miss_count = 0
    retries_used = 0
    total_attempts = 0
    iterations = 0
    total_in: int = 0
    total_out: int = 0
    usage_known = True
    usage_source = "mock_estimate"
    answer: str | None = None
    status: Literal["ok", "truncated", "rate_limited", "timeout", "error"] = "ok"
    error_code: str | None = None
    fallback_used = False
    serving_provider = "mock"
    serving_model = "mock-v1"

    while iterations < config.agent.max_iterations:
        if usage_known and (total_in + total_out) >= config.agent.token_budget:
            status = "truncated"
            break

        iterations += 1
        resp = None
        rate_limited = False
        max_attempts = max(1, config.retry.max_attempts)
        backoff_s = max(0.0, config.retry.backoff_ms / 1000.0)

        for attempt in range(1, max_attempts + 1):
            total_attempts += 1
            # On the final allowed iteration, once tool evidence has already been
            # gathered, disable further tool calls so the provider synthesizes a
            # grounded final answer instead of issuing an unanswerable tool call.
            has_tool_evidence = any(m.get("role") == "tool" for m in messages)
            turn_tools = (
                None
                if (iterations == config.agent.max_iterations and has_tool_evidence)
                else AGENT_TOOLS
            )
            try:
                resp = resolved_provider.complete(
                    messages, tools=turn_tools, seed=seed + iterations
                )
                break
            except RateLimitError:
                if attempt < max_attempts:
                    retries_used += 1
                    ctx.sleep(min(5.0, backoff_s * attempt))
                    continue
                if config.provider.fallback is not None:
                    fallback_used = True
                    first_recorded = (
                        str(recorded[0].get("output", ""))
                        if recorded
                        else "No recorded fallback snippet."
                    )
                    answer = f"Fallback retrieval answer: {first_recorded}"
                    status = "ok"
                    serving_provider = config.provider.fallback
                    serving_model = _model_for_provider(serving_provider)
                    break
                rate_limited = True
                status = "rate_limited"
                error_code = "rate_limit"
                break

        if fallback_used or rate_limited or resp is None:
            break

        # Extract token usage honestly; never invent counts if provider omitted usage.
        resp_usage = getattr(resp, "usage", None)
        if (
            resp_usage is None
            or resp_usage.input_tokens is None
            or resp_usage.output_tokens is None
        ):
            usage_known = False
            usage_source = "unknown"
        else:
            total_in += int(resp_usage.input_tokens)
            total_out += int(resp_usage.output_tokens)
            usage_source = getattr(resp_usage, "usage_source", "mock_estimate")

        if usage_known and (total_in + total_out) > config.agent.token_budget:
            status = "truncated"
            answer = resp.text or "Partial answer (token budget reached)."
            break

        if not resp.tool_calls:
            answer = resp.text or ""
            status = "ok"
            break

        for call in resp.tool_calls:
            rec_out, found = _lookup_recorded_tool_output(
                recorded, call.name, used_tool_indices
            )
            if not found:
                tool_miss_count += 1
                rec_out = f"__tool_miss__:{call.name}"
            messages.append({"role": "tool", "name": call.name, "content": rec_out})

    if status == "ok" and answer is None:
        status = "truncated"
        answer = "Partial answer (max_iterations reached)."

    if config.cache.enabled and status == "ok" and not fallback_used and answer is not None:
        cache.put(sanitized_input.question, answer, ())

    elapsed_ms = max(0.01, round((ctx.now() - started) * 1000.0, 3))
    digest = hash_answer(answer)
    quality_ok = _evaluate_quality(
        status=status,
        answer=answer,
        answer_digest=digest,
        tool_miss_count=tool_miss_count,
        expected_substring=sanitized_input.expected_substring,
        expected_answer_hash=sanitized_input.expected_answer_hash,
    )

    return ReplayResult(
        case_id=sanitized_input.case_id,
        status=status,
        task_completed=(status == "ok"),
        latency_ms=elapsed_ms,
        tokens_in=total_in if usage_known else None,
        tokens_out=total_out if usage_known else None,
        usage_known=usage_known,
        iterations=iterations,
        cache_hit=False,
        answer_hash=digest,
        quality_passed=quality_ok,
        error_code=error_code,
        provider=serving_provider,
        model=serving_model,
        estimated_cost=None,
        attempts=1 + retries_used,
        fallback_used=fallback_used,
        quality_signals={
            "tool_miss_count": tool_miss_count,
            "truncated": status == "truncated",
            "retries_used": retries_used,
            "fallback_used": fallback_used,
            "clock_type": ctx.clock_type,
            "usage_source": usage_source,
        },
    )


class TargetReplayAdapter:
    """Replay adapter matching Person 1's `sentinel/replay/models.py` Adapter protocol."""

    mode: Literal["mock", "real"] = "mock"
    name: str = "target-rag-agent"
    version: str = "1"

    def __init__(
        self,
        *,
        use_virtual_clock: bool = True,
        provider_factory: Any = None,
    ) -> None:
        self._use_virtual_clock = use_virtual_clock
        self._provider_factory = provider_factory

    def new_context(self) -> ReplayContext:
        """Create a fresh, isolated replay context for a baseline or candidate run."""
        return ReplayContext(use_virtual_clock=self._use_virtual_clock)

    async def execute(
        self,
        case: ReplayCase,
        config: RuntimeConfig,
        fixtures: dict[str, Any],
        context: ReplayContext,
    ) -> ReplayResult:
        """Execute a single replay case asynchronously with cooperative timeout support."""
        seed = int(fixtures.get("seed", 42))
        fault_state = fixtures.get("fault_state")
        recorded = fixtures.get("recorded_tool_outputs", case.recorded_tool_outputs)
        provider = (
            self._provider_factory(context, fault_state)
            if self._provider_factory is not None
            else None
        )
        return run_case(
            case,
            config,
            recorded,
            seed=seed,
            context=context,
            provider=provider,
            fault_state=fault_state,
        )

    async def run_batch_async(self, request: ReplayRequest) -> list[ReplayResult]:
        """Execute an ordered batch of cases with per-case and total time budgets."""
        if len(request.cases) > request.max_cases_per_run:
            raise ValueError(
                f"Batch size {len(request.cases)} exceeds max_cases_per_run "
                f"({request.max_cases_per_run})"
            )

        context = self.new_context()
        # Reuse one MockProvider per isolated context so rate-limit windows track across the run.
        provider = (
            self._provider_factory(context, request.fault_state)
            if self._provider_factory is not None
            else MockProvider(
                base_latency_ms=40.0,
                latency_jitter_ms=10.0,
                fault_state=request.fault_state if request.fault_state is not None else FaultState(),
                clock=context.clock,
                sleep_enabled=(context.clock is None),
            )
        )

        results: list[ReplayResult] = []
        deadline = time.monotonic() + max(0.01, request.total_budget_seconds)

        for idx, case in enumerate(request.cases):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                results.append(self._timeout_result(case, context.clock_type))
                continue

            case_budget = min(remaining, max(0.001, request.case_timeout_seconds))
            try:
                res = await asyncio.wait_for(
                    asyncio.to_thread(
                        run_case,
                        case,
                        request.candidate_config,
                        case.recorded_tool_outputs,
                        seed=request.seed + idx,
                        context=context,
                        provider=provider,
                        fault_state=request.fault_state,
                    ),
                    timeout=case_budget,
                )
                results.append(res)
            except TimeoutError:
                results.append(self._timeout_result(case, context.clock_type))

        return results

    def run_batch(self, request: ReplayRequest) -> list[ReplayResult]:
        """Synchronous convenience wrapper around run_batch_async()."""
        return asyncio.run(self.run_batch_async(request))

    @staticmethod
    def _timeout_result(case: ReplayCase, clock_type: str) -> ReplayResult:
        return ReplayResult(
            case_id=case.case_id,
            status="timeout",
            task_completed=False,
            latency_ms=0.0,
            tokens_in=None,
            tokens_out=None,
            usage_known=False,
            iterations=0,
            cache_hit=False,
            answer_hash=None,
            quality_passed=False,
            error_code="timeout",
            provider="mock",
            model="mock-v1",
            estimated_cost=None,
            attempts=1,
            fallback_used=False,
            quality_signals={
                "tool_miss_count": 0,
                "truncated": False,
                "retries_used": 0,
                "fallback_used": False,
                "clock_type": clock_type,
                "usage_source": "unknown",
            },
        )
