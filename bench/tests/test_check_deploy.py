"""Unit tests for bench/check_deploy.py."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bench.check_deploy import main, run_deploy_checks

APP_ID = "11111111-1111-4111-8111-111111111111"
APP_TOKEN = "super-secret-deploy-check-token-1234567890"


def test_unset_urls_are_skipped_never_pass() -> None:
    results = run_deploy_checks()
    assert len(results) == 8
    assert all(r.status == "SKIPPED" for r in results)


def test_all_checks_pass_and_json_contains_no_secret(tmp_path: Path, monkeypatch: Any) -> None:
    stored: list[dict[str, Any]] = []

    def fake_http(
        method: str,
        url: str,
        headers: dict[str, str],
        body: str | None,
        timeout: float,
    ) -> tuple[int, str]:
        if url.endswith("/health"):
            return 200, '{"status":"ok"}'
        if url.endswith("/api/v1/ready"):
            return 200, '{"status":"ready"}'
        if url.endswith("/state"):
            return 200, '{"config_version":1}'
        if url == "http://dash.local/":
            return 200, "<html>dashboard</html>"
        if url == "http://dash.local/api/v1/apps" and method == "POST":
            return 403, '{"detail":"route_not_allowed"}'
        if url.endswith("/config"):
            return 200, '{"version":1}'
        if url.endswith("/telemetry") and method == "POST" and body:
            ev = json.loads(body)
            stored.append(ev)
            return 201, json.dumps({"event_id": ev["event_id"]})
        if "/telemetry?" in url and method == "GET":
            return 200, json.dumps(stored)
        return 404, '{"detail":"not_found"}'

    results = run_deploy_checks(
        sentinel_url="http://sentinel.local",
        target_url="http://target.local",
        dashboard_url="http://dash.local",
        app_id=APP_ID,
        app_token=APP_TOKEN,
        http_fn=fake_http,
    )
    assert all(r.status == "PASS" for r in results)
    serialized = json.dumps([r.__dict__ for r in results])
    assert APP_TOKEN not in serialized

    # Verify CLI --json exits non-zero when target fails and writes zero secrets.
    monkeypatch.setenv("SENTINEL_BASE_URL", "")
    monkeypatch.setenv("TARGET_BASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("DASHBOARD_BASE_URL", "")
    monkeypatch.setenv("SENTINEL_APP_TOKEN", APP_TOKEN)
    code = main(["--json", "--out-dir", str(tmp_path)])
    assert code == 1
    files = list(tmp_path.glob("deploy_check_*.json"))
    assert len(files) == 1
    content = files[0].read_text(encoding="utf-8")
    assert APP_TOKEN not in content
