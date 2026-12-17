"""Unit tests for dashboard/server/proxy.py allow-list and credential isolation."""

from __future__ import annotations

import json

import httpx
from fastapi.testclient import TestClient

from dashboard.server.proxy import create_proxy_app

APP_ID = "11111111-1111-4111-8111-111111111111"
OTHER_APP_ID = "99999999-9999-4999-8999-999999999999"
INCIDENT_ID = "55555555-5555-4555-8555-555555555555"
APP_TOKEN = "proxy-app-token-secret-1234567890-abcdef"
OPERATOR_TOKEN = "proxy-operator-token-secret-abcdef-1234567890"
DASH_AUTH = "dashboard-session-secret-xyz"


def _make_proxy_client() -> tuple[TestClient, list[httpx.Request]]:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/api/v1/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path.endswith("/telemetry"):
            return httpx.Response(200, json=[{"event_id": "e1"}])
        if request.url.path.endswith("/investigations"):
            return httpx.Response(201, json={"status": "COMPLETED"})
        return httpx.Response(404, json={"detail": "not_found"})

    transport = httpx.MockTransport(handler)
    app = create_proxy_app(
        backend_url="http://backend.local",
        app_id=APP_ID,
        app_name="demo-app",
        app_token=APP_TOKEN,
        operator_token=OPERATOR_TOKEN,
        dashboard_auth_secret=DASH_AUTH,
        dist_dir="/nonexistent-dist-dir",
        http_client_factory=lambda: httpx.AsyncClient(
            base_url="http://backend.local", transport=transport
        ),
    )
    return TestClient(app), captured


def test_proxy_apps_returns_metadata_without_secrets() -> None:
    client, _captured = _make_proxy_client()
    resp = client.get("/proxy/apps")
    assert resp.status_code == 200
    assert resp.json() == [{"app_id": APP_ID, "name": "demo-app"}]
    assert APP_TOKEN not in resp.text
    assert OPERATOR_TOKEN not in resp.text


def test_allowlisted_get_injects_app_token_and_blocks_cross_app_and_admin() -> None:
    client, captured = _make_proxy_client()

    ok = client.get(f"/api/v1/apps/{APP_ID}/telemetry?limit=50")
    assert ok.status_code == 200
    assert captured[-1].headers["authorization"] == f"Bearer {APP_TOKEN}"
    assert APP_TOKEN not in ok.text

    # Cross-app access is rejected by allow-list.
    cross = client.get(f"/api/v1/apps/{OTHER_APP_ID}/telemetry")
    assert cross.status_code == 403

    # Admin app registration route is never exposed on dashboard proxy.
    admin_route = client.post("/api/v1/apps", json={"name": "rogue"})
    assert admin_route.status_code == 403

    # Arbitrary DELETE method is rejected.
    bad_method = client.delete(f"/api/v1/apps/{APP_ID}/telemetry")
    assert bad_method.status_code == 403


def test_privileged_post_requires_dashboard_auth_and_csrf() -> None:
    client, captured = _make_proxy_client()
    path = f"/api/v1/apps/{APP_ID}/incidents/{INCIDENT_ID}/investigations"

    # Unauthenticated request rejected with 401.
    unauth = client.post(path)
    assert unauth.status_code == 401

    # Missing CSRF token rejected with 401.
    no_csrf = client.post(path, headers={"X-Dashboard-Auth": DASH_AUTH})
    assert no_csrf.status_code == 401

    # Authenticated + CSRF forwards with operator token server-side.
    ok = client.post(
        path,
        headers={"X-Dashboard-Auth": DASH_AUTH, "X-CSRF-Token": "csrf-123"},
    )
    assert ok.status_code == 201
    assert captured[-1].headers["authorization"] == f"Bearer {OPERATOR_TOKEN}"
    assert OPERATOR_TOKEN not in json.dumps(ok.json())
