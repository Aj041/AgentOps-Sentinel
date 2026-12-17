"""Tiny FastAPI contract mock backend for local integration testing (MOCK BACKEND).

Serves the v1 endpoints from docs/API_CONTRACTS.md using in-memory state (or a
lightweight JSON state file pointed to by SENTINEL_DB_PATH so state survives
subprocess restarts during outage-recovery smoke tests).
"""

from __future__ import annotations

import json
import os
import secrets
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query

app = FastAPI(title="AgentOps Sentinel Mock Backend (TEST ONLY)")


def _default_config() -> dict[str, Any]:
    return {
        "version": 1,
        "parent_version": None,
        "cache": {"enabled": False, "mode": "exact", "ttl_s": 60},
        "agent": {"max_iterations": 3, "token_budget": 2048},
        "retry": {"max_attempts": 1, "backoff_ms": 250},
        "provider": {"primary": "mock", "fallback": None},
        "applied_by": "bootstrap",
    }


def _state_path() -> Path | None:
    raw = os.getenv("SENTINEL_DB_PATH", "").strip()
    return Path(raw) if raw else None


def _load_state() -> dict[str, Any]:
    path = _state_path()
    if path and path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {
        "apps_by_name": {},
        "tokens": {},
        "configs": {},
        "events": {},
        "evidence": {},
    }


def _save_state(state: dict[str, Any]) -> None:
    path = _state_path()
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state), encoding="utf-8")


def _parse_bearer(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="unauthorized")
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="unauthorized")
    return token


def _require_admin(authorization: str | None) -> None:
    expected = os.getenv("SENTINEL_ADMIN_TOKEN", "").strip()
    if len(expected) < 43:
        raise HTTPException(status_code=503, detail="auth_unavailable")
    token = _parse_bearer(authorization)
    if not secrets.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


def _require_app(state: dict[str, Any], app_id: str, authorization: str | None) -> None:
    token = _parse_bearer(authorization)
    expected = state["tokens"].get(app_id)
    if not expected or not secrets.compare_digest(token, expected):
        raise HTTPException(status_code=401, detail="unauthorized")


@app.get("/")
async def root() -> dict[str, str]:
    return {"service": "AgentOps Sentinel"}


@app.get("/health")
@app.get("/api/v1/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/v1/ready")
async def ready() -> dict[str, str]:
    if len(os.getenv("SENTINEL_ADMIN_TOKEN", "").strip()) < 43:
        raise HTTPException(status_code=503, detail="auth_unavailable")
    return {"status": "ready"}


@app.post("/api/v1/apps", status_code=201)
async def register_app(
    body: dict[str, Any],
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    _require_admin(authorization)
    name = body.get("name")
    if not isinstance(name, str) or not name:
        raise HTTPException(status_code=422, detail="invalid_request")
    state = _load_state()
    if name in state["apps_by_name"]:
        raise HTTPException(status_code=409, detail="duplicate_app")
    app_id = str(uuid.uuid4())
    app_token = secrets.token_urlsafe(32)
    state["apps_by_name"][name] = app_id
    state["tokens"][app_id] = app_token
    state["configs"][app_id] = [_default_config()]
    state["events"][app_id] = []
    state["evidence"][app_id] = {}
    _save_state(state)
    return {"app_id": app_id, "app_token": app_token}


@app.get("/api/v1/apps/{app_id}/config")
async def get_active_config(
    app_id: str,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    state = _load_state()
    _require_app(state, app_id, authorization)
    return state["configs"][app_id][-1]


@app.post("/_mock/apps/{app_id}/config", status_code=201)
async def mock_update_config(
    app_id: str,
    body: dict[str, Any],
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    """Mock-only config advance helper simulating Store.update / Store.restore."""
    _require_admin(authorization)
    state = _load_state()
    if app_id not in state["configs"]:
        raise HTTPException(status_code=404, detail="app_not_found")
    expected = body.get("expected_version")
    current = state["configs"][app_id][-1]
    if expected != current["version"]:
        raise HTTPException(status_code=409, detail="stale_version")
    next_cfg = {
        "version": current["version"] + 1,
        "parent_version": current["version"],
        "cache": body.get("cache", current["cache"]),
        "agent": body.get("agent", current["agent"]),
        "retry": body.get("retry", current["retry"]),
        "provider": body.get("provider", current["provider"]),
        "applied_by": body.get("applied_by", "operator"),
    }
    state["configs"][app_id].append(next_cfg)
    _save_state(state)
    return next_cfg


@app.post("/api/v1/apps/{app_id}/telemetry", status_code=201)
async def post_telemetry(
    app_id: str,
    body: dict[str, Any],
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    state = _load_state()
    _require_app(state, app_id, authorization)
    if body.get("app_id") != app_id:
        raise HTTPException(status_code=403, detail="app_mismatch")
    known_versions = {c["version"] for c in state["configs"][app_id]}
    if body.get("config_version") not in known_versions:
        raise HTTPException(status_code=409, detail="unknown_config")
    event_id = body.get("event_id")
    if any(ev["event_id"] == event_id for ev in state["events"][app_id]):
        raise HTTPException(status_code=409, detail="duplicate_event")
    state["events"][app_id].append(body)
    _save_state(state)
    return {"event_id": str(event_id)}


@app.get("/api/v1/apps/{app_id}/telemetry")
async def list_telemetry(
    app_id: str,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=1000000),
    authorization: str | None = Header(default=None),
) -> list[dict[str, Any]]:
    state = _load_state()
    _require_app(state, app_id, authorization)
    ordered = sorted(
        state["events"][app_id],
        key=lambda e: (e["timestamp"], e["event_id"]),
        reverse=True,
    )
    return ordered[offset : offset + limit]


@app.post("/api/v1/apps/{app_id}/telemetry/{event_id}/verification-evidence", status_code=201)
async def post_verification_evidence(
    app_id: str,
    event_id: str,
    body: dict[str, Any],
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    state = _load_state()
    _require_app(state, app_id, authorization)
    if not any(ev["event_id"] == event_id for ev in state["events"][app_id]):
        raise HTTPException(status_code=404, detail="event_not_found")
    existing = state["evidence"][app_id].get(event_id)
    if existing is not None:
        if existing == body:
            return {"event_id": event_id, **existing}
        raise HTTPException(status_code=409, detail="evidence_conflict")
    state["evidence"][app_id][event_id] = body
    _save_state(state)
    return {"event_id": event_id, **body}
