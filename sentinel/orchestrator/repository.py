"""Investigation records and atomic lifecycle changes."""
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sentinel.store import Conflict, Store


def timestamp() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def recover(store: Store, app_id: str, now: str | None = None) -> int:
    now = now or timestamp()
    with store.connect(write=True) as db:
        rows = db.execute("""SELECT investigation_id, incident_id FROM investigations
            WHERE app_id=? AND status='RUNNING' AND expires_at IS NOT NULL
            AND julianday(expires_at) <= julianday(?)""", (app_id, now)).fetchall()
        for investigation_id, incident_id in rows:
            db.execute("""UPDATE investigations SET status='FAILED', completed_at=?,
                error='interrupted', proposal=NULL WHERE app_id=? AND investigation_id=?
                AND status='RUNNING'""", (now, app_id, investigation_id))
            payload = json.dumps({"reason": "execution_expired"})
            db.execute("""INSERT INTO investigation_events(app_id,investigation_id,timestamp,event_type,payload)
                VALUES (?,?,?,'recovered',?)""", (app_id, investigation_id, now, payload))
            changed = db.execute("""UPDATE incidents SET state='REVIEW_REQUIRED'
                WHERE app_id=? AND incident_id=? AND state='INVESTIGATING'""", (app_id, incident_id))
            if changed.rowcount:
                db.execute("""INSERT INTO incident_timeline(app_id,incident_id,timestamp,event_type,details)
                    VALUES (?,?,?,'transition',?)""", (app_id, incident_id, now,
                    json.dumps({"from": "INVESTIGATING", "to": "REVIEW_REQUIRED", "reason": "execution_expired"})))
        return len(rows)


def start(store: Store, app_id: str, incident_id: str, provider: str, model: str,
          *, owner_id: str | None = None, duration: float = 90) -> str:
    recover(store, app_id)
    investigation_id = str(uuid4())
    now = timestamp()
    expires = (datetime.fromisoformat(now) + timedelta(seconds=duration)).isoformat().replace("+00:00", "Z")
    with store.connect(write=True) as db:
        row = db.execute("SELECT state FROM incidents WHERE app_id=? AND incident_id=?",
                         (app_id, incident_id)).fetchone()
        if not row:
            raise Conflict("unknown_incident")
        if row[0] != "DETECTED":
            raise Conflict("investigation_not_available")
        evidence = [r[0] for r in db.execute("""SELECT event_id FROM incident_evidence
                    WHERE app_id=? AND incident_id=? ORDER BY event_id""", (app_id, incident_id))]
        db.execute("""INSERT INTO investigations(app_id, investigation_id, incident_id, status,
                   started_at, provider, model, owner_id, expires_at, evidence)
                   VALUES (?,?,?,'RUNNING',?,?,?,?,?,?)""",
                   (app_id, investigation_id, incident_id, now, provider, model, owner_id or str(uuid4()),
                    expires, json.dumps(evidence)))
        db.execute("UPDATE incidents SET state='INVESTIGATING' WHERE app_id=? AND incident_id=?",
                   (app_id, incident_id))
        db.execute("""INSERT INTO incident_timeline(app_id,incident_id,timestamp,event_type,details)
                   VALUES (?,?,?,'transition',?)""", (app_id, incident_id, now,
                   json.dumps({"from": "DETECTED", "to": "INVESTIGATING", "investigation_id": investigation_id})))
    return investigation_id


def add_event(store: Store, app_id: str, investigation_id: str, event_type: str, payload: dict,
              owner_id: str | None = None) -> None:
    with store.connect(write=True) as db:
        row = db.execute("""SELECT 1 FROM investigations WHERE app_id=? AND investigation_id=?
            AND status='RUNNING' AND owner_id=? AND julianday(expires_at)>julianday(?)""",
            (app_id, investigation_id, owner_id, timestamp())).fetchone()
        if not row:
            raise Conflict("investigation_not_available")
        db.execute("""INSERT INTO investigation_events(app_id,investigation_id,timestamp,event_type,payload)
                   VALUES (?,?,?,?,?)""", (app_id, investigation_id, timestamp(),
                                             event_type, json.dumps(payload)))


def get(store: Store, app_id: str, investigation_id: str) -> dict | None:
    recover(store, app_id)
    with store.connect() as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM investigations WHERE app_id=? AND investigation_id=?",
                         (app_id, investigation_id)).fetchone()
        if row is None:
            return None
        report = dict(row)
        report.pop("owner_id", None)
        report.pop("expires_at", None)
        for field in ("evidence", "hypotheses", "tool_history", "proposal"):
            report[field] = json.loads(report[field]) if report[field] is not None else None
        report["events"] = [{"timestamp": r[0], "event_type": r[1], "payload": json.loads(r[2])}
                            for r in db.execute("""SELECT timestamp,event_type,payload FROM investigation_events
                            WHERE app_id=? AND investigation_id=? ORDER BY id""", (app_id, investigation_id))]
        # A missing usage response is not evidence of zero consumption. Preserve
        # the known per-attempt counts in events, but expose unknown totals as null.
        started = {event["payload"]["attempt"] for event in report["events"]
                   if event["event_type"] == "inference_started"}
        reported = {event["payload"]["attempt"] for event in report["events"]
                    if event["event_type"] == "inference_completed"}
        if started - reported:
            report["input_tokens"] = None
            report["output_tokens"] = None
        return report


def finish(store: Store, app_id: str, investigation_id: str, *, success: bool,
           evidence: list, hypotheses: list, history: list, proposal: dict | None,
           input_tokens: int, output_tokens: int, duration_ms: float, error: str | None,
           owner_id: str | None = None) -> None:
    now = timestamp()
    with store.connect(write=True) as db:
        row = db.execute("""SELECT incident_id,status FROM investigations
                            WHERE app_id=? AND investigation_id=? AND owner_id=?
                            AND julianday(expires_at)>julianday(?)""",
                         (app_id, investigation_id, owner_id, now)).fetchone()
        if not row or row[1] != "RUNNING":
            raise Conflict("investigation_not_available")
        if success:
            current = db.execute("SELECT version FROM active_configs WHERE app_id=?", (app_id,)).fetchone()
            if not proposal or current != (proposal["config_version"],):
                success, error, proposal = False, "stale_config", None
        target = "PROPOSED" if success else "REVIEW_REQUIRED"
        db.execute("""UPDATE investigations SET status=?, completed_at=?, evidence=?, hypotheses=?,
            tool_history=?, proposal=?, input_tokens=?, output_tokens=?, duration_ms=?, error=?
            WHERE app_id=? AND investigation_id=?""",
            ("COMPLETED" if success else "FAILED", now, json.dumps(evidence), json.dumps(hypotheses),
             json.dumps(history), json.dumps(proposal) if proposal else None, input_tokens,
             output_tokens, duration_ms, error, app_id, investigation_id))
        changed = db.execute("""UPDATE incidents SET state=? WHERE app_id=? AND incident_id=?
                             AND state='INVESTIGATING'""", (target, app_id, row[0]))
        if changed.rowcount != 1:
            raise Conflict("incident_state_changed")
        db.execute("""INSERT INTO incident_timeline(app_id,incident_id,timestamp,event_type,details)
            VALUES (?,?,?,'transition',?)""",
            (app_id, row[0], now, json.dumps({"from": "INVESTIGATING", "to": target})))
