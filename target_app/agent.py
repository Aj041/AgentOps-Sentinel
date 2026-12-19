"""Config-driven RAG and tool-calling agent for target_app."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

from client.config_manager import ConfigStatus
from client.config_schema import RuntimeConfig
from client.telemetry import TelemetryClient, hash_prompt
from target_app.cache import ExactMatchCache
from target_app.corpus import SyntheticCorpus
from target_app.defaults import DEFAULT_CACHE_MAX_ENTRIES, DEFAULT_TOP_K
from target_app.mock_provider import (
    FaultState,
    LLMProvider,
    MockProvider,
    RateLimitError,
    VirtualClock,
)

logger = logging.getLogger("sentinel.target_app.agent")

AGENT_TOOLS: tuple[dict[str, str], ...] = (
    {"name": "search_docs", "description": "Search the synthetic policy corpus"},
    {"name": "lookup_fact", "description": "Look up a pinned synthetic fact by key"},
    {"name": "word_count", "description": "Count words in a text string"},
)


class ConfigProviderProtocol(Protocol):
    """Minimal subset of ConfigManager required by TargetAgent."""

    def current(self) -> RuntimeConfig: ...

    def status(self) -> ConfigStatus: ...

    def on_config_change(self, callback: Any) -> None: ...


@dataclass(frozen=True)
class AskResult:
    """Result returned by TargetAgent.ask()."""

    request_id: str
    answer: str
    sources: tuple[str, ...]
    config_version: int
    cache_hit: bool
    iterations: int
    latency_ms: float
    status: str  # "ok" | "truncated" | "rate_limited"
    tokens_in: int
    tokens_out: int
    recorded_tool_outputs: tuple[dict[str, Any], ...]
    fallback_used: bool = False


class TargetAgent:
    """RAG + tool-calling agent driven live by Sentinel RuntimeConfig."""

    def __init__(
        self,
        *,
        config_manager: ConfigProviderProtocol,
        telemetry_client: TelemetryClient | None = None,
        provider: LLMProvider | None = None,
        corpus: SyntheticCorpus | None = None,
        top_k: int = DEFAULT_TOP_K,
        cache_max_entries: int = DEFAULT_CACHE_MAX_ENTRIES,
        clock: VirtualClock | None = None,
    ) -> None:
        self._config_manager = config_manager
        self._telemetry = telemetry_client
        self._clock = clock
        self._provider: LLMProvider = (
            provider if provider is not None else MockProvider(clock=clock)
        )
        self._corpus = corpus if corpus is not None else SyntheticCorpus()
        self._top_k = max(1, int(top_k))
        self._cache_max_entries = max(1, int(cache_max_entries))

        self._cache_lock = threading.RLock()
        initial_cfg = self._config_manager.current()
        self._cache = self._build_cache(initial_cfg)
        self._config_manager.on_config_change(self._on_config_change)

    def _clock_now(self) -> float:
        return self._clock.now() if self._clock is not None else time.monotonic()

    def _sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if self._clock is not None:
            self._clock.sleep(seconds)
        else:
            time.sleep(seconds)

    def _build_cache(self, cfg: RuntimeConfig) -> ExactMatchCache:
        return ExactMatchCache(
            ttl_s=cfg.cache.ttl_s,
            max_entries=self._cache_max_entries,
            clock_fn=self._clock_now,
        )

    def _on_config_change(self, new_cfg: RuntimeConfig) -> None:
        """Atomically swap the cache when Sentinel pushes a newer config version."""
        rebuilt = self._build_cache(new_cfg)
        with self._cache_lock:
            self._cache = rebuilt
        logger.info(
            "Rebuilt target_app cache for config_version=%d (enabled=%s, ttl_s=%d)",
            new_cfg.version,
            new_cfg.cache.enabled,
            new_cfg.cache.ttl_s,
        )

    def cache_stats(self) -> dict[str, Any]:
        with self._cache_lock:
            return self._cache.stats()

    def fault_state(self) -> dict[str, Any]:
        fs = getattr(self._provider, "fault_state", None)
        if isinstance(fs, FaultState):
            return {
                "slow_mode": fs.slow_mode,
                "loop_mode": fs.loop_mode,
                "rate_limit_mode": fs.rate_limit_mode,
            }
        return {}

    def state_snapshot(self) -> dict[str, Any]:
        """Return safe diagnostic state for GET /state (zero secrets)."""
        cfg = self._config_manager.current()
        return {
            "config_version": cfg.version,
            "client_status": self._config_manager.status().to_dict(),
            "cache_stats": self.cache_stats(),
            "fault_state": self.fault_state(),
        }

    def ask(
        self,
        question: str,
        *,
        request_id: str | None = None,
        seed: int = 0,
    ) -> AskResult:
        """Answer a question using the active Sentinel RuntimeConfig snapshot."""
        req_id = request_id or str(uuid.uuid4())
        # Snapshot active config & cache at request start so in-flight calls stay consistent.
        cfg = self._config_manager.current()
        with self._cache_lock:
            cache = self._cache

        started = self._clock_now()
        prompt_digest = hash_prompt(question)

        if cfg.cache.enabled:
            cached = cache.get(question)
            if cached is not None:
                elapsed_ms = max(0.01, round((self._clock_now() - started) * 1000.0, 3))
                self._emit_event(
                    request_id=req_id,
                    config_version=cfg.version,
                    latency_ms=elapsed_ms,
                    tokens_in=0,
                    tokens_out=0,
                    iterations=0,
                    cache_hit=True,
                    provider="mock",
                    model="mock-v1",
                    status="ok",
                    error_category=None,
                    prompt_hash=prompt_digest,
                    task_completed=True,
                )
                logger.info(
                    "request_id=%s config_version=%d status=ok cache_hit=True "
                    "iterations=0 question_len=%d answer_len=%d latency_ms=%.2f",
                    req_id,
                    cfg.version,
                    len(question),
                    len(cached.answer),
                    elapsed_ms,
                )
                return AskResult(
                    request_id=req_id,
                    answer=cached.answer,
                    sources=cached.sources,
                    config_version=cfg.version,
                    cache_hit=True,
                    iterations=0,
                    latency_ms=elapsed_ms,
                    status="ok",
                    tokens_in=0,
                    tokens_out=0,
                    recorded_tool_outputs=(),
                )

        messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
        sources: list[str] = []
        recorded_tools: list[dict[str, Any]] = []
        total_in = 0
        total_out = 0
        iterations = 0
        answer: str | None = None
        status = "ok"
        error_category: str | None = None
        fallback_used = False
        serving_provider = "mock"
        serving_model = "mock-v1"

        while iterations < cfg.agent.max_iterations:
            if (total_in + total_out) >= cfg.agent.token_budget:
                status = "truncated"
                break

            iterations += 1
            resp, rate_limited, used_fallback = self._call_provider_with_retry(
                messages=messages,
                cfg=cfg,
                seed=seed + iterations,
                request_id=req_id,
                prompt_hash=prompt_digest,
            )
            if used_fallback:
                fallback_used = True
                hits = self._corpus.search_docs(question, top_k=self._top_k)
                sources = [h.doc_id for h in hits]
                combined = (
                    " | ".join(f"[{h.doc_id}] {h.snippet}" for h in hits)
                    if hits
                    else "No matching corpus document."
                )
                answer = f"Fallback retrieval answer: {combined}"
                status = "ok"
                serving_provider = cfg.provider.fallback or "mock"
                serving_model = _model_for_provider(serving_provider)
                break

            if rate_limited or resp is None:
                status = "rate_limited"
                error_category = "rate_limit"
                answer = "Provider rate limit exceeded; retries exhausted."
                break

            total_in += resp.usage.input_tokens
            total_out += resp.usage.output_tokens
            self._emit_event(
                request_id=req_id,
                config_version=cfg.version,
                latency_ms=resp.latency_ms,
                tokens_in=resp.usage.input_tokens,
                tokens_out=resp.usage.output_tokens,
                iterations=iterations,
                cache_hit=False,
                provider=resp.provider_label,
                model=resp.model,
                status="ok",
                error_category=None,
                prompt_hash=prompt_digest,
                task_completed=False if resp.tool_calls else True,
            )

            if (total_in + total_out) > cfg.agent.token_budget:
                status = "truncated"
                answer = resp.text or self._partial_answer(question, sources)
                break

            if not resp.tool_calls:
                answer = resp.text or ""
                status = "ok"
                break

            for call in resp.tool_calls:
                tool_started = self._clock_now()
                tool_output, hit_ids = self._execute_tool(call.name, call.arguments)
                tool_ms = round((self._clock_now() - tool_started) * 1000.0, 3)
                for hid in hit_ids:
                    if hid not in sources:
                        sources.append(hid)
                recorded_tools.append(
                    {
                        "tool": call.name,
                        "arguments": dict(call.arguments),
                        "output": tool_output,
                    }
                )
                messages.append({"role": "tool", "name": call.name, "content": tool_output})
                self._emit_event(
                    request_id=req_id,
                    config_version=cfg.version,
                    latency_ms=tool_ms,
                    tokens_in=0,
                    tokens_out=0,
                    iterations=iterations,
                    cache_hit=False,
                    provider="mock",
                    model="mock-v1",
                    status="ok",
                    error_category=None,
                    prompt_hash=prompt_digest,
                    task_completed=False,
                )

        if answer is None:
            status = "truncated"
            answer = self._partial_answer(question, sources)

        if cfg.cache.enabled and status == "ok" and not fallback_used:
            cache.put(question, answer, tuple(sources))

        elapsed_ms = max(0.01, round((self._clock_now() - started) * 1000.0, 3))
        wire_status = "error" if status == "rate_limited" else "ok"
        task_completed = status == "ok"

        self._emit_event(
            request_id=req_id,
            config_version=cfg.version,
            latency_ms=elapsed_ms,
            tokens_in=total_in,
            tokens_out=total_out,
            iterations=iterations,
            cache_hit=False,
            provider=serving_provider,
            model=serving_model,
            status=wire_status,
            error_category=error_category if wire_status == "error" else None,
            prompt_hash=prompt_digest,
            task_completed=task_completed,
        )

        # Never log raw question or answer at INFO level (ids and sizes only).
        logger.info(
            "request_id=%s config_version=%d status=%s cache_hit=False "
            "iterations=%d question_len=%d answer_len=%d latency_ms=%.2f",
            req_id,
            cfg.version,
            status,
            iterations,
            len(question),
            len(answer),
            elapsed_ms,
        )

        return AskResult(
            request_id=req_id,
            answer=answer,
            sources=tuple(sources),
            config_version=cfg.version,
            cache_hit=False,
            iterations=iterations,
            latency_ms=elapsed_ms,
            status=status,
            tokens_in=total_in,
            tokens_out=total_out,
            recorded_tool_outputs=tuple(recorded_tools),
            fallback_used=fallback_used,
        )

    def _call_provider_with_retry(
        self,
        *,
        messages: list[dict[str, Any]],
        cfg: RuntimeConfig,
        seed: int,
        request_id: str,
        prompt_hash: str,
    ) -> tuple[Any | None, bool, bool]:
        max_attempts = max(1, cfg.retry.max_attempts)
        backoff_s = max(0.0, cfg.retry.backoff_ms / 1000.0)
        for attempt in range(1, max_attempts + 1):
            try:
                resp = self._provider.complete(messages, tools=AGENT_TOOLS, seed=seed)
                return resp, False, False
            except RateLimitError:
                if attempt < max_attempts:
                    self._sleep(min(5.0, backoff_s * attempt))
                    continue
                if cfg.provider.fallback is not None:
                    return None, False, True
                return None, True, False
        return None, True, False

    def _execute_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> tuple[str, list[str]]:
        if name == "search_docs":
            query = str(arguments.get("query", ""))
            hits = self._corpus.search_docs(query, top_k=self._top_k)
            if not hits:
                return "No matching documents found.", []
            combined = " | ".join(f"[{h.doc_id}] {h.snippet}" for h in hits)
            return combined, [h.doc_id for h in hits]
        if name == "lookup_fact":
            key = str(arguments.get("key", ""))
            return self._corpus.lookup_fact(key), []
        if name == "word_count":
            text = str(arguments.get("text", ""))
            return str(self._corpus.word_count(text)), []
        return f"unknown_tool:{name}", []

    def _partial_answer(self, question: str, sources: list[str]) -> str:
        hits = self._corpus.search_docs(question, top_k=1)
        if hits:
            if hits[0].doc_id not in sources:
                sources.append(hits[0].doc_id)
            return f"Partial answer (limit reached): {hits[0].snippet}"
        return "Partial answer (limit reached): no additional evidence retrieved."

    def _emit_event(
        self,
        *,
        request_id: str,
        config_version: int,
        latency_ms: float,
        tokens_in: int,
        tokens_out: int,
        iterations: int,
        cache_hit: bool,
        provider: str,
        model: str,
        status: str,
        error_category: str | None,
        prompt_hash: str,
        task_completed: bool,
    ) -> None:
        if self._telemetry is None:
            return
        event = self._telemetry.build_event_from_span(
            request_id=request_id,
            latency_ms=latency_ms,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            iterations=iterations,
            cache_hit=cache_hit,
            provider=provider,
            model=model,
            status=status,
            error_category=error_category,
            prompt_hash=prompt_hash,
            task_completed=task_completed,
            config_version=config_version,
        )
        self._telemetry.emit(event)


def _model_for_provider(provider: str) -> str:
    mapping = {
        "mock": "mock-v1",
        "openai": "gpt-4o-mini",
        "anthropic": "claude-3-5-haiku",
    }
    return mapping.get(provider, "mock-v1")
