"""Small FastAPI server-side proxy for the AgentOps Sentinel dashboard.

Security properties:
- Holds SENTINEL_APP_TOKEN (and optional SENTINEL_OPERATOR_TOKEN) strictly in
  server environment variables; never returns credentials to the browser.
- Never exposes SENTINEL_ADMIN_TOKEN on general dashboard routes.
- Enforces an explicit HTTP method + path allow-list scoped to SENTINEL_APP_ID.
- Rejects unauthenticated privileged (operator) POST requests with HTTP 401.
- Serves the built static dashboard from dashboard/dist when present.
"""

from __future__ import annotations

import os
import re
import secrets
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles

_UUID_SEG = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"

_ALLOWED_PUBLIC_GET = frozenset({"/api/v1/health", "/api/v1/ready"})

_ALLOWED_APP_GET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/config$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/config/history$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/telemetry$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/incidents$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/incidents/{_UUID_SEG}$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/incidents/{_UUID_SEG}/timeline$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/metrics$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/investigations/{_UUID_SEG}$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/investigations/{_UUID_SEG}/report$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/investigations/{_UUID_SEG}/proposal$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/replays/{_UUID_SEG}$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/replays/{_UUID_SEG}/report$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/replays/{_UUID_SEG}/metrics$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/replays/{_UUID_SEG}/decision$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/remediations/{_UUID_SEG}$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/remediations/{_UUID_SEG}/report$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/remediations/{_UUID_SEG}/metrics$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/remediations/{_UUID_SEG}/rollback$"),
)

_ALLOWED_OPERATOR_POST_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/incidents/{_UUID_SEG}/investigations$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/incidents/{_UUID_SEG}/replays$"),
    re.compile(rf"^/api/v1/apps/(?P<app_id>{_UUID_SEG})/incidents/{_UUID_SEG}/remediations$"),
)


def _match_scoped_app(
    path: str, patterns: tuple[re.Pattern[str], ...]
) -> str | None:
    for pattern in patterns:
        match = pattern.match(path)
        if match is not None:
            return match.group("app_id")
    return None


def _redact(text: str, secrets_list: tuple[str, ...]) -> str:
    cleaned = text
    for secret in secrets_list:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def create_proxy_app(
    *,
    backend_url: str | None = None,
    app_id: str | None = None,
    app_name: str | None = None,
    app_token: str | None = None,
    operator_token: str | None = None,
    dashboard_auth_secret: str | None = None,
    dist_dir: str | Path | None = None,
    http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
) -> FastAPI:
    """Create the authenticated dashboard proxy FastAPI application."""
    resolved_backend = (
        backend_url
        if backend_url is not None
        else os.getenv("SENTINEL_BACKEND_URL", "http://127.0.0.1:8000")
    ).rstrip("/")
    resolved_app_id = (
        app_id if app_id is not None else os.getenv("SENTINEL_APP_ID", "")
    ).strip()
    resolved_app_name = (
        app_name if app_name is not None else os.getenv("SENTINEL_APP_NAME", "demo-app")
    ).strip()
    resolved_app_token = (
        app_token if app_token is not None else os.getenv("SENTINEL_APP_TOKEN", "")
    ).strip()
    resolved_operator_token = (
        operator_token
        if operator_token is not None
        else os.getenv("SENTINEL_OPERATOR_TOKEN", "")
    ).strip()
    resolved_dash_auth = (
        dashboard_auth_secret
        if dashboard_auth_secret is not None
        else os.getenv("DASHBOARD_AUTH_SECRET", "")
    ).strip()
    all_secrets = (resolved_app_token, resolved_operator_token, resolved_dash_auth)

    def _make_client() -> httpx.AsyncClient:
        if http_client_factory is not None:
            return http_client_factory()
        return httpx.AsyncClient(base_url=resolved_backend, timeout=10.0)

    proxy = FastAPI(title="AgentOps Sentinel Dashboard Proxy")

    @proxy.get("/proxy/apps")
    async def list_configured_apps() -> list[dict[str, str]]:
        if not resolved_app_id:
            return []
        return [{"app_id": resolved_app_id, "name": resolved_app_name}]

    @proxy.api_route("/api/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def forward_api(full_path: str, request: Request) -> Response:
        path = f"/api/{full_path}"
        method = request.method.upper()
        upstream_headers: dict[str, str] = {"Accept": "application/json"}

        if method == "GET" and path in _ALLOWED_PUBLIC_GET:
            pass
        elif method == "GET":
            matched_app = _match_scoped_app(path, _ALLOWED_APP_GET_PATTERNS)
            if matched_app is None or not resolved_app_id or matched_app != resolved_app_id:
                raise HTTPException(status_code=403, detail="route_not_allowed")
            if not resolved_app_token:
                raise HTTPException(status_code=503, detail="proxy_auth_unconfigured")
            upstream_headers["Authorization"] = f"Bearer {resolved_app_token}"
        elif method == "POST":
            matched_app = _match_scoped_app(path, _ALLOWED_OPERATOR_POST_PATTERNS)
            if matched_app is None or not resolved_app_id or matched_app != resolved_app_id:
                raise HTTPException(status_code=403, detail="route_not_allowed")
            # Privileged operator routes require dashboard session auth + CSRF header.
            supplied_auth = request.headers.get("x-dashboard-auth", "")
            csrf_token = request.headers.get("x-csrf-token", "")
            if (
                not resolved_dash_auth
                or not csrf_token
                or not secrets.compare_digest(supplied_auth, resolved_dash_auth)
            ):
                raise HTTPException(status_code=401, detail="unauthorized")
            if not resolved_operator_token:
                raise HTTPException(status_code=503, detail="operator_auth_unconfigured")
            upstream_headers["Authorization"] = f"Bearer {resolved_operator_token}"
            upstream_headers["Content-Type"] = "application/json"
        else:
            raise HTTPException(status_code=403, detail="route_not_allowed")

        body_bytes = await request.body() if method == "POST" else None
        query = request.url.query
        target = f"{path}?{query}" if query else path

        try:
            async with _make_client() as client:
                upstream = await client.request(
                    method=method,
                    url=target,
                    headers=upstream_headers,
                    content=body_bytes,
                )
        except Exception as exc:
            safe_msg = _redact(f"{type(exc).__name__}: {exc}", all_secrets)
            raise HTTPException(
                status_code=502, detail=f"upstream_unavailable: {safe_msg}"
            ) from exc

        safe_content = _redact(upstream.text, all_secrets)
        content_type = upstream.headers.get("content-type", "application/json")
        return Response(
            content=safe_content,
            status_code=upstream.status_code,
            media_type=content_type.split(";")[0],
        )

    resolved_dist = (
        Path(dist_dir)
        if dist_dir is not None
        else Path(os.getenv("DASHBOARD_DIST_DIR", "dashboard/dist"))
    )
    if resolved_dist.is_dir():
        proxy.mount(
            "/",
            StaticFiles(directory=str(resolved_dist), html=True),
            name="dashboard-static",
        )

    return proxy


app = create_proxy_app()
