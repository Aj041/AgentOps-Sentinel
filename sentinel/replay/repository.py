"""Atomic replay lifecycle, evidence and recovery."""
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sentinel.incidents import TRANSITIONS
from sentinel.models import ReplayInput, Settings
from pydantic import TypeAdapter
from pydantic import ValidationError
from sentinel.store import Conflict, Store
from .models import Policy


def now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def transition(db, app_id, incident_id, expected, target, timestamp, **references):
    if target not in TRANSITIONS[expected]:
        raise Conflict("invalid_transition")
    row = db.execute("""UPDATE incidents SET state=? WHERE app_id=? AND incident_id=? AND state=?""",
                     (target, app_id, incident_id, expected))
    if row.rowcount != 1:
        raise Conflict("incident_state_changed")
    db.execute("""INSERT INTO incident_timeline(app_id,incident_id,timestamp,event_type,details)
        VALUES (?,?,?,'transition',?)""",
        (app_id, incident_id, timestamp, json.dumps({"from": expected, "to": target, **references})))


def recover(store: Store, app_id: str, at: str | None = None) -> int:
    at = at or now()
    with store.connect(write=True) as db:
        rows = db.execute("""SELECT replay_id,incident_id FROM replays WHERE app_id=?
            AND status='RUNNING' AND julianday(expires_at)<=julianday(?)""", (app_id, at)).fetchall()
        for replay_id, incident_id in rows:
            db.execute("""UPDATE replays SET status='FAILED',completed_at=?,error='interrupted'
                          WHERE app_id=? AND replay_id=? AND status='RUNNING'""", (at, app_id, replay_id))
            db.execute("INSERT INTO replay_events(app_id,replay_id,timestamp,event_type,details) VALUES (?,?,?,'recovered',?)",
                       (app_id, replay_id, at, json.dumps({"reason": "execution_expired"})))
            state = db.execute("SELECT state FROM incidents WHERE app_id=? AND incident_id=?",
                               (app_id, incident_id)).fetchone()
            if state and state[0] == "PROPOSED":
                transition(db, app_id, incident_id, "PROPOSED", "REVIEW_REQUIRED", at)
        return len(rows)


def start(store: Store, app_id: str, incident_id: str, investigation_id: str,
          ids: list[str], policy: Policy, mode: str, metadata: dict) -> tuple[str, str, Settings, Settings, list[ReplayInput]]:
    recover(store, app_id)
    if not ids or len(ids) > policy.max_samples:
        raise Conflict("invalid_workload")
    replay_id, owner, started = str(uuid4()), str(uuid4()), now()
    expiry = (datetime.fromisoformat(started) + timedelta(seconds=policy.deadline_s)).isoformat()
    with store.connect(write=True) as db:
        incident = db.execute("SELECT state FROM incidents WHERE app_id=? AND incident_id=?", (app_id, incident_id)).fetchone()
        inv = db.execute("""SELECT status,proposal FROM investigations
                            WHERE app_id=? AND incident_id=? AND investigation_id=?""",
                         (app_id, incident_id, investigation_id)).fetchone()
        if not incident or not inv or incident[0] != "PROPOSED" or inv[0] != "COMPLETED" or not inv[1]:
            raise Conflict("proposal_not_eligible")
        if db.execute("SELECT 1 FROM replays WHERE app_id=? AND incident_id=? AND status='RUNNING'",
                      (app_id, incident_id)).fetchone():
            raise Conflict("replay_running")
        try:
            from sentinel.orchestrator.tools import ProposalArgs
            proposal = ProposalArgs.model_validate_json(inv[1]).model_dump(exclude_none=True)
        except (ValueError, ValidationError):
            raise Conflict("invalid_candidate") from None
        for evidence_id in proposal["evidence_ids"]:
            if not db.execute("""SELECT 1 FROM incident_evidence
                WHERE app_id=? AND incident_id=? AND event_id=?""",
                (app_id, incident_id, evidence_id)).fetchone():
                raise Conflict("invalid_candidate")
        row = db.execute("""SELECT c.version,c.payload FROM active_configs a
                            JOIN config_versions c USING(app_id,version) WHERE a.app_id=?""", (app_id,)).fetchone()
        if row is None or row[0] != proposal.get("config_version"):
            raise Conflict("stale_proposal")
        from sentinel.models import Config
        base = Config.model_validate_json(row[1])
        settings = Settings.model_validate(base.model_dump(include=set(Settings.model_fields)))
        candidate_data = settings.model_dump()
        candidate_data.update(proposal["changes"])
        try:
            candidate = Settings.model_validate(candidate_data)
        except ValidationError:
            raise Conflict("invalid_candidate") from None
        if candidate == settings:
            raise Conflict("invalid_candidate")
        cases = []
        for case_id in ids:
            case = db.execute("SELECT payload FROM replay_inputs WHERE app_id=? AND replay_case_id=?",
                              (app_id, case_id)).fetchone()
            if not case:
                raise Conflict("unknown_replay_input")
            cases.append(TypeAdapter(ReplayInput).validate_json(case[0]))
        db.execute("""INSERT INTO replays(app_id,replay_id,incident_id,investigation_id,status,
            owner_id,expires_at,started_at,baseline_version,candidate,input_ids,mode,policy)
            VALUES (?,?,?,?,'RUNNING',?,?,?,?,?,?,?,?)""",
            (app_id, replay_id, incident_id, investigation_id, owner, expiry, started,
             base.version, candidate.model_dump_json(), json.dumps(ids), mode, policy.model_dump_json()))
        db.execute("INSERT INTO replay_events(app_id,replay_id,timestamp,event_type,details) VALUES (?,?,?,'started',?)",
                   (app_id, replay_id, started, json.dumps(metadata)))
    return replay_id, owner, settings, candidate, cases


