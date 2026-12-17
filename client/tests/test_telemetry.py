"""Unit tests for client.telemetry using a mock HTTP layer (no network)."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from client import (
    ConfigManager,
    TelemetryClient,
    redact_text,
    sanitize_replay_input,
)

APP_ID = "11111111-1111-4111-8111-111111111111"
SECRET_TOKEN = "telemetry-secret-token-abcdef1234567890-xyz"


def _make_client(
    http_post: Any,
    *,
    max_batch_size: int = 3,
    queue_max_events: int = 10,
    max_retries: int = 2,
    spool_path: Path | None = None,
    spool_max_events: int = 10,
    config_manager: ConfigManager | None = None,
) -> TelemetryClient:
    return TelemetryClient(
        sentinel_url="http://sentinel.local",
        app_id=APP_ID,
        app_token=SECRET_TOKEN,
        config_manager=config_manager,
        max_batch_size=max_batch_size,
        queue_max_events=queue_max_events,
        flush_interval_seconds=0.05,
        max_retries=max_retries,
        base_backoff_seconds=0.001,
        max_backoff_seconds=0.01,
        spool_path=spool_path,
        spool_max_events=spool_max_events,
        http_post=http_post,
        jitter_fn=lambda _lo, _hi: 0.0,
        sleep_fn=lambda _s: None,
    )


def _sample_event(
    client: TelemetryClient,
    *,
    status: str = "ok",
    error_category: str | None = None,
    tokens_in: int | None = 50,
    tokens_out: int | None = 10,
) -> Any:
    return client.build_event_from_span(
        latency_ms=42.5,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        iterations=1,
        cache_hit=False,
        provider="mock",
        model="mock-v1",
        status=status,
        error_category=error_category,
        prompt_text="summarize status",
    )


def test_batching_respects_max_batch_size() -> None:
    sent_payloads: list[dict[str, Any]] = []

    def mock_post(
        url: str, headers: dict[str, str], body: str, timeout: float
    ) -> tuple[int, str]:
        assert url == f"http://sentinel.local/api/v1/apps/{APP_ID}/telemetry"
        assert headers["Authorization"] == f"Bearer {SECRET_TOKEN}"
        parsed = json.loads(body)
        assert "data_source" not in parsed
        sent_payloads.append(parsed)
        return 201, json.dumps({"event_id": parsed["event_id"]})

    client = _make_client(mock_post, max_batch_size=2, queue_max_events=10)
    for _ in range(5):
        client.emit(_sample_event(client))

    assert client.flush_once() == 2
    assert len(sent_payloads) == 2
    assert client.status().queue_depth == 3

    assert client.flush_once() == 2
    assert len(sent_payloads) == 4
    assert client.status().queue_depth == 1

    assert client.flush_once() == 1
    assert len(sent_payloads) == 5
    assert client.status().sent == 5
    assert client.status().queue_depth == 0


def test_503_then_201_delivers_once_and_reuses_event_id() -> None:
    seen_ids: list[str] = []
    responses = [
        (503, '{"detail":"database_unavailable"}'),
        (201, '{"event_id":"ok"}'),
    ]

    def mock_post(
        url: str, headers: dict[str, str], body: str, timeout: float
    ) -> tuple[int, str]:
        seen_ids.append(json.loads(body)["event_id"])
        return responses.pop(0)

    client = _make_client(mock_post, max_retries=2)
    eid = client.emit(_sample_event(client))
    delivered = client.flush_once()

    assert delivered == 1
    assert seen_ids == [eid, eid]
    st = client.status()
    assert st.sent == 1
    assert st.retried == 1
    assert st.rejected == 0


def test_duplicate_event_409_treated_as_delivered_but_other_409_rejected() -> None:
    responses = [
        (409, '{"detail":"duplicate_event"}'),
        (409, '{"detail":"unknown_config"}'),
    ]
    calls = 0

    def mock_post(
        url: str, headers: dict[str, str], body: str, timeout: float
    ) -> tuple[int, str]:
        nonlocal calls
        calls += 1
        return responses.pop(0)

    client = _make_client(mock_post, max_retries=3)
    client.emit(_sample_event(client))
    client.emit(_sample_event(client))
    delivered = client.flush_once()

    assert delivered == 1
    assert calls == 2  # Neither 409 should trigger retries.
    st = client.status()
    assert st.sent == 1
    assert st.rejected == 1
    assert st.retried == 0


@pytest.mark.parametrize("bad_status", [400, 401, 403, 422])
def test_non_retryable_client_errors_drop_without_retry_loop(bad_status: int) -> None:
    calls = 0

    def mock_post(
        url: str, headers: dict[str, str], body: str, timeout: float
    ) -> tuple[int, str]:
        nonlocal calls
        calls += 1
        return bad_status, '{"detail":"invalid_request"}'

    client = _make_client(mock_post, max_retries=3)
    client.emit(_sample_event(client))
    delivered = client.flush_once()

    assert delivered == 0
    assert calls == 1
    st = client.status()
    assert st.rejected == 1
    assert st.retried == 0
    assert st.sent == 0


def test_overflow_drops_oldest_non_error_first_and_counts() -> None:
    delivered_ids: list[str] = []

    def mock_post(
        url: str, headers: dict[str, str], body: str, timeout: float
    ) -> tuple[int, str]:
        delivered_ids.append(json.loads(body)["event_id"])
        return 201, "{}"

    client = _make_client(mock_post, max_batch_size=10, queue_max_events=3)
    ok1 = client.emit(_sample_event(client, status="ok"))
    err1 = client.emit(
        _sample_event(client, status="error", error_category="rate_limit")
    )
    ok2 = client.emit(_sample_event(client, status="ok"))
    # Queue full (3): emitting ok3 must drop oldest non-error (ok1), keeping err1.
    ok3 = client.emit(_sample_event(client, status="ok"))

    assert client.status().dropped == 1
    assert client.status().queue_depth == 3

    client.flush_once()
    assert delivered_ids == [err1, ok2, ok3]
    assert ok1 not in delivered_ids


def test_unreachable_backend_does_not_slow_emit() -> None:
    block = threading.Event()

    def hanging_post(
        url: str, headers: dict[str, str], body: str, timeout: float
    ) -> tuple[int, str]:
        block.wait(timeout=2.0)
        raise TimeoutError("unreachable backend")

    client = _make_client(hanging_post, max_batch_size=5, queue_max_events=20)
    client.start()
    try:
        t0 = time.perf_counter()
        for _ in range(10):
            client.emit(_sample_event(client))
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.1
    finally:
        block.set()
        client.stop(timeout=2.0)


def test_redaction_removes_email_bearer_key_and_truncates() -> None:
    planted = (
        f"Contact alice.smith@example.com with Authorization: Bearer {SECRET_TOKEN} "
        "and key sk-1234567890abcdef and api_key=my_secret_val"
    )
    cleaned = redact_text(planted, extra_secrets=(SECRET_TOKEN,))
    assert "alice.smith@example.com" not in cleaned
    assert SECRET_TOKEN not in cleaned
    assert "sk-1234567890abcdef" not in cleaned
    assert "my_secret_val" not in cleaned

    huge_input = {"prompt": planted + " " + ("x" * 5000)}
    sanitized = sanitize_replay_input(
        huge_input,
        {"tool_out": "email bob@corp.io"},
        max_bytes=512,
        extra_secrets=(SECRET_TOKEN,),
    )
    assert sanitized["truncated"] is True
    serialized = json.dumps(sanitized)
    assert "alice.smith@example.com" not in serialized
    assert "bob@corp.io" not in serialized
    assert SECRET_TOKEN not in serialized
    assert len(serialized.encode("utf-8")) <= 512


def test_disk_spool_preserves_events_across_outage_and_redacts_logs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    spool = tmp_path / "spool.jsonl"
    should_fail = True
    delivered_ids: list[str] = []

    def flaky_post(
        url: str, headers: dict[str, str], body: str, timeout: float
    ) -> tuple[int, str]:
        if should_fail:
            return 503, f"down with Bearer {SECRET_TOKEN}"
        eid = json.loads(body)["event_id"]
        delivered_ids.append(eid)
        return 201, json.dumps({"event_id": eid})

    client = _make_client(flaky_post, max_retries=1, spool_path=spool, spool_max_events=5)
    with caplog.at_level(logging.DEBUG, logger="sentinel.client.telemetry"):
        eid = client.emit(_sample_event(client, tokens_in=None, tokens_out=None))
        assert client.flush_once() == 0
        assert client.status().spooled == 1
        assert spool.exists()

        # Backend recovers; next flush reloads and delivers the spooled event with same ID.
        should_fail = False
        assert client.flush_once() == 1
        assert delivered_ids == [eid]

    assert SECRET_TOKEN not in caplog.text
    assert f"Bearer {SECRET_TOKEN}" not in caplog.text


def test_unknown_tokens_remain_null_never_fabricated() -> None:
    captured: list[dict[str, Any]] = []

    def mock_post(
        url: str, headers: dict[str, str], body: str, timeout: float
    ) -> tuple[int, str]:
        captured.append(json.loads(body))
        return 201, "{}"

    client = _make_client(mock_post)
    client.emit(_sample_event(client, tokens_in=None, tokens_out=None))
    client.flush_once()

    assert captured[0]["tokens_in"] is None
    assert captured[0]["tokens_out"] is None
    assert captured[0]["estimated_cost"] is None
    assert captured[0]["pricing_assumptions"] is None
