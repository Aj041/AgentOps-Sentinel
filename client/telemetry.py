"""Non-blocking, bounded, reliable Sentinel telemetry client.

Aligned with docs/API_CONTRACTS.md (v1):
- Delivers individual events to POST {sentinel_url}/api/v1/apps/{app_id}/telemetry
  in bounded background batches while preserving event_id across retries.
- Treats HTTP 200/201 and HTTP 409 {"detail": "duplicate_event"} as delivered.
- Omits `data_source` from wire payloads by default because v1 rejects unknown
  body fields; mock vs. real is derived from `provider`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import threading
import uuid
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

from client.config_manager import ConfigManager

logger = logging.getLogger("sentinel.client.telemetry")

HttpPostFn = Callable[[str, dict[str, str], str, float], tuple[int, str]]

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"',;]+", re.IGNORECASE)
_KEY_PREFIX_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,})\b"
)
_KV_SECRET_RE = re.compile(
    r"((?:api[_-]?key|token|secret|password|authorization)\s*[:=]\s*)([^\s\"',;}]+)",
    re.IGNORECASE,
)

_NON_RETRYABLE_STATUSES = frozenset({400, 401, 403, 422})


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def hash_prompt(prompt: str) -> str:
    """Return the 64-character lowercase SHA-256 hex digest of a prompt."""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def redact_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Redact emails, Bearer tokens, key-like strings, and explicit secrets."""
    redacted = _BEARER_RE.sub(r"\1[REDACTED]", text)
    redacted = _EMAIL_RE.sub("[REDACTED_EMAIL]", redacted)
    redacted = _KEY_PREFIX_RE.sub("[REDACTED_KEY]", redacted)
    redacted = _KV_SECRET_RE.sub(r"\1[REDACTED]", redacted)
    for secret in extra_secrets:
        if secret:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def _redact_value(value: Any, extra_secrets: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        return redact_text(value, extra_secrets)
    if isinstance(value, list):
        return [_redact_value(item, extra_secrets) for item in value]
    if isinstance(value, dict):
        return {
            redact_text(str(k), extra_secrets): _redact_value(v, extra_secrets)
            for k, v in value.items()
        }
    return value


def sanitize_replay_input(
    request_input: Any,
    recorded_tool_outputs: Any = None,
    *,
    max_bytes: int = 4096,
    extra_secrets: Iterable[str] = (),
) -> dict[str, Any]:
    """Return a client-side redacted and size-capped replay capture payload."""
    secrets_tuple = tuple(s for s in extra_secrets if s)
    sanitized: dict[str, Any] = {
        "request_input": _redact_value(request_input, secrets_tuple),
        "recorded_tool_outputs": _redact_value(recorded_tool_outputs, secrets_tuple),
        "truncated": False,
    }
    encoded = json.dumps(sanitized, separators=(",", ":"), default=str).encode("utf-8")
    if len(encoded) <= max_bytes:
        return sanitized

    # Truncate stringified representation deterministically so it never exceeds max_bytes.
    budget = max(64, max_bytes - 128)
    raw_req = redact_text(
        json.dumps(sanitized["request_input"], default=str), secrets_tuple
    )
    raw_tools = redact_text(
        json.dumps(sanitized["recorded_tool_outputs"], default=str), secrets_tuple
    )
    half = max(32, budget // 2)
    return {
        "request_input": raw_req[:half],
        "recorded_tool_outputs": raw_tools[:half],
        "truncated": True,
    }


def _default_http_post(
    url: str, headers: dict[str, str], body: str, timeout_seconds: float
) -> tuple[int, str]:
    """Perform an HTTP POST using stdlib urllib without raising on HTTP error status."""
    req = urllib_request.Request(
        url=url,
        data=body.encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib_request.urlopen(req, timeout=timeout_seconds) as resp:
            resp_body = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), resp_body
    except urllib_error.HTTPError as exc:
        resp_body = exc.read().decode("utf-8", errors="replace")
        return int(exc.code), resp_body


@dataclass(frozen=True)
class TelemetryEvent:
    """Structured telemetry event aligned with docs/API_CONTRACTS.md (v1)."""

    event_id: str
    app_id: str
    request_id: str
    timestamp: str
    config_version: int
    latency_ms: float
    tokens_in: int | None
    tokens_out: int | None
    iterations: int
    cache_hit: bool
    provider: str
    model: str
    status: str
    error_category: str | None
    prompt_hash: str
    task_completed: bool
    estimated_cost: float | None = None
    pricing_assumptions: dict[str, float] | None = None
    replay_case_id: str | None = None
    data_source: str = "mock"
    sanitized_replay_capture: dict[str, Any] | None = None

    def to_wire_dict(self, *, include_data_source: bool = False) -> dict[str, Any]:
        """Serialize to the strict v1 POST /api/v1/apps/{app_id}/telemetry schema.

        Does not fabricate token counts (preserves None if unknown) and omits
        local-only fields (`data_source`, `sanitized_replay_capture`) by default
        so strict v1 validation never rejects unknown fields.
        """
        payload: dict[str, Any] = {
            "event_id": self.event_id,
            "app_id": self.app_id,
            "request_id": self.request_id,
            "timestamp": self.timestamp,
            "config_version": self.config_version,
            "latency_ms": self.latency_ms,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
            "iterations": self.iterations,
            "cache_hit": self.cache_hit,
            "provider": self.provider,
            "model": self.model,
            "status": self.status,
            "error_category": self.error_category,
            "prompt_hash": self.prompt_hash,
            "task_completed": self.task_completed,
            "estimated_cost": self.estimated_cost,
            "pricing_assumptions": self.pricing_assumptions,
            "replay_case_id": self.replay_case_id,
        }
        if include_data_source:
            payload["data_source"] = self.data_source
        return payload


@dataclass(frozen=True)
class TelemetryStatus:
    """Delivery counters and queue health exposed by TelemetryClient.status()."""

    sent: int
    dropped: int
    retried: int
    rejected: int
    spooled: int
    queue_depth: int
    last_error: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "sent": self.sent,
            "dropped": self.dropped,
            "retried": self.retried,
            "rejected": self.rejected,
            "spooled": self.spooled,
            "queue_depth": self.queue_depth,
            "last_error": self.last_error,
        }


class TelemetryClient:
    """Non-blocking, bounded telemetry buffer and background delivery worker."""

    def __init__(
        self,
        *,
        sentinel_url: str | None = None,
        app_id: str | None = None,
        app_token: str | None = None,
        config_manager: ConfigManager | None = None,
        data_source: str | None = None,
        max_batch_size: int = 25,
        max_payload_bytes: int = 32768,
        flush_interval_seconds: float | None = None,
        queue_max_events: int | None = None,
        spool_path: str | Path | None = None,
        spool_max_events: int = 500,
        http_timeout_seconds: float = 5.0,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.25,
        max_backoff_seconds: float = 10.0,
        http_post: HttpPostFn | None = None,
        jitter_fn: Callable[[float, float], float] = random.uniform,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._sentinel_url = (
            sentinel_url if sentinel_url is not None else os.getenv("SENTINEL_URL", "")
        ).rstrip("/")
        self._app_id = (
            app_id if app_id is not None else os.getenv("SENTINEL_APP_ID", "")
        ).strip()
        self._app_token = (
            app_token if app_token is not None else os.getenv("SENTINEL_APP_TOKEN", "")
        ).strip()
        self._config_manager = config_manager
        self._data_source = data_source

        if max_batch_size <= 0:
            raise ValueError("max_batch_size must be positive")
        self._max_batch_size = max_batch_size
        self._max_payload_bytes = max(512, int(max_payload_bytes))

        default_flush = float(os.getenv("SENTINEL_FLUSH_INTERVAL_SECONDS", "2.0"))
        self._flush_interval = (
            float(flush_interval_seconds)
            if flush_interval_seconds is not None
            else default_flush
        )
        default_queue = int(os.getenv("SENTINEL_QUEUE_MAX_EVENTS", "500"))
        self._queue_max = (
            int(queue_max_events) if queue_max_events is not None else default_queue
        )
        if self._queue_max <= 0:
            raise ValueError("queue_max_events must be positive")

        env_spool = os.getenv("SENTINEL_SPOOL_PATH", "").strip()
        resolved_spool = spool_path if spool_path is not None else (env_spool or None)
        self._spool_path: Path | None = Path(resolved_spool) if resolved_spool else None
        self._spool_max_events = max(1, int(spool_max_events))

        self._http_timeout = float(http_timeout_seconds)
        self._max_retries = max(0, int(max_retries))
        self._base_backoff = float(base_backoff_seconds)
        self._max_backoff = float(max_backoff_seconds)
        self._http_post: HttpPostFn = http_post or _default_http_post
        self._jitter_fn = jitter_fn
        self._sleep_fn = sleep_fn

        self._lock = threading.RLock()
        self._queue: deque[TelemetryEvent] = deque()
        self._wake_event = threading.Event()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._sent = 0
        self._dropped = 0
        self._retried = 0
        self._rejected = 0
        self._spooled = 0
        self._last_error: str | None = None

    @property
    def telemetry_url(self) -> str:
        """Full URL for the v1 single-event telemetry ingestion endpoint."""
        return f"{self._sentinel_url}/api/v1/apps/{self._app_id}/telemetry"

    def submit_verification_evidence(
        self,
        event_id: str,
        *,
        traffic_origin: str,
        quality_passed: bool,
    ) -> tuple[int, str]:
        """Attach Phase 5A verification evidence to an already-ingested event.

        POST /api/v1/apps/{app_id}/telemetry/{event_id}/verification-evidence
        """
        if traffic_origin not in ("production", "demo", "replay"):
            raise ValueError(
                "traffic_origin must be one of 'production', 'demo', 'replay'"
            )
        if not isinstance(quality_passed, bool):
            raise TypeError("quality_passed must be a boolean")

        url = (
            f"{self._sentinel_url}/api/v1/apps/{self._app_id}"
            f"/telemetry/{event_id}/verification-evidence"
        )
        headers = {
            "Authorization": f"Bearer {self._app_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        body = json.dumps(
            {"traffic_origin": traffic_origin, "quality_passed": quality_passed},
            separators=(",", ":"),
        )
        try:
            status_code, resp_body = self._http_post(
                url, headers, body, self._http_timeout
            )
        except Exception as exc:
            safe_err = redact_text(
                f"{type(exc).__name__}: {exc}", (self._app_token,)
            )
            self._record_error(f"verification evidence network error: {safe_err}")
            return 0, safe_err

        if status_code not in (200, 201):
            safe_body = redact_text(resp_body[:160], (self._app_token,))
            self._record_error(
                f"verification evidence HTTP {status_code}: {safe_body}"
            )
        return status_code, redact_text(resp_body, (self._app_token,))

    def build_event_from_span(
        self,
        *,
        request_id: str | None = None,
        latency_ms: float,
        tokens_in: int | None,
        tokens_out: int | None,
        iterations: int,
        cache_hit: bool,
        provider: str,
        model: str,
        status: str,
        error_category: str | None = None,
        prompt_text: str | None = None,
        prompt_hash: str | None = None,
        task_completed: bool | None = None,
        estimated_cost: float | None = None,
        pricing_assumptions: dict[str, float] | None = None,
        replay_case_id: str | None = None,
        capture_replay: bool = False,
        request_input: Any = None,
        recorded_tool_outputs: Any = None,
        config_version: int | None = None,
        event_id: str | None = None,
        timestamp: str | None = None,
    ) -> TelemetryEvent:
        """Build a contract-aligned TelemetryEvent from an application request span."""
        if prompt_hash is None:
            if prompt_text is None:
                raise ValueError("Either prompt_text or prompt_hash must be provided")
            resolved_hash = hash_prompt(prompt_text)
        else:
            resolved_hash = prompt_hash

        if config_version is None:
            if self._config_manager is not None:
                config_version = self._config_manager.current().version
            else:
                config_version = 1

        if task_completed is None:
            resolved_completed = status == "ok"
        else:
            resolved_completed = False if status == "error" else task_completed

        resolved_source = self._data_source or ("mock" if provider == "mock" else "real")

        sanitized_capture: dict[str, Any] | None = None
        if capture_replay:
            sanitized_capture = sanitize_replay_input(
                request_input,
                recorded_tool_outputs,
                max_bytes=min(4096, self._max_payload_bytes),
                extra_secrets=(self._app_token,),
            )

        return TelemetryEvent(
            event_id=event_id or str(uuid.uuid4()),
            app_id=self._app_id,
            request_id=request_id or str(uuid.uuid4()),
            timestamp=timestamp or _utc_now_iso(),
            config_version=config_version,
            latency_ms=round(float(latency_ms), 3),
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            iterations=int(iterations),
            cache_hit=bool(cache_hit),
            provider=provider,
            model=model,
            status=status,
            error_category=None if status == "ok" else error_category,
            prompt_hash=resolved_hash,
            task_completed=resolved_completed,
            estimated_cost=estimated_cost,
            pricing_assumptions=pricing_assumptions,
            replay_case_id=replay_case_id,
            data_source=resolved_source,
            sanitized_replay_capture=sanitized_capture,
        )

    def emit(self, event: TelemetryEvent | dict[str, Any]) -> str:
        """Enqueue a telemetry event without blocking on network I/O.

        Returns the stamped event_id. When the queue is full, drops the oldest
        non-error event first (or oldest overall if all queued events are errors).
        """
        normalized = self._normalize_event(event)
        should_wake = False
        with self._lock:
            if len(self._queue) >= self._queue_max:
                self._drop_one_locked()
            self._queue.append(normalized)
            if len(self._queue) >= self._max_batch_size:
                should_wake = True

        if should_wake:
            self._wake_event.set()
        return normalized.event_id

    def status(self) -> TelemetryStatus:
        """Return delivery counters, queue depth, and last redacted error."""
        with self._lock:
            return TelemetryStatus(
                sent=self._sent,
                dropped=self._dropped,
                retried=self._retried,
                rejected=self._rejected,
                spooled=self._spooled,
                queue_depth=len(self._queue),
                last_error=self._last_error,
            )

    def start(self) -> None:
        """Start the background telemetry sender thread (idempotent)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._thread = threading.Thread(
                target=self._sender_loop,
                name="sentinel-telemetry-sender",
                daemon=True,
            )
            self._thread.start()

    def stop(self, *, flush: bool = False, timeout: float = 5.0) -> None:
        """Stop the background sender thread, optionally flushing queued events first."""
        if flush:
            self.flush_once()
        self._stop_event.set()
        self._wake_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def flush_once(self) -> int:
        """Drain up to one bounded batch (including any spooled events) and deliver it.

        Returns the number of events successfully delivered in this flush.
        """
        self._reload_spool_into_queue()
        batch: list[TelemetryEvent] = []
        with self._lock:
            while self._queue and len(batch) < self._max_batch_size:
                batch.append(self._queue.popleft())

        delivered = 0
        for event in batch:
            if self._deliver_event_with_retries(event):
                delivered += 1
        return delivered

    def _sender_loop(self) -> None:
        while not self._stop_event.is_set():
            self._wake_event.wait(timeout=self._flush_interval)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            while not self._stop_event.is_set():
                with self._lock:
                    has_work = bool(self._queue) or self._has_spool_data()
                if not has_work:
                    break
                self.flush_once()
                # Yield after one batch if queue is smaller than batch size.
                with self._lock:
                    if len(self._queue) < self._max_batch_size:
                        break

    def _normalize_event(self, event: TelemetryEvent | dict[str, Any]) -> TelemetryEvent:
        if isinstance(event, TelemetryEvent):
            return event
        if not isinstance(event, dict):
            raise TypeError("event must be a TelemetryEvent or dict")

        cfg_ver = event.get("config_version")
        if cfg_ver is None:
            cfg_ver = (
                self._config_manager.current().version
                if self._config_manager is not None
                else 1
            )
        provider = str(event.get("provider", "mock"))
        status = str(event.get("status", "ok"))
        return TelemetryEvent(
            event_id=str(event.get("event_id") or uuid.uuid4()),
            app_id=str(event.get("app_id") or self._app_id),
            request_id=str(event.get("request_id") or uuid.uuid4()),
            timestamp=str(event.get("timestamp") or _utc_now_iso()),
            config_version=int(cfg_ver),
            latency_ms=float(event.get("latency_ms", 0.0)),
            tokens_in=event.get("tokens_in"),
            tokens_out=event.get("tokens_out"),
            iterations=int(event.get("iterations", 1)),
            cache_hit=bool(event.get("cache_hit", False)),
            provider=provider,
            model=str(event.get("model", "mock-v1")),
            status=status,
            error_category=None if status == "ok" else event.get("error_category"),
            prompt_hash=str(event.get("prompt_hash") or hash_prompt("")),
            task_completed=False if status == "error" else bool(event.get("task_completed", True)),
            estimated_cost=event.get("estimated_cost"),
            pricing_assumptions=event.get("pricing_assumptions"),
            replay_case_id=event.get("replay_case_id"),
            data_source=str(
                event.get("data_source")
                or self._data_source
                or ("mock" if provider == "mock" else "real")
            ),
            sanitized_replay_capture=event.get("sanitized_replay_capture"),
        )

    def _drop_one_locked(self) -> None:
        # Drop the oldest non-error event first; fall back to oldest overall.
        for idx, queued in enumerate(self._queue):
            if queued.status != "error":
                del self._queue[idx]
                self._dropped += 1
                return
        if self._queue:
            self._queue.popleft()
            self._dropped += 1

    def _deliver_event_with_retries(self, event: TelemetryEvent) -> bool:
        body = json.dumps(event.to_wire_dict(), separators=(",", ":"))
        if len(body.encode("utf-8")) > self._max_payload_bytes:
            self._record_rejected(
                f"telemetry payload exceeds max_payload_bytes ({self._max_payload_bytes})"
            )
            return False

        if not self._sentinel_url or not self._app_id or not self._app_token:
            self._record_error("Sentinel telemetry URL, app_id, or app_token is missing")
            self._spool_or_drop(event)
            return False

        headers = {
            "Authorization": f"Bearer {self._app_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        attempt = 0
        while True:
            try:
                status_code, resp_body = self._http_post(
                    self.telemetry_url, headers, body, self._http_timeout
                )
            except Exception as exc:
                safe_err = redact_text(
                    f"{type(exc).__name__}: {exc}", (self._app_token,)
                )
                if attempt < self._max_retries:
                    attempt += 1
                    self._record_retry(f"telemetry network error: {safe_err}", attempt)
                    continue
                self._record_error(f"telemetry delivery failed after retries: {safe_err}")
                self._spool_or_drop(event)
                return False

            if status_code in (200, 201):
                with self._lock:
                    self._sent += 1
                return True

            if status_code == 409:
                detail = _extract_error_detail(resp_body)
                if detail == "duplicate_event":
                    with self._lock:
                        self._sent += 1
                    return True
                safe_detail = redact_text(detail or resp_body[:160], (self._app_token,))
                self._record_rejected(f"telemetry HTTP 409 ({safe_detail})")
                return False

            if status_code in _NON_RETRYABLE_STATUSES:
                safe_body = redact_text(resp_body[:160], (self._app_token,))
                self._record_rejected(f"telemetry HTTP {status_code}: {safe_body}")
                return False

            # Retryable: 429 or 5xx (or other unexpected transient status).
            safe_body = redact_text(resp_body[:160], (self._app_token,))
            if attempt < self._max_retries:
                attempt += 1
                self._record_retry(
                    f"telemetry HTTP {status_code}: {safe_body}", attempt
                )
                continue

            self._record_error(
                f"telemetry HTTP {status_code} after retries: {safe_body}"
            )
            self._spool_or_drop(event)
            return False

    def _record_retry(self, message: str, attempt: int) -> None:
        safe = redact_text(message, (self._app_token,))
        with self._lock:
            self._retried += 1
            self._last_error = safe
        logger.warning("Retrying telemetry (attempt %d): %s", attempt, safe)
        delay = min(self._max_backoff, self._base_backoff * (2 ** (attempt - 1)))
        jitter = self._jitter_fn(-0.1 * delay, 0.1 * delay)
        sleep_time = max(0.0, delay + jitter)
        if self._sleep_fn is not None:
            self._sleep_fn(sleep_time)
        else:
            self._stop_event.wait(timeout=sleep_time)

    def _record_rejected(self, message: str) -> None:
        safe = redact_text(message, (self._app_token,))
        with self._lock:
            self._rejected += 1
            self._last_error = safe
        logger.warning("Dropped non-retryable telemetry event: %s", safe)

    def _record_error(self, message: str) -> None:
        safe = redact_text(message, (self._app_token,))
        with self._lock:
            self._last_error = safe
        logger.warning("%s", safe)

    def _spool_or_drop(self, event: TelemetryEvent) -> None:
        if self._spool_path is None:
            with self._lock:
                self._dropped += 1
            return

        try:
            self._spool_path.parent.mkdir(parents=True, exist_ok=True)
            lines: list[str] = []
            if self._spool_path.exists():
                lines = [
                    line
                    for line in self._spool_path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
            lines.append(json.dumps(event.to_wire_dict(), separators=(",", ":")))
            overflow = max(0, len(lines) - self._spool_max_events)
            if overflow > 0:
                lines = lines[overflow:]
                with self._lock:
                    self._dropped += overflow
            self._spool_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            with self._lock:
                self._spooled += 1
        except Exception as exc:
            safe_err = redact_text(f"{type(exc).__name__}: {exc}", (self._app_token,))
            logger.error("Failed to write telemetry spool: %s", safe_err)
            with self._lock:
                self._dropped += 1

    def _has_spool_data(self) -> bool:
        return (
            self._spool_path is not None
            and self._spool_path.exists()
            and self._spool_path.stat().st_size > 0
        )

    def _reload_spool_into_queue(self) -> None:
        if self._spool_path is None or not self._spool_path.exists():
            return
        try:
            lines = [
                line
                for line in self._spool_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            if not lines:
                return
            self._spool_path.write_text("", encoding="utf-8")
        except Exception as exc:
            safe_err = redact_text(f"{type(exc).__name__}: {exc}", (self._app_token,))
            logger.warning("Could not read telemetry spool: %s", safe_err)
            return

        with self._lock:
            for line in reversed(lines):
                try:
                    raw = json.loads(line)
                    event = self._normalize_event(raw)
                except Exception:
                    self._dropped += 1
                    continue
                if len(self._queue) >= self._queue_max:
                    self._drop_one_locked()
                self._queue.appendleft(event)


def _extract_error_detail(body: str) -> str:
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict) and isinstance(parsed.get("detail"), str):
            return parsed["detail"]
    except json.JSONDecodeError:
        pass
    return ""
