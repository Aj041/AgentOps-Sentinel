"""Unit tests for client.config_manager using a mock HTTP layer (no network)."""

from __future__ import annotations

import copy
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from client import (
    DEFAULT_CONFIG,
    ConfigManager,
    ConfigSchemaError,
    ConfigState,
    RuntimeConfig,
    validate_config_payload,
)

FIXTURES_PATH = Path(__file__).parent / "fixtures" / "configs.json"
APP_ID = "11111111-1111-4111-8111-111111111111"
SECRET_TOKEN = "super-secret-app-token-value-1234567890-abcdef"


def _load_fixtures() -> dict[str, dict[str, Any]]:
    return json.loads(FIXTURES_PATH.read_text(encoding="utf-8"))


def _make_manager(
    tmp_path: Path,
    http_get: Any,
    *,
    poll_interval_seconds: float = 0.05,
    lkg_name: str = "lkg.json",
) -> ConfigManager:
    return ConfigManager(
        sentinel_url="http://sentinel.local",
        app_id=APP_ID,
        app_token=SECRET_TOKEN,
        poll_interval_seconds=poll_interval_seconds,
        lkg_path=tmp_path / lkg_name,
        http_timeout_seconds=1.0,
        http_get=http_get,
        jitter_fn=lambda _lo, _hi: 0.0,
    )


def test_valid_config_adopted_and_persisted_atomically(tmp_path: Path) -> None:
    fixtures = _load_fixtures()
    seen_urls: list[str] = []
    seen_headers: list[dict[str, str]] = []
    responses = [
        (200, json.dumps(fixtures["active_v1"])),
        (200, json.dumps(fixtures["active_v2_cache_enabled"])),
    ]

    def mock_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        seen_urls.append(url)
        seen_headers.append(headers)
        return responses.pop(0)

    mgr = _make_manager(tmp_path, mock_get)
    assert mgr.current() == DEFAULT_CONFIG
    assert mgr.status().state == ConfigState.DEFAULTS

    assert mgr.poll_once() is True
    assert mgr.current().version == 1
    assert mgr.current().cache.enabled is False
    assert mgr.status().state == ConfigState.OK
    assert mgr.status().adopted_count == 1

    assert mgr.poll_once() is True
    assert mgr.current().version == 2
    assert mgr.current().cache.enabled is True
    assert mgr.current().provider.fallback == "openai"
    assert mgr.status().adopted_count == 2
    assert mgr.status().consecutive_failures == 0
    assert mgr.status().last_success_ts is not None

    assert seen_urls[0] == f"http://sentinel.local/api/v1/apps/{APP_ID}/config"
    assert seen_headers[0]["Authorization"] == f"Bearer {SECRET_TOKEN}"

    lkg_data = json.loads((tmp_path / "lkg.json").read_text(encoding="utf-8"))
    assert lkg_data["version"] == 2
    assert lkg_data["config"]["version"] == 2
    assert isinstance(lkg_data["saved_at"], str)


