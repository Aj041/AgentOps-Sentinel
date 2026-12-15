"""Persistent, application-scoped incidents and lifecycle transitions."""
import json
import sqlite3
from uuid import uuid4

from .store import Conflict, Store

TRANSITIONS = {
    "DETECTED": {"INVESTIGATING", "REVIEW_REQUIRED", "REJECTED"},
    "INVESTIGATING": {"PROPOSED", "REVIEW_REQUIRED", "RESOLVED", "REJECTED"},
    "PROPOSED": {"REPLAYED", "REVIEW_REQUIRED", "REJECTED"},
    "REPLAYED": {"AWAITING_APPROVAL", "REVIEW_REQUIRED", "REJECTED"},
    "AWAITING_APPROVAL": {"APPLIED", "REJECTED", "REVIEW_REQUIRED"},
    "APPLIED": {"VERIFYING", "ROLLED_BACK", "REVIEW_REQUIRED"},
    "VERIFYING": {"RESOLVED", "ROLLED_BACK", "REVIEW_REQUIRED"},
    "REVIEW_REQUIRED": {"INVESTIGATING", "REJECTED", "RESOLVED"},
    "RESOLVED": set(), "ROLLED_BACK": set(), "REJECTED": set(),
}


def record(store: Store, app_id: str, category: str, context: str, config_version: int,
           timestamp: str, evidence: list[str], baseline: dict, observed: dict,
           thresholds: dict, summary: str, severity: str = "warning") -> tuple[str, str]:
    if not evidence:
        raise ValueError("incident requires evidence")
    with store.connect(write=True) as db:
        row = db.execute("""SELECT incident_id FROM incidents WHERE app_id=? AND category=?
            AND context=? AND state NOT IN ('RESOLVED','ROLLED_BACK','REJECTED')""",
                         (app_id, category, context)).fetchone()
        action = "updated" if row else "created"
        incident_id = row[0] if row else str(uuid4())
        if not row:
            db.execute("""INSERT INTO incidents VALUES (?, ?, ?, ?, ?, 'DETECTED', ?, ?,
                ?, ?, ?, ?, ?, 0)""", (app_id, incident_id, category, context, severity,
                timestamp, timestamp, config_version, json.dumps(baseline), json.dumps(observed),
                json.dumps(thresholds), summary))
        new_count = 0
        for event_id in set(evidence):
            new_count += db.execute("""INSERT INTO incident_evidence VALUES (?, ?, ?)
                ON CONFLICT(app_id,incident_id,event_id) DO NOTHING""",
                                    (app_id, incident_id, event_id)).rowcount
        if new_count:
            db.execute("""UPDATE incidents SET occurrence_count=occurrence_count+?,
                last_occurrence_at=MAX(last_occurrence_at,?), observed=?, baseline=?,
                thresholds=?, summary=? WHERE app_id=? AND incident_id=?""",
                (new_count, timestamp, json.dumps(observed), json.dumps(baseline),
                 json.dumps(thresholds), summary, app_id, incident_id))
            db.execute("""INSERT INTO incident_timeline(app_id,incident_id,timestamp,event_type,details)
                VALUES (?,?,?,?,?)""", (app_id, incident_id, timestamp, action,
                                         json.dumps({"new_evidence": new_count})))
        else:
            db.execute("""UPDATE incidents SET observed=?, baseline=?, thresholds=?, summary=?
                          WHERE app_id=? AND incident_id=?""",
                       (json.dumps(observed), json.dumps(baseline), json.dumps(thresholds),
                        summary, app_id, incident_id))
        return incident_id, action if new_count else "unchanged"


def transition(store: Store, app_id: str, incident_id: str, target: str, timestamp: str) -> None:
    with store.connect(write=True) as db:
        row = db.execute("SELECT state FROM incidents WHERE app_id=? AND incident_id=?",
                         (app_id, incident_id)).fetchone()
        if not row:
            raise Conflict("unknown_incident")
        if target not in TRANSITIONS[row[0]]:
            raise Conflict("invalid_transition")
        db.execute("UPDATE incidents SET state=? WHERE app_id=? AND incident_id=?",
                   (target, app_id, incident_id))
        db.execute("""INSERT INTO incident_timeline(app_id,incident_id,timestamp,event_type,details)
            VALUES (?,?,?,?,?)""", (app_id, incident_id, timestamp, "transition",
                                     json.dumps({"from": row[0], "to": target})))


def detail(store: Store, app_id: str, incident_id: str) -> dict | None:
    with store.connect() as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM incidents WHERE app_id=? AND incident_id=?",
                         (app_id, incident_id)).fetchone()
        if not row:
            return None
        result = dict(row)
        for key in ("baseline", "observed", "thresholds"):
            result[key] = json.loads(result[key])
        result["event_ids"] = [r[0] for r in db.execute(
            "SELECT event_id FROM incident_evidence WHERE app_id=? AND incident_id=? ORDER BY event_id",
            (app_id, incident_id))]
        return result
