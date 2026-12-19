"""HTTP API v1, with separate registration and per-app permissions."""

import os
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Annotated, Literal
from datetime import UTC, datetime
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .models import Config, Event, EventCreated, Id, Registered, Registration, Replay, ReplayCreated, StrictModel
from pydantic import Field
from .store import Conflict, Store, digest
from .incidents import detail
from .detectors.engine import DetectorSettings
from .detectors.service import execute, windows
from .detectors.metrics import aggregate
from .orchestrator.engine import investigate
from .orchestrator.provider import DemoProvider, OpenAIProvider, GroqProvider
from .orchestrator.repository import get as get_investigation
from .replay.arithmetic import ArithmeticAdapter
from .replay.service import execute as execute_replay
from .replay.repository import get as get_replay
from .remediation.approval import decide as decide_remediation
from .remediation.report import get as get_remediation
from .remediation.verification import register_evidence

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


Category = Literal["latency", "runaway", "rate_limit"]
State = Literal["DETECTED", "INVESTIGATING", "PROPOSED", "REPLAYED", "AWAITING_APPROVAL",
                "APPLIED", "VERIFYING", "RESOLVED", "ROLLED_BACK", "REJECTED", "REVIEW_REQUIRED"]


@router.get("/apps/{app_id}/incidents")
def incidents(app_id: Id, db: Scoped, category: Category | None = None,
              state: State | None = None, severity: Literal["warning"] | None = None,
              limit: int = Query(100, ge=1, le=200),
              offset: int = Query(0, ge=0, le=1_000_000)) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute("""SELECT incident_id FROM incidents WHERE app_id=?
            AND (? IS NULL OR category=?) AND (? IS NULL OR state=?)
            AND (? IS NULL OR severity=?) ORDER BY detected_at DESC,incident_id DESC LIMIT ? OFFSET ?""",
            (app_id, category, category, state, state, severity, severity, limit, offset)).fetchall()
    return [detail(db, app_id, row[0]) for row in rows]


@router.get("/apps/{app_id}/incidents/{incident_id}")
def incident(app_id: Id, incident_id: Id, db: Scoped) -> dict:
    result = detail(db, app_id, incident_id)
    if result is None:
        raise HTTPException(404, "incident_not_found")
    return result


@router.get("/apps/{app_id}/incidents/{incident_id}/timeline")
def timeline(app_id: Id, incident_id: Id, db: Scoped,
             limit: int = Query(100, ge=1, le=200),
             offset: int = Query(0, ge=0, le=1_000_000)) -> list[dict]:
    if detail(db, app_id, incident_id) is None:
        raise HTTPException(404, "incident_not_found")
    with db.connect() as conn:
        rows = conn.execute("""SELECT id,timestamp,event_type,details FROM incident_timeline
            WHERE app_id=? AND incident_id=? ORDER BY id LIMIT ? OFFSET ?""",
            (app_id, incident_id, limit, offset)).fetchall()
    return [{"id": r[0], "timestamp": r[1], "event_type": r[2], "details": json.loads(r[3])} for r in rows]


@router.get("/apps/{app_id}/metrics")
def metrics(app_id: Id, db: Scoped) -> dict:
    try:
        _, recent, _ = windows(db, app_id, datetime.now(UTC), DetectorSettings())
    except ValueError:
        raise HTTPException(409, "telemetry_window_limit")
    return aggregate(recent)


@router.post("/apps/{app_id}/detectors/run")
def run_detectors(app_id: Id, db: Scoped) -> dict:
    try:
        return execute(db, app_id)
    except ValueError:
        raise HTTPException(409, "telemetry_window_limit")


