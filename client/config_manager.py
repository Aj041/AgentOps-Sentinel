"""Thread-safe Sentinel runtime configuration polling and LKG manager."""

from __future__ import annotations

import json
import logging
import os
import random
import re
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

from client.config_schema import (
    DEFAULT_CONFIG,
    ConfigSchemaError,
    RuntimeConfig,
    validate_config_payload,
)

logger = logging.getLogger("sentinel.client.config")

HttpGetFn = Callable[[str, dict[str, str], float], tuple[int, str]]
ConfigChangeCallback = Callable[[RuntimeConfig], None]

_BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"',;]+", re.IGNORECASE)


class ConfigState(str, Enum):
    """Health state of the client's active runtime configuration."""

    OK = "OK"
    DEGRADED = "DEGRADED"
    STALE = "STALE"
    DEFAULTS = "DEFAULTS"


@dataclass(frozen=True)
class ConfigStatus:
    """Snapshot of config manager health and counters for telemetry/dashboard."""

    state: ConfigState
    current_version: int
    last_success_ts: str | None
    consecutive_failures: int
    adopted_count: int
    stale_count: int
    rejected_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "current_version": self.current_version,
            "last_success_ts": self.last_success_ts,
            "consecutive_failures": self.consecutive_failures,
            "adopted_count": self.adopted_count,
            "stale_count": self.stale_count,
            "rejected_count": self.rejected_count,
        }


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _redact_secret(text: str, token: str) -> str:
    """Remove raw token and Bearer credentials from any log or error string."""
    redacted = _BEARER_RE.sub(r"\1[REDACTED]", text)
    if token:
        redacted = redacted.replace(token, "[REDACTED]")
    return redacted


def _default_http_get(
    url: str, headers: dict[str, str], timeout_seconds: float
) -> tuple[int, str]:
    """Perform an HTTP GET using Python stdlib without raising on HTTP error status."""
    req = urllib_request.Request(url=url, headers=headers, method="GET")
    try:
        with urllib_request.urlopen(req, timeout=timeout_seconds) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), body
    except urllib_error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return int(exc.code), body


