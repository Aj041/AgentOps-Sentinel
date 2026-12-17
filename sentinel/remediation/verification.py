"""Transactional live verification and automatic versioned rollback."""
import json
import math
import sqlite3
import logging
from datetime import UTC, datetime

from sentinel.models import Config, Event, Settings
from sentinel.replay.repository import transition
from sentinel.store import Conflict, Store

logger = logging.getLogger("sentinel")


def register_evidence(store: Store, app_id: str, event_id: str, origin: str, quality_passed: bool) -> None:
    if origin not in ("production", "demo", "replay") or type(quality_passed) is not bool:
        raise ValueError("invalid_evidence")
    with store.connect(write=True) as db:
        if not db.execute("SELECT 1 FROM telemetry WHERE app_id=? AND event_id=?", (app_id, event_id)).fetchone():
            raise Conflict("unknown_event")
        previous = db.execute("""SELECT traffic_origin,quality_passed FROM live_verification_evidence
                               WHERE app_id=? AND event_id=?""", (app_id, event_id)).fetchone()
        if previous:
            if previous == (origin, int(quality_passed)):
                return
            raise Conflict("evidence_conflict")
        db.execute("INSERT INTO live_verification_evidence VALUES (?,?,?,?)", (app_id, event_id, origin, quality_passed))


