"""HTTP API v1, with separate registration and per-app permissions."""

import os
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .models import Config, Event, EventCreated, Id, Registered, Registration, Replay, ReplayCreated
from .store import Conflict, Store

router = APIRouter(prefix="/api/v1")
bearer = HTTPBearer(auto_error=False)
token_pattern = re.compile(r"[a-zA-Z0-9_-]{43,128}")


def admin_secret() -> str:
    secret = os.getenv("SENTINEL_ADMIN_TOKEN", "")
    if not token_pattern.fullmatch(secret):
        raise HTTPException(503, "auth_unavailable")
    return secret


def store() -> Store:
    return Store(Path(os.getenv("SENTINEL_DB_PATH", "sentinel.sqlite3")))


Database = Annotated[Store, Depends(store)]


def unauthorized() -> HTTPException:
    return HTTPException(401, "unauthorized", headers={"WWW-Authenticate": "Bearer"})


def credential(request: Request, credentials: Annotated[
    HTTPAuthorizationCredentials | None, Depends(bearer)
]) -> str:
    if (len(request.headers.getlist("authorization")) != 1 or credentials is None
            or not token_pattern.fullmatch(credentials.credentials)):
        raise unauthorized()
    return credentials.credentials


def require_admin(secret: Annotated[str, Depends(admin_secret)],
                  token: Annotated[str, Depends(credential)]) -> None:
    if not secrets.compare_digest(secret, token):
        raise unauthorized()


def require_app(app_id: Id, db: Database, secret: Annotated[str, Depends(admin_secret)],
                token: Annotated[str, Depends(credential)]) -> Store:
    if secrets.compare_digest(secret, token) or not db.authorized(app_id, token):
        raise unauthorized()
    return db


Scoped = Annotated[Store, Depends(require_app)]


def check_scope(app_id: str, body_id: str) -> None:
    if app_id != body_id:
        raise HTTPException(403, "app_mismatch")


async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse({"detail": "invalid_request"}, status_code=422)


async def conflict(request: Request, exc: Conflict) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=409)


async def unavailable(request: Request, exc: sqlite3.Error) -> JSONResponse:
    return JSONResponse({"detail": "database_unavailable"}, status_code=503)


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready", dependencies=[Depends(admin_secret)])
def ready(db: Database) -> dict[str, str]:
    db.ready()
    return {"status": "ready"}


@router.post("/apps", status_code=201, dependencies=[Depends(require_admin)])
def register(body: Registration, db: Database, response: Response) -> Registered:
    response.headers["Cache-Control"] = "no-store"
    return db.register(body)


@router.get("/apps/{app_id}/config")
def active(app_id: Id, db: Scoped) -> Config:
    return db.active(app_id)


@router.get("/apps/{app_id}/config/history")
def history(app_id: Id, db: Scoped) -> list[Config]:
    return db.history(app_id)


@router.post("/apps/{app_id}/replay-inputs", status_code=201)
def replay(app_id: Id, body: Replay, db: Scoped) -> ReplayCreated:
    check_scope(app_id, body.app_id)
    db.save_replay(body)
    return ReplayCreated(replay_case_id=body.replay_case_id)


@router.post("/apps/{app_id}/telemetry", status_code=201)
def ingest(app_id: Id, body: Event, db: Scoped) -> EventCreated:
    check_scope(app_id, body.app_id)
    db.ingest(body)
    return EventCreated(event_id=body.event_id)


@router.get("/apps/{app_id}/telemetry")
def events(app_id: Id, db: Scoped, limit: int = Query(100, ge=1, le=200),
           offset: int = Query(0, ge=0, le=1_000_000)) -> list[Event]:
    return db.events(app_id, limit, offset)