def require_operator(app_id: Id, db: Database, secret: Annotated[str, Depends(admin_secret)],
                     token: Annotated[str, Depends(credential)]) -> Store:
    operator = os.getenv("SENTINEL_OPERATOR_TOKEN", "")
    if not token_pattern.fullmatch(operator) or secrets.compare_digest(operator, secret):
        raise HTTPException(503, "operator_auth_unavailable")
    if not secrets.compare_digest(token, operator):
        raise unauthorized()
    with db.connect() as conn:
        if conn.execute("SELECT 1 FROM applications WHERE token_hash=?", (digest(token),)).fetchone():
            raise HTTPException(503, "operator_auth_unavailable")
    return db


OperatorScoped = Annotated[Store, Depends(require_operator)]


@router.post("/apps/{app_id}/incidents/{incident_id}/investigations", status_code=201)
async def start_investigation(app_id: Id, incident_id: Id, db: OperatorScoped) -> dict:
    mode = os.getenv("SENTINEL_INVESTIGATOR_PROVIDER", "mock")
    if mode == "mock":
        provider = DemoProvider()
    elif mode == "openai":
        provider = OpenAIProvider()
    elif mode == "groq":
        provider = GroqProvider()
    else:
        raise HTTPException(503, "provider_unavailable")
    return await investigate(db, app_id, incident_id, provider)


@router.get("/apps/{app_id}/investigations/{investigation_id}")
def investigation_status(app_id: Id, investigation_id: Id, db: Scoped) -> dict:
    result = get_investigation(db, app_id, investigation_id)
    if result is None:
        raise HTTPException(404, "investigation_not_found")
    return {k: result[k] for k in ("investigation_id", "incident_id", "app_id", "status",
                                   "started_at", "completed_at", "error")}


@router.get("/apps/{app_id}/investigations/{investigation_id}/report")
def investigation_report(app_id: Id, investigation_id: Id, db: Scoped) -> dict:
    result = get_investigation(db, app_id, investigation_id)
    if result is None:
        raise HTTPException(404, "investigation_not_found")
    return result


@router.get("/apps/{app_id}/investigations/{investigation_id}/proposal")
def investigation_proposal(app_id: Id, investigation_id: Id, db: Scoped) -> dict:
    result = get_investigation(db, app_id, investigation_id)
    if result is None:
        raise HTTPException(404, "investigation_not_found")
    if result["proposal"] is None:
        raise HTTPException(404, "proposal_not_found")
    return result["proposal"]


class ReplayRequest(StrictModel):
    investigation_id: Id
    input_ids: list[Id] = Field(min_length=1, max_length=200)


def replay_adapter(app_id: Id, body: ReplayRequest, db: OperatorScoped):
    with db.connect() as conn:
        kinds = set()
        for input_id in set(body.input_ids):
            row = conn.execute("SELECT payload FROM replay_inputs WHERE app_id=? AND replay_case_id=?",
                               (app_id, input_id)).fetchone()
            if not row:
                raise Conflict("unknown_replay_input")
            kinds.add(json.loads(row[0])["task"] == "rag")
    if kinds == {False}:
        return ArithmeticAdapter()
    if kinds != {True}:
        raise Conflict("mixed_replay_workload")
    from .replay.target import TargetAdapterBridge
    try:
        return TargetAdapterBridge()
    except (ImportError, OSError, ValueError, KeyError):
        raise HTTPException(503, "target_adapter_unavailable") from None


@router.post("/apps/{app_id}/incidents/{incident_id}/replays", status_code=201)
async def start_replay(app_id: Id, incident_id: Id, body: ReplayRequest, db: OperatorScoped,
                       adapter=Depends(replay_adapter)) -> dict:
    return await execute_replay(db, app_id, incident_id, body.investigation_id,
                                body.input_ids, adapter)


def replay_or_404(db: Store, app_id: str, replay_id: str) -> dict:
    result = get_replay(db, app_id, replay_id)
    if result is None:
        raise HTTPException(404, "replay_not_found")
    return result