def tick(store: Store, app_id: str, remediation_id: str, *, now: datetime | None = None,
         min_samples: int = 50) -> str:
    now = now or datetime.now(UTC)
    if now.tzinfo is None or now.utcoffset().total_seconds() != 0 or not 1 <= min_samples <= 1000:
        raise ValueError("invalid verification settings")
    timestamp = now.isoformat().replace("+00:00", "Z")
    with store.connect(write=True) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM remediations WHERE app_id=? AND remediation_id=?",
                         (app_id, remediation_id)).fetchone()
        if not row:
            raise ValueError("unknown_remediation")
        state = row["state"]
        if state not in ("WAITING_FOR_ADOPTION", "INSUFFICIENT_DATA", "VERIFYING"):
            return state
        active = db.execute("SELECT version FROM active_configs WHERE app_id=?", (app_id,)).fetchone()
        incident_state = db.execute("SELECT state FROM incidents WHERE app_id=? AND incident_id=?",
                                    (app_id, row["incident_id"])).fetchone()[0]
        reason = None
        if not active or active[0] != row["applied_version"]:
            reason = "active_version_changed"
            state = "ROLLBACK_FAILED"
        origin = "demo" if row["mode"] == "mock" else "production"
        after = datetime.fromisoformat(row["approved_at"]).isoformat(timespec="microseconds")
        end = now.isoformat(timespec="microseconds")
        records = db.execute("""SELECT t.payload,q.quality_passed FROM telemetry t
            JOIN live_verification_evidence q ON t.app_id=q.app_id AND t.event_id=q.event_id
            WHERE t.app_id=? AND t.config_version=? AND t.timestamp>=? AND t.timestamp<=?
            AND q.traffic_origin=? ORDER BY t.timestamp,t.event_id LIMIT 1001""",
            (app_id, row["applied_version"], after, end, origin)).fetchall()
        if len(records) > 1000:
            reason = "verification_window_limit"
        events = [Event.model_validate_json(r[0]) for r in records[:1000]]
        adoption = json.loads(row["adoption"])
        if events and not adoption:
            adoption = {"timestamp": events[0].timestamp, "event_id": events[0].event_id}
        metrics = {}
        if events:
            values = sorted(e.latency_ms for e in events)
            n = len(events)
            completed = sum(e.task_completed for e in events)
            costs = [e.estimated_cost for e in events]
            metrics = {"samples": n, "p50_ms": values[math.ceil(n*.5)-1],
                       "p95_ms": values[math.ceil(n*.95)-1],
                       "tokens_per_completed_task": sum(e.tokens_in+e.tokens_out for e in events)/completed if completed else None,
                       "success_rate": sum(e.status=="ok" for e in events)/n,
                       "completion_rate": completed/n, "cache_hit_rate": sum(e.cache_hit for e in events)/n,
                       "rate_limit_frequency": sum(e.error_category=="rate_limit" for e in events)/n,
                       "quality_rate": sum(r[1] for r in records[:1000])/n,
                       "estimated_aggregate_cost": sum(costs) if all(c is not None for c in costs) else None,
                       "event_ids": [e.event_id for e in events]}
        baseline = json.loads(row["baseline"])
        policy = json.loads(row["thresholds"])
        applied = Config.model_validate_json(db.execute(
            "SELECT payload FROM config_versions WHERE app_id=? AND version=?",
            (app_id, row["applied_version"])).fetchone()[0])
        breached = any(e.iterations > applied.agent.max_iterations or
                       e.tokens_in + e.tokens_out > applied.agent.token_budget for e in events)
        if events:
            metrics["gates"] = {
                "sample_count": len(events) >= min_samples,
                "quality": metrics["quality_rate"] == 1,
                "runtime_limits": not breached,
                "completion": metrics["completion_rate"] >= baseline["completion_rate"] - policy["completion_drop"],
            }
        if not reason and (breached or (events and metrics["quality_rate"] < 1)):
            reason = "safety_violation"
        if not reason and len(events) >= min_samples:
            category = db.execute("SELECT category FROM incidents WHERE app_id=? AND incident_id=?",
                                  (app_id, row["incident_id"])).fetchone()[0]
            good = metrics["completion_rate"] >= baseline["completion_rate"] - policy["completion_drop"]
            if category == "latency":
                metrics["gates"]["latency"] = baseline["p95_ms"] > 0 and metrics["p95_ms"] <= baseline["p95_ms"] * (1-policy["latency_improvement"])
                good = good and metrics["gates"]["latency"]
                if applied.cache.enabled:
                    metrics["gates"]["cache_hit_rate"] = metrics["cache_hit_rate"] >= policy["cache_hit_rate"]
                    good = good and metrics["gates"]["cache_hit_rate"]
            elif category == "runaway":
                prev, curr = baseline["tokens_per_completed_task"], metrics["tokens_per_completed_task"]
                metrics["gates"]["token_reduction"] = prev is not None and prev > 0 and curr is not None and curr <= prev*(1-policy["token_reduction"])
                good = good and metrics["gates"]["token_reduction"]
            elif category == "rate_limit":
                metrics["gates"]["provider_success"] = metrics["success_rate"] >= policy["success_rate"] and metrics["success_rate"] > baseline["success_rate"]
                good = good and metrics["gates"]["provider_success"]
            else:
                good = False
            if good:
                if incident_state == "APPLIED":
                    transition(db, app_id, row["incident_id"], "APPLIED", "VERIFYING", timestamp)
                transition(db, app_id, row["incident_id"], "VERIFYING", "RESOLVED", timestamp)
                state = "PASSED"
            else:
                reason = "verification_failed"
        if not reason and state != "PASSED":
            if now >= datetime.fromisoformat(row["verification_deadline"]):
                reason = "verification_timeout"
            else:
                state = "INSUFFICIENT_DATA" if events else "WAITING_FOR_ADOPTION"
                if events and incident_state == "APPLIED":
                    transition(db, app_id, row["incident_id"], "APPLIED", "VERIFYING", timestamp)
        rollback_version = None
        if reason and state != "ROLLBACK_FAILED":
            old = Config.model_validate_json(db.execute("SELECT payload FROM config_versions WHERE app_id=? AND version=?",
                                                       (app_id, row["previous_version"])).fetchone()[0])
            restored = Config(**old.model_dump(include=set(Settings.model_fields)),
                              version=row["applied_version"]+1, parent_version=row["applied_version"],
                              applied_by="rollback")
            db.execute("INSERT INTO config_versions VALUES (?,?,?,?)",
                       (app_id, restored.version, row["applied_version"], restored.model_dump_json()))
            changed = db.execute("UPDATE active_configs SET version=? WHERE app_id=? AND version=?",
                                 (restored.version, app_id, row["applied_version"]))
            if changed.rowcount != 1:
                raise RuntimeError("rollback conflict")
            if incident_state == "APPLIED":
                transition(db, app_id, row["incident_id"], "APPLIED", "ROLLED_BACK", timestamp)
            else:
                transition(db, app_id, row["incident_id"], "VERIFYING", "ROLLED_BACK", timestamp)
            rollback_version = restored.version
            state = "TIMED_OUT" if reason == "verification_timeout" else "FAILED"
        elif state == "ROLLBACK_FAILED":
            transition(db, app_id, row["incident_id"], incident_state, "REVIEW_REQUIRED", timestamp)
        terminal = state in ("PASSED", "FAILED", "TIMED_OUT", "ROLLBACK_FAILED")
        db.execute("""UPDATE remediations SET state=?,adoption=?,live_metrics=?,rollback_version=?,
            rollback_reason=?,completed_at=?,failure_reason=? WHERE app_id=? AND remediation_id=?""",
            (state, json.dumps(adoption), json.dumps(metrics), rollback_version, reason,
             timestamp if terminal else None, reason, app_id, remediation_id))
        db.execute("""INSERT INTO remediation_events(app_id,remediation_id,timestamp,event_type,details)
            VALUES (?,?,?,?,?)""", (app_id, remediation_id, timestamp, "verification",
                                      json.dumps({"state": state, "reason": reason})))
        return state