def test_rollback_higher_version_with_older_content_adopted(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fixtures = _load_fixtures()
    responses = [
        (200, json.dumps(fixtures["active_v2_cache_enabled"])),
        (200, json.dumps(fixtures["active_v3_rollback"])),
    ]

    def mock_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        return responses.pop(0)

    mgr = _make_manager(tmp_path, mock_get)
    with caplog.at_level(logging.INFO, logger="sentinel.client.config"):
        assert mgr.poll_once() is True
        assert mgr.current().version == 2
        assert mgr.current().cache.enabled is True

        assert mgr.poll_once() is True
        assert mgr.current().version == 3
        assert mgr.current().parent_version == 2
        assert mgr.current().applied_by == "rollback"
        assert mgr.current().cache.enabled is False

    assert "applied_by=rollback" in caplog.text
    assert "parent_version=2" in caplog.text


@pytest.mark.parametrize(
    "mutator",
    [
        lambda d: d.update({"unknown_field": 123}),
        lambda d: d.update({"version": "2"}),
        lambda d: d.update({"version": True}),
        lambda d: d["cache"].update({"ttl_s": 0}),
        lambda d: d["cache"].update({"mode": "semantic"}),
        lambda d: d["agent"].update({"max_iterations": 11}),
        lambda d: d["provider"].update({"fallback": "mock"}),
        lambda d: d.update({"applied_by": "unknown"}),
    ],
)
def test_malformed_payload_rejected_and_current_kept(
    tmp_path: Path, mutator: Any
) -> None:
    fixtures = _load_fixtures()
    bad_payload = copy.deepcopy(fixtures["active_v2_cache_enabled"])
    mutator(bad_payload)

    responses = [
        (200, json.dumps(fixtures["active_v1"])),
        (200, json.dumps(bad_payload)),
    ]

    def mock_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        return responses.pop(0)

    mgr = _make_manager(tmp_path, mock_get)
    assert mgr.poll_once() is True
    assert mgr.current().version == 1

    assert mgr.poll_once() is False
    assert mgr.current().version == 1
    assert mgr.status().rejected_count == 1
    assert mgr.status().state == ConfigState.DEGRADED


def test_bad_json_rejected_without_crashing(tmp_path: Path) -> None:
    def mock_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        return 200, "{not valid json"

    mgr = _make_manager(tmp_path, mock_get)
    assert mgr.poll_once() is False
    assert mgr.current() == DEFAULT_CONFIG
    assert mgr.status().rejected_count == 1
    assert mgr.status().state == ConfigState.DEFAULTS


def test_stale_lower_and_equal_versions_ignored(tmp_path: Path) -> None:
    fixtures = _load_fixtures()
    responses = [
        (200, json.dumps(fixtures["active_v2_cache_enabled"])),
        (200, json.dumps(fixtures["active_v2_cache_enabled"])),
        (200, json.dumps(fixtures["active_v1"])),
    ]

    def mock_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        return responses.pop(0)

    mgr = _make_manager(tmp_path, mock_get)
    assert mgr.poll_once() is True
    assert mgr.current().version == 2

    # Equal version is ignored and counted as stale, state stays OK.
    assert mgr.poll_once() is False
    assert mgr.current().version == 2
    assert mgr.status().stale_count == 1
    assert mgr.status().state == ConfigState.OK

    # Lower version is ignored, counted as stale, and marks state STALE.
    assert mgr.poll_once() is False
    assert mgr.current().version == 2
    assert mgr.status().stale_count == 2
    assert mgr.status().state == ConfigState.STALE


def test_outage_with_lkg_survives_and_restarts_from_disk(tmp_path: Path) -> None:
    fixtures = _load_fixtures()

    def ok_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        return 200, json.dumps(fixtures["active_v2_cache_enabled"])

    mgr1 = _make_manager(tmp_path, ok_get)
    assert mgr1.poll_once() is True
    assert mgr1.current().version == 2

    # Simulate restart while backend is unreachable (503 / timeout).
    def failing_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        raise TimeoutError("backend unreachable")

    mgr2 = _make_manager(tmp_path, failing_get)
    assert mgr2.current().version == 2
    assert mgr2.current().cache.enabled is True
    assert mgr2.status().state == ConfigState.STALE

    assert mgr2.poll_once() is False
    assert mgr2.current().version == 2
    assert mgr2.status().state == ConfigState.DEGRADED
    assert mgr2.status().consecutive_failures == 1


@pytest.mark.parametrize(
    "corrupt_content",
    [
        "not-json-at-all",
        json.dumps(["a", "list"]),
        json.dumps({"version": 1, "config": {}}),
        json.dumps({"version": 99, "config": _load_fixtures()["active_v1"], "saved_at": "2026-12-17T00:00:00Z"}),
    ],
)
def test_corrupt_lkg_file_ignored_safely(tmp_path: Path, corrupt_content: str) -> None:
    lkg_file = tmp_path / "lkg.json"
    lkg_file.write_text(corrupt_content, encoding="utf-8")

    def failing_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        return 503, '{"detail":"database_unavailable"}'

    mgr = _make_manager(tmp_path, failing_get)
    assert mgr.current() == DEFAULT_CONFIG
    assert mgr.status().state == ConfigState.DEFAULTS


def test_on_config_change_hook_and_exception_isolation(tmp_path: Path) -> None:
    fixtures = _load_fixtures()
    observed: list[int] = []

    def bad_listener(_cfg: RuntimeConfig) -> None:
        raise RuntimeError(f"boom with leaked token {SECRET_TOKEN}")

    def good_listener(cfg: RuntimeConfig) -> None:
        observed.append(cfg.version)

    def ok_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        return 200, json.dumps(fixtures["active_v1"])

    mgr = _make_manager(tmp_path, ok_get)
    mgr.on_config_change(bad_listener)
    mgr.on_config_change(good_listener)

    assert mgr.poll_once() is True
    assert observed == [1]


def test_background_thread_polls_and_current_never_blocks(tmp_path: Path) -> None:
    fixtures = _load_fixtures()
    started_request = threading.Event()
    release_request = threading.Event()

    def slow_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        started_request.set()
        release_request.wait(timeout=2.0)
        return 200, json.dumps(fixtures["active_v1"])

    mgr = _make_manager(tmp_path, slow_get, poll_interval_seconds=0.05)
    mgr.start()
    try:
        assert started_request.wait(timeout=1.0)
        t0 = time.perf_counter()
        cfg = mgr.current()
        elapsed = time.perf_counter() - t0
        assert cfg == DEFAULT_CONFIG
        assert elapsed < 0.05

        release_request.set()
        deadline = time.perf_counter() + 2.0
        while mgr.current().version != 1 and time.perf_counter() < deadline:
            time.sleep(0.02)
        assert mgr.current().version == 1
    finally:
        release_request.set()
        mgr.stop(timeout=2.0)


def test_token_never_appears_in_captured_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fixtures = _load_fixtures()
    calls = [
        (401, f'{{"detail":"unauthorized","echo":"Bearer {SECRET_TOKEN}"}}'),
        (500, f"server error mentioning {SECRET_TOKEN}"),
        (200, json.dumps(fixtures["active_v1"])),
    ]

    def mock_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        if not calls:
            raise RuntimeError(f"network failure with Authorization: Bearer {SECRET_TOKEN}")
        return calls.pop(0)

    mgr = _make_manager(tmp_path, mock_get)
    mgr.on_config_change(lambda _c: (_ for _ in ()).throw(ValueError(f"leak {SECRET_TOKEN}")))

    with caplog.at_level(logging.DEBUG, logger="sentinel.client.config"):
        mgr.poll_once()  # 401
        mgr.poll_once()  # 500
        mgr.poll_once()  # 200 + failing callback
        mgr.poll_once()  # exception

    assert SECRET_TOKEN not in caplog.text
    assert f"Bearer {SECRET_TOKEN}" not in caplog.text
    assert "[REDACTED]" in caplog.text


def test_validate_config_payload_rejects_non_dict() -> None:
    with pytest.raises(ConfigSchemaError):
        validate_config_payload("not-a-dict")