@router.get("/apps/{app_id}/replays/{replay_id}")
def replay_status(app_id: Id, replay_id: Id, db: Scoped) -> dict:
    result = replay_or_404(db, app_id, replay_id)
    return {k: result[k] for k in ("app_id", "replay_id", "incident_id", "investigation_id",
                                    "status", "started_at", "completed_at", "error", "mode")}


@router.get("/apps/{app_id}/replays/{replay_id}/report")
def replay_report(app_id: Id, replay_id: Id, db: Scoped) -> dict:
    return replay_or_404(db, app_id, replay_id)


@router.get("/apps/{app_id}/replays/{replay_id}/metrics")
def replay_metrics(app_id: Id, replay_id: Id, db: Scoped) -> dict:
    result = replay_or_404(db, app_id, replay_id)
    if result["report"] is None:
        raise HTTPException(404, "replay_report_unavailable")
    return {k: result["report"][k] for k in ("baseline_metrics", "candidate_metrics", "quality")}


@router.get("/apps/{app_id}/replays/{replay_id}/decision")
def replay_decision(app_id: Id, replay_id: Id, db: Scoped) -> dict:
    result = replay_or_404(db, app_id, replay_id)
    if result["report"] is None:
        raise HTTPException(404, "replay_report_unavailable")
    return {k: result["report"][k] for k in ("passed", "gates")}


class ApprovalRequest(StrictModel):
    investigation_id: Id
    replay_id: Id
    decision: Literal["approve", "reject"]
    actor: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9._@-]+$")


class VerificationEvidence(StrictModel):
    traffic_origin: Literal["production", "demo", "replay"]
    quality_passed: bool


@router.post("/apps/{app_id}/telemetry/{event_id}/verification-evidence")
def submit_verification_evidence(app_id: Id, event_id: Id, body: VerificationEvidence, db: Scoped) -> dict:
    register_evidence(db, app_id, event_id, body.traffic_origin, body.quality_passed)
    return {"event_id": event_id, "status": "recorded"}


@router.post("/apps/{app_id}/incidents/{incident_id}/remediations")
def approve_remediation(app_id: Id, incident_id: Id, body: ApprovalRequest, db: OperatorScoped) -> dict:
    remediation_id = decide_remediation(db, app_id, incident_id, body.investigation_id,
                                        body.replay_id, body.decision, body.actor)
    return get_remediation(db, app_id, remediation_id)


def remediation_or_404(db: Store, app_id: str, remediation_id: str) -> dict:
    result = get_remediation(db, app_id, remediation_id)
    if result is None:
        raise HTTPException(404, "remediation_not_found")
    return result


@router.get("/apps/{app_id}/remediations/{remediation_id}")
def remediation_status(app_id: Id, remediation_id: Id, db: Scoped) -> dict:
    result = remediation_or_404(db, app_id, remediation_id)
    return {k: result[k] for k in ("app_id", "remediation_id", "incident_id", "decision",
                                   "state", "approved_at", "completed_at", "failure_reason")}


@router.get("/apps/{app_id}/remediations/{remediation_id}/report")
def remediation_report(app_id: Id, remediation_id: Id, db: Scoped) -> dict:
    return remediation_or_404(db, app_id, remediation_id)


@router.get("/apps/{app_id}/remediations/{remediation_id}/metrics")
def remediation_metrics(app_id: Id, remediation_id: Id, db: Scoped) -> dict:
    result = remediation_or_404(db, app_id, remediation_id)
    return {"baseline": result["baseline"], "live_metrics": result["live_metrics"],
            "thresholds": result["thresholds"], "adoption": result["adoption"]}


@router.get("/apps/{app_id}/remediations/{remediation_id}/rollback")
def remediation_rollback(app_id: Id, remediation_id: Id, db: Scoped) -> dict:
    result = remediation_or_404(db, app_id, remediation_id)
    adoption = [x for x in result["events"] if x["event_type"] == "rollback_adopted"]
    return {"rollback_version": result["rollback_version"], "reason": result["rollback_reason"],
            "adoption": adoption[-1]["details"] if adoption else None}