def event(store: Store, app_id: str, replay_id: str, owner: str, kind: str, details: dict):
    with store.connect(write=True) as db:
        row = db.execute("""SELECT 1 FROM replays WHERE app_id=? AND replay_id=? AND owner_id=?
                            AND status='RUNNING' AND julianday(expires_at)>julianday(?)""",
                         (app_id, replay_id, owner, now())).fetchone()
        if not row:
            raise Conflict("replay_not_available")
        db.execute("INSERT INTO replay_events(app_id,replay_id,timestamp,event_type,details) VALUES (?,?,?,?,?)",
                   (app_id, replay_id, now(), kind, json.dumps(details)))


def finish(store: Store, app_id: str, replay_id: str, owner: str, report: dict | None,
           duration: float, error: str | None = None):
    at = now()
    with store.connect(write=True) as db:
        row = db.execute("""SELECT incident_id,baseline_version FROM replays WHERE app_id=? AND replay_id=?
            AND owner_id=? AND status='RUNNING' AND julianday(expires_at)>julianday(?)""",
                         (app_id, replay_id, owner, at)).fetchone()
        if not row:
            raise Conflict("replay_not_available")
        active = db.execute("SELECT version FROM active_configs WHERE app_id=?", (app_id,)).fetchone()
        if active != (row[1],):
            error, report = "stale_proposal", None
        if error:
            transition(db, app_id, row[0], "PROPOSED", "REVIEW_REQUIRED", at)
            status = "FAILED"
        else:
            transition(db, app_id, row[0], "PROPOSED", "REPLAYED", at, replay_id=replay_id)
            transition(db, app_id, row[0], "REPLAYED",
                       "AWAITING_APPROVAL" if report["passed"] else "REJECTED", at)
            status = "COMPLETED"
        db.execute("""UPDATE replays SET status=?,completed_at=?,report=?,duration_ms=?,error=?
                      WHERE app_id=? AND replay_id=?""",
                   (status, at, json.dumps(report) if report else None, duration, error, app_id, replay_id))
        db.execute("INSERT INTO replay_events(app_id,replay_id,timestamp,event_type,details) VALUES (?,?,?,?,?)",
                   (app_id, replay_id, at, "failed" if error else "completed",
                    json.dumps({"error": error} if error else {"passed": report["passed"]})))


def get(store: Store, app_id: str, replay_id: str) -> dict | None:
    recover(store, app_id)
    with store.connect() as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM replays WHERE app_id=? AND replay_id=?", (app_id, replay_id)).fetchone()
        if not row:
            return None
        result = dict(row)
        result.pop("owner_id")
        result.pop("expires_at")
        for key in ("candidate", "input_ids", "policy", "report"):
            result[key] = json.loads(result[key]) if result[key] else None
        result["events"] = [{"timestamp": r[0], "event_type": r[1], "details": json.loads(r[2])}
            for r in db.execute("SELECT timestamp,event_type,details FROM replay_events WHERE app_id=? AND replay_id=? ORDER BY id",
                                (app_id, replay_id))]
        return result