def observe_rollback_adoption(store: Store, app_id: str, remediation_id: str) -> bool:
    with store.connect(write=True) as db:
        row = db.execute("""SELECT rollback_version,completed_at,mode FROM remediations
            WHERE app_id=? AND remediation_id=?""", (app_id, remediation_id)).fetchone()
        if not row or row[0] is None:
            return False
        if db.execute("""SELECT 1 FROM remediation_events WHERE app_id=? AND remediation_id=?
            AND event_type='rollback_adopted'""", (app_id, remediation_id)).fetchone():
            return True
        after = datetime.fromisoformat(row[1]).isoformat(timespec="microseconds")
        origin = "demo" if row[2] == "mock" else "production"
        event = db.execute("""SELECT t.event_id,t.timestamp FROM telemetry t
            JOIN live_verification_evidence q ON q.app_id=t.app_id AND q.event_id=t.event_id
            WHERE t.app_id=? AND t.config_version=? AND t.timestamp>=? AND q.traffic_origin=?
            ORDER BY t.timestamp,t.event_id LIMIT 1""", (app_id, row[0], after, origin)).fetchone()
        if not event:
            return False
        db.execute("""INSERT INTO remediation_events(app_id,remediation_id,timestamp,event_type,details)
            VALUES (?,?,?,'rollback_adopted',?)""", (app_id, remediation_id,
            datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            json.dumps({"event_id": event[0], "timestamp": event[1], "config_version": row[0]})))
        return True


def sweep(store: Store) -> int:
    with store.connect() as db:
        active = db.execute("""SELECT app_id,remediation_id FROM remediations
            WHERE state IN ('WAITING_FOR_ADOPTION','INSUFFICIENT_DATA','VERIFYING')
            ORDER BY verification_deadline LIMIT 100""").fetchall()
        restored = db.execute("""SELECT r.app_id,r.remediation_id FROM remediations r
            WHERE r.rollback_version IS NOT NULL AND NOT EXISTS
            (SELECT 1 FROM remediation_events e WHERE e.app_id=r.app_id AND
            e.remediation_id=r.remediation_id AND e.event_type='rollback_adopted')
            ORDER BY r.completed_at DESC LIMIT 100""").fetchall()
    for app_id, remediation_id in active:
        try:
            tick(store, app_id, remediation_id)
        except Exception:
            logger.error("remediation_verification_failed",
                         extra={"fields": {"app_id": app_id, "remediation_id": remediation_id}})
            try:
                mark_processing_failure(store, app_id, remediation_id)
            except Exception:
                try:
                    mark_unrestorable(store, app_id, remediation_id)
                except Exception:
                    logger.error("remediation_failure_persistence_unavailable",
                                 extra={"fields": {"app_id": app_id, "remediation_id": remediation_id}})
    for app_id, remediation_id in restored:
        try:
            observe_rollback_adoption(store, app_id, remediation_id)
        except Exception:
            logger.error("rollback_adoption_check_failed",
                         extra={"fields": {"app_id": app_id, "remediation_id": remediation_id}})
    return len(active)