class ConfigManager:
    """Polls Sentinel for active runtime config with monotonic adoption and LKG fallback.

    Endpoint follows docs/API_CONTRACTS.md (v1):
        GET {sentinel_url}/api/v1/apps/{app_id}/config
    """

    def __init__(
        self,
        *,
        sentinel_url: str | None = None,
        app_id: str | None = None,
        app_token: str | None = None,
        poll_interval_seconds: float | None = None,
        lkg_path: str | Path | None = None,
        http_timeout_seconds: float | None = None,
        max_backoff_seconds: float = 60.0,
        http_get: HttpGetFn | None = None,
        jitter_fn: Callable[[float, float], float] = random.uniform,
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

        default_poll = float(os.getenv("SENTINEL_POLL_INTERVAL_SECONDS", "5.0"))
        self._poll_interval = (
            float(poll_interval_seconds)
            if poll_interval_seconds is not None
            else default_poll
        )
        if self._poll_interval <= 0:
            raise ValueError("poll_interval_seconds must be positive")

        default_timeout = float(os.getenv("SENTINEL_HTTP_TIMEOUT_SECONDS", "5.0"))
        self._http_timeout = (
            float(http_timeout_seconds)
            if http_timeout_seconds is not None
            else default_timeout
        )
        if self._http_timeout <= 0:
            raise ValueError("http_timeout_seconds must be positive")

        if max_backoff_seconds < self._poll_interval:
            max_backoff_seconds = self._poll_interval
        self._max_backoff = float(max_backoff_seconds)

        raw_lkg = (
            lkg_path
            if lkg_path is not None
            else os.getenv("SENTINEL_LKG_PATH", "data/sentinel_lkg_config.json")
        )
        self._lkg_path = Path(raw_lkg)
        self._http_get: HttpGetFn = http_get or _default_http_get
        self._jitter_fn = jitter_fn

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._listeners: list[ConfigChangeCallback] = []

        self._current: RuntimeConfig = DEFAULT_CONFIG
        self._state: ConfigState = ConfigState.DEFAULTS
        self._last_success_ts: str | None = None
        self._consecutive_failures: int = 0
        self._adopted_count: int = 0
        self._stale_count: int = 0
        self._rejected_count: int = 0

        self._load_lkg_on_startup()

    @property
    def config_url(self) -> str:
        """Full URL for the v1 active configuration endpoint."""
        return f"{self._sentinel_url}/api/v1/apps/{self._app_id}/config"

    def current(self) -> RuntimeConfig:
        """Return the active validated configuration immediately from memory."""
        with self._lock:
            return self._current

    def status(self) -> ConfigStatus:
        """Return current health state, timestamps, and adoption counters."""
        with self._lock:
            return ConfigStatus(
                state=self._state,
                current_version=self._current.version,
                last_success_ts=self._last_success_ts,
                consecutive_failures=self._consecutive_failures,
                adopted_count=self._adopted_count,
                stale_count=self._stale_count,
                rejected_count=self._rejected_count,
            )

    def on_config_change(self, callback: ConfigChangeCallback) -> None:
        """Register a listener invoked whenever a newer valid config is adopted."""
        with self._lock:
            self._listeners.append(callback)

    def start(self) -> None:
        """Launch the background polling thread (idempotent if already running)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._poll_loop,
                name="sentinel-config-poller",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Signal the polling thread to stop and wait up to timeout seconds."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)

    def poll_once(self) -> bool:
        """Execute one synchronous poll cycle. Returns True if a new version was adopted."""
        if not self._sentinel_url or not self._app_id or not self._app_token:
            self._record_failure("Sentinel client URL, app_id, or app_token is missing")
            return False

        headers = {
            "Authorization": f"Bearer {self._app_token}",
            "Accept": "application/json",
        }
        try:
            status_code, body = self._http_get(
                self.config_url, headers, self._http_timeout
            )
        except Exception as exc:
            safe_err = _redact_secret(f"{type(exc).__name__}: {exc}", self._app_token)
            self._record_failure(f"config poll network error: {safe_err}")
            return False

        if status_code != 200:
            safe_body = _redact_secret(body[:200], self._app_token)
            self._record_failure(
                f"config poll HTTP {status_code}: {safe_body}"
            )
            return False

        try:
            raw_payload = json.loads(body)
        except json.JSONDecodeError as exc:
            self._record_rejected(f"config poll invalid JSON: {exc.msg}")
            return False

        try:
            candidate = validate_config_payload(raw_payload)
        except ConfigSchemaError as exc:
            safe_err = _redact_secret(str(exc), self._app_token)
            self._record_rejected(f"config schema validation failed: {safe_err}")
            return False

        return self._apply_validated_config(candidate)

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            self.poll_once()
            delay = self._next_delay_seconds()
            if self._stop_event.wait(timeout=delay):
                break

    def _next_delay_seconds(self) -> float:
        with self._lock:
            failures = self._consecutive_failures
        if failures <= 0:
            base = self._poll_interval
        else:
            exp = min(self._max_backoff, self._poll_interval * (2 ** min(failures, 10)))
            base = exp
        jitter = self._jitter_fn(-0.1 * base, 0.1 * base)
        return max(0.05, base + jitter)

    def _apply_validated_config(self, candidate: RuntimeConfig) -> bool:
        now_iso = _utc_now_iso()
        callbacks_to_run: list[ConfigChangeCallback] = []
        with self._lock:
            current_version = self._current.version
            if candidate.version < current_version:
                self._stale_count += 1
                self._state = ConfigState.STALE
                logger.warning(
                    "Ignored stale config version=%d (current=%d, applied_by=%s)",
                    candidate.version,
                    current_version,
                    candidate.applied_by,
                )
                return False

            if candidate.version == current_version:
                self._stale_count += 1
                self._consecutive_failures = 0
                self._last_success_ts = now_iso
                self._state = ConfigState.OK
                return False

            # Monotonically newer version: adopt in memory and persist atomically to disk.
            self._current = candidate
            self._adopted_count += 1
            self._consecutive_failures = 0
            self._last_success_ts = now_iso
            self._state = ConfigState.OK
            callbacks_to_run = list(self._listeners)

        self._write_lkg_atomic(candidate, now_iso)
        logger.info(
            "Adopted config version=%d (parent_version=%s, applied_by=%s)",
            candidate.version,
            candidate.parent_version,
            candidate.applied_by,
        )

        for callback in callbacks_to_run:
            try:
                callback(candidate)
            except Exception as exc:
                safe_err = _redact_secret(
                    f"{type(exc).__name__}: {exc}", self._app_token
                )
                logger.error("Config change callback failed: %s", safe_err)

        return True

    def _record_failure(self, message: str) -> None:
        with self._lock:
            self._consecutive_failures += 1
            if self._current.version == 0:
                self._state = ConfigState.DEFAULTS
            else:
                self._state = ConfigState.DEGRADED
        logger.warning("%s", _redact_secret(message, self._app_token))

    def _record_rejected(self, message: str) -> None:
        with self._lock:
            self._rejected_count += 1
            self._consecutive_failures += 1
            if self._current.version == 0:
                self._state = ConfigState.DEFAULTS
            else:
                self._state = ConfigState.DEGRADED
        logger.warning("%s", _redact_secret(message, self._app_token))

    def _load_lkg_on_startup(self) -> None:
        if not self._lkg_path.exists():
            return
        try:
            raw = json.loads(self._lkg_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ConfigSchemaError("LKG envelope must be a JSON object")
            envelope_keys = set(raw.keys())
            if envelope_keys != {"version", "config", "saved_at"}:
                raise ConfigSchemaError("LKG envelope keys must be version, config, saved_at")
            if not isinstance(raw["saved_at"], str) or not raw["saved_at"]:
                raise ConfigSchemaError("LKG saved_at must be a non-empty string")
            loaded = validate_config_payload(raw["config"])
            if isinstance(raw["version"], bool) or raw["version"] != loaded.version:
                raise ConfigSchemaError("LKG envelope version mismatch")
        except Exception as exc:
            safe_err = _redact_secret(f"{type(exc).__name__}: {exc}", self._app_token)
            logger.warning("Ignoring corrupt LKG config file: %s", safe_err)
            return

        with self._lock:
            self._current = loaded
            self._state = ConfigState.STALE
        logger.info(
            "Loaded last-known-good config version=%d (parent_version=%s, applied_by=%s)",
            loaded.version,
            loaded.parent_version,
            loaded.applied_by,
        )

    def _write_lkg_atomic(self, config: RuntimeConfig, saved_at: str) -> None:
        envelope = {
            "version": config.version,
            "config": config.to_dict(),
            "saved_at": saved_at,
        }
        payload = json.dumps(envelope, sort_keys=True)
        tmp_path: str | None = None
        try:
            self._lkg_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self._lkg_path.parent),
                prefix=".sentinel_lkg_",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = tmp_file.name
                tmp_file.write(payload)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, self._lkg_path)
        except Exception as exc:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            safe_err = _redact_secret(f"{type(exc).__name__}: {exc}", self._app_token)
            logger.error("Failed to persist LKG config atomically: %s", safe_err)
