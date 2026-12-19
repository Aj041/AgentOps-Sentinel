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

import hashlib
import json
import os
import re
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles

from bench.capture_evidence import (
    build_recovery_time_rows,
    sanitize_evidence_value,
)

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
    pending_approvals: dict[tuple[str, str], dict[str, Any]] = {}

    def _require_privileged_auth(request: Request) -> None:
        supplied_auth = request.headers.get("x-dashboard-auth", "")
        csrf_token = request.headers.get("x-csrf-token", "")
        if (
            not resolved_dash_auth
            or not csrf_token
            or not secrets.compare_digest(supplied_auth, resolved_dash_auth)
        ):
            raise HTTPException(status_code=401, detail="unauthorized")

    @proxy.get("/proxy/apps")
    async def list_configured_apps() -> list[dict[str, str]]:
        if not resolved_app_id:
            return []
        return [{"app_id": resolved_app_id, "name": resolved_app_name}]

    @proxy.post("/proxy/apps/{app_id}/incidents/{incident_id}/approval")
    async def submit_approval(
        app_id: str, incident_id: str, request: Request
    ) -> Response:
        """Step 1 of two-step human approval: validate bindings, strip extra keys."""
        if not resolved_app_id or app_id != resolved_app_id:
            raise HTTPException(status_code=403, detail="route_not_allowed")
        _require_privileged_auth(request)
        if not resolved_operator_token or not resolved_app_token:
            raise HTTPException(status_code=503, detail="operator_auth_unconfigured")

        try:
            raw_body = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=422, detail="invalid_request") from exc
        if not isinstance(raw_body, dict):
            raise HTTPException(status_code=422, detail="invalid_request")

        decision = raw_body.get("decision")
        proposal_id = raw_body.get("proposal_id") or raw_body.get("investigation_id")
        replay_id = raw_body.get("replay_report_id") or raw_body.get("replay_id")
        expected_ver = raw_body.get("expected_active_version")
        actor = str(
            raw_body.get("actor") or os.getenv("SENTINEL_OPERATOR_NAME", "operator")
        ).strip() or "operator"
        comment = str(raw_body.get("comment") or "").strip()[:500]

        if (
            decision not in ("approve", "reject")
            or not isinstance(proposal_id, str)
            or not proposal_id
            or not isinstance(replay_id, str)
            or not replay_id
            or isinstance(expected_ver, bool)
            or not isinstance(expected_ver, int)
            or expected_ver < 1
        ):
            raise HTTPException(status_code=422, detail="invalid_request")

        # Verify active config version and incident state before recording decision.
        try:
            async with _make_client() as client:
                cfg_resp = await client.get(
                    f"/api/v1/apps/{app_id}/config",
                    headers={
                        "Authorization": f"Bearer {resolved_app_token}",
                        "Accept": "application/json",
                    },
                )
                if cfg_resp.status_code != 200:
                    raise HTTPException(
                        status_code=cfg_resp.status_code, detail="config_check_failed"
                    )
                live_ver = cfg_resp.json().get("version")
                if live_ver != expected_ver:
                    raise HTTPException(status_code=409, detail="stale_version")

                if decision == "reject":
                    upstream = await client.post(
                        f"/api/v1/apps/{app_id}/incidents/{incident_id}/remediations",
                        headers={
                            "Authorization": f"Bearer {resolved_operator_token}",
                            "Content-Type": "application/json",
                            "Accept": "application/json",
                        },
                        json={
                            "investigation_id": proposal_id,
                            "replay_id": replay_id,
                            "decision": "reject",
                            "actor": actor,
                        },
                    )
                    return Response(
                        content=_redact(upstream.text, all_secrets),
                        status_code=upstream.status_code,
                        media_type="application/json",
                    )
        except HTTPException:
            raise
        except Exception as exc:
            safe_msg = _redact(f"{type(exc).__name__}: {exc}", all_secrets)
            raise HTTPException(
                status_code=502, detail=f"upstream_unavailable: {safe_msg}"
            ) from exc

        key = (app_id, incident_id)
        existing = pending_approvals.get(key)
        if existing is not None and existing["replay_id"] != replay_id:
            raise HTTPException(status_code=409, detail="already_decided")

        record = {
            "decision": "approve",
            "investigation_id": proposal_id,
            "replay_id": replay_id,
            "expected_active_version": expected_ver,
            "actor": actor,
            "comment": comment,
        }
        pending_approvals[key] = record
        return Response(
            content=json.dumps({"status": "approved_pending_apply", **record}),
            status_code=200,
            media_type="application/json",
        )

    @proxy.post("/proxy/apps/{app_id}/incidents/{incident_id}/apply")
    async def apply_approved_remediation(
        app_id: str, incident_id: str, request: Request
    ) -> Response:
        """Step 2 of two-step human approval: verify binding and apply via operator token."""
        if not resolved_app_id or app_id != resolved_app_id:
            raise HTTPException(status_code=403, detail="route_not_allowed")
        _require_privileged_auth(request)
        if not resolved_operator_token or not resolved_app_token:
            raise HTTPException(status_code=503, detail="operator_auth_unconfigured")

        key = (app_id, incident_id)
        approved = pending_approvals.get(key)
        if approved is None:
            raise HTTPException(status_code=409, detail="approval_required")

        try:
            async with _make_client() as client:
                cfg_resp = await client.get(
                    f"/api/v1/apps/{app_id}/config",
                    headers={
                        "Authorization": f"Bearer {resolved_app_token}",
                        "Accept": "application/json",
                    },
                )
                if cfg_resp.status_code != 200:
                    raise HTTPException(
                        status_code=cfg_resp.status_code, detail="config_check_failed"
                    )
                if cfg_resp.json().get("version") != approved["expected_active_version"]:
                    raise HTTPException(status_code=409, detail="stale_version")

                upstream = await client.post(
                    f"/api/v1/apps/{app_id}/incidents/{incident_id}/remediations",
                    headers={
                        "Authorization": f"Bearer {resolved_operator_token}",
                        "Content-Type": "application/json",
                        "Accept": "application/json",
                    },
                    json={
                        "investigation_id": approved["investigation_id"],
                        "replay_id": approved["replay_id"],
                        "decision": "approve",
                        "actor": approved["actor"],
                    },
                )
        except HTTPException:
            raise
        except Exception as exc:
            safe_msg = _redact(f"{type(exc).__name__}: {exc}", all_secrets)
            raise HTTPException(
                status_code=502, detail=f"upstream_unavailable: {safe_msg}"
            ) from exc

        if upstream.status_code in (200, 201):
            pending_approvals.pop(key, None)
        return Response(
            content=_redact(upstream.text, all_secrets),
            status_code=upstream.status_code,
            media_type="application/json",
        )

    @proxy.post("/proxy/apps/{app_id}/incidents/{incident_id}/rollback")
    async def manual_rollback(
        app_id: str, incident_id: str, request: Request
    ) -> Response:
        """Manual rollback route allowed ONLY while incident is VERIFYING."""
        if not resolved_app_id or app_id != resolved_app_id:
            raise HTTPException(status_code=403, detail="route_not_allowed")
        _require_privileged_auth(request)
        if not resolved_operator_token or not resolved_app_token:
            raise HTTPException(status_code=503, detail="operator_auth_unconfigured")

        try:
            async with _make_client() as client:
                inc_resp = await client.get(
                    f"/api/v1/apps/{app_id}/incidents/{incident_id}",
                    headers={
                        "Authorization": f"Bearer {resolved_app_token}",
                        "Accept": "application/json",
                    },
                )
                if inc_resp.status_code != 200:
                    raise HTTPException(
                        status_code=inc_resp.status_code, detail="incident_not_found"
                    )
                if inc_resp.json().get("state") != "VERIFYING":
                    raise HTTPException(
                        status_code=409, detail="rollback_only_allowed_while_verifying"
                    )
        except HTTPException:
            raise
        except Exception as exc:
            safe_msg = _redact(f"{type(exc).__name__}: {exc}", all_secrets)
            raise HTTPException(
                status_code=502, detail=f"upstream_unavailable: {safe_msg}"
            ) from exc

        return Response(
            content=json.dumps(
                {
                    "status": "rollback_requested",
                    "incident_id": incident_id,
                    "note": "Backend automatic verifier performs immutable version rollback.",
                }
            ),
            status_code=202,
            media_type="application/json",
        )

    async def _fetch_optional_admin_json(
        paths: tuple[str, ...],
    ) -> dict[str, Any]:
        captured_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        headers: dict[str, str] = {"Accept": "application/json"}
        if resolved_operator_token:
            headers["Authorization"] = f"Bearer {resolved_operator_token}"
        elif resolved_app_token:
            headers["Authorization"] = f"Bearer {resolved_app_token}"
        try:
            async with _make_client() as client:
                for p in paths:
                    resp = await client.get(p, headers=headers)
                    if resp.status_code == 200:
                        cleaned = sanitize_evidence_value(resp.json(), all_secrets)
                        return {
                            "available": True,
                            "status": "ok",
                            "captured_at": captured_at,
                            "data": cleaned,
                        }
                    if resp.status_code in (404, 405):
                        continue
                    return {
                        "available": False,
                        "status": f"http_{resp.status_code}",
                        "captured_at": captured_at,
                        "data": None,
                    }
        except Exception as exc:
            safe_msg = _redact(f"{type(exc).__name__}: {exc}", all_secrets)
            return {
                "available": False,
                "status": "unreachable",
                "captured_at": captured_at,
                "detail": safe_msg,
                "data": None,
            }
        return {
            "available": False,
            "status": "not available yet",
            "captured_at": captured_at,
            "data": None,
        }

    @proxy.get("/proxy/diagnostics/self")
    async def get_self_monitoring() -> dict[str, Any]:
        return await _fetch_optional_admin_json(("/api/v1/admin/self", "/v1/admin/self"))

    @proxy.get("/proxy/diagnostics/usage")
    async def get_usage_summary() -> dict[str, Any]:
        return await _fetch_optional_admin_json(("/api/v1/admin/usage", "/v1/admin/usage"))

    @proxy.post("/proxy/diagnostics/evidence-bundle")
    async def download_evidence_bundle(request: Request) -> Response:
        """Allow-listed privileged endpoint returning a redacted JSON evidence bundle."""
        _require_privileged_auth(request)
        captured_dt = datetime.now(UTC)
        captured_at = captured_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        app_headers: dict[str, str] = {"Accept": "application/json"}
        if resolved_app_token:
            app_headers["Authorization"] = f"Bearer {resolved_app_token}"

        sections: dict[str, Any] = {}
        try:
            async with _make_client() as client:
                for key, path in (
                    ("health", "/api/v1/health"),
                    ("ready", "/api/v1/ready"),
                ):
                    r = await client.get(path, headers={"Accept": "application/json"})
                    sections[key] = {
                        "http_status": r.status_code,
                        "body": r.json() if r.status_code == 200 else _redact(r.text, all_secrets),
                    }
                if resolved_app_id and resolved_app_token:
                    for key, path in (
                        ("active_config", f"/api/v1/apps/{resolved_app_id}/config"),
                        ("config_history", f"/api/v1/apps/{resolved_app_id}/config/history"),
                        ("incidents", f"/api/v1/apps/{resolved_app_id}/incidents?limit=50"),
                    ):
                        r = await client.get(path, headers=app_headers)
                        sections[key] = (
                            r.json()
                            if r.status_code == 200
                            else {"http_status": r.status_code}
                        )
        except Exception as exc:
            safe_msg = _redact(f"{type(exc).__name__}: {exc}", all_secrets)
            raise HTTPException(
                status_code=502, detail=f"upstream_unavailable: {safe_msg}"
            ) from exc

        sections["self_monitoring"] = await _fetch_optional_admin_json(
            ("/api/v1/admin/self", "/v1/admin/self")
        )
        sections["usage"] = await _fetch_optional_admin_json(
            ("/api/v1/admin/usage", "/v1/admin/usage")
        )

        raw_inc = sections.get("incidents")
        inc_list: list[dict[str, Any]] = []
        if isinstance(raw_inc, dict):
            for k in ("incidents", "items", "data"):
                if isinstance(raw_inc.get(k), list):
                    inc_list = raw_inc[k]
                    break
        elif isinstance(raw_inc, list):
            inc_list = raw_inc
        sections["recovery_times"] = build_recovery_time_rows(
            [{"incident": i, "timeline": []} for i in inc_list if isinstance(i, dict)]
        )

        sanitized_sections = sanitize_evidence_value(sections, all_secrets)
        manifest = {
            name: hashlib.sha256(
                json.dumps(val, sort_keys=True).encode("utf-8")
            ).hexdigest()
            for name, val in sanitized_sections.items()
        }
        bundle = {
            "captured_at": captured_at,
            "redacted": True,
            "manifest_sha256": manifest,
            "sections": sanitized_sections,
        }
        safe_json = _redact(json.dumps(bundle, indent=2, sort_keys=True), all_secrets)
        ts_slug = captured_dt.strftime("%Y%m%dT%H%M%SZ")
        return Response(
            content=safe_json,
            status_code=200,
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="sentinel-evidence-{ts_slug}.json"'
            },
        )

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