def mark_processing_failure(store: Store, app_id: str, remediation_id: str) -> None:
    timestamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    with store.connect(write=True) as db:
        row = db.execute("""SELECT incident_id,state,previous_version,applied_version FROM remediations WHERE app_id=? AND remediation_id=?""",
                         (app_id, remediation_id)).fetchone()
        if not row or row[1] not in ("WAITING_FOR_ADOPTION", "INSUFFICIENT_DATA", "VERIFYING"):
            return
        incident = db.execute("SELECT state FROM incidents WHERE app_id=? AND incident_id=?",
                              (app_id, row[0])).fetchone()
        active = db.execute("SELECT version FROM active_configs WHERE app_id=?", (app_id,)).fetchone()
        restored_version = None
        if active and active[0] == row[3] and incident and incident[0] in ("APPLIED", "VERIFYING"):
            old = Config.model_validate_json(db.execute(
                "SELECT payload FROM config_versions WHERE app_id=? AND version=?", (app_id, row[2])).fetchone()[0])
            restored = Config(**old.model_dump(include=set(Settings.model_fields)), version=row[3]+1,
                              parent_version=row[3], applied_by="rollback")
            db.execute("INSERT INTO config_versions VALUES (?,?,?,?)",
                       (app_id, restored.version, row[3], restored.model_dump_json()))
            db.execute("UPDATE active_configs SET version=? WHERE app_id=? AND version=?",
                       (restored.version, app_id, row[3]))
            transition(db, app_id, row[0], incident[0], "ROLLED_BACK", timestamp)
            restored_version = restored.version
            state = "FAILED"
        else:
            if incident and incident[0] in ("APPLIED", "VERIFYING"):
                transition(db, app_id, row[0], incident[0], "REVIEW_REQUIRED", timestamp)
            state = "ROLLBACK_FAILED"
        db.execute("""UPDATE remediations SET state=?,completed_at=?,
            failure_reason='verification_processing_failure',rollback_reason='verification_processing_failure',
            rollback_version=? WHERE app_id=? AND remediation_id=?""",
            (state, timestamp, restored_version, app_id, remediation_id))
        db.execute("""INSERT INTO remediation_events(app_id,remediation_id,timestamp,event_type,details)
            VALUES (?,?,?,'processing_failed',?)""", (app_id, remediation_id, timestamp,
            json.dumps({"reason": "verification_processing_failure"})))


def mark_unrestorable(store: Store, app_id: str, remediation_id: str) -> None:
    timestamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    with store.connect(write=True) as db:
        row = db.execute("SELECT incident_id,state FROM remediations WHERE app_id=? AND remediation_id=?",
                         (app_id, remediation_id)).fetchone()
        if not row or row[1] not in ("WAITING_FOR_ADOPTION", "INSUFFICIENT_DATA", "VERIFYING"):
            return
        incident = db.execute("SELECT state FROM incidents WHERE app_id=? AND incident_id=?",
                              (app_id, row[0])).fetchone()
        if incident and incident[0] in ("APPLIED", "VERIFYING"):
            transition(db, app_id, row[0], incident[0], "REVIEW_REQUIRED", timestamp)
        db.execute("""UPDATE remediations SET state='ROLLBACK_FAILED',completed_at=?,
            failure_reason='rollback_failed',rollback_reason='rollback_failed'
            WHERE app_id=? AND remediation_id=?""", (timestamp, app_id, remediation_id))
        db.execute("""INSERT INTO remediation_events(app_id,remediation_id,timestamp,event_type,details)
            VALUES (?,?,?,'rollback_failed',?)""", (app_id, remediation_id, timestamp,
                                                    json.dumps({"reason": "rollback_failed"})))
