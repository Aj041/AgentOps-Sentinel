"""Atomic approval with explicit replay and configuration checks."""
import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sentinel.models import Config, Settings
from sentinel.orchestrator.tools import ProposalArgs
from sentinel.replay.models import Policy
from sentinel.replay.repository import transition
from sentinel.store import Conflict, Store


def decide(store: Store, app_id: str, incident_id: str, investigation_id: str,
           replay_id: str, decision: str, actor: str, *, deadline_s: int = 120) -> str:
    if decision not in ("approve", "reject") or not actor or len(actor) > 100 or not 1 <= deadline_s <= 3600:
        raise ValueError("invalid approval")
    timestamp = datetime.now(UTC)
    now = timestamp.isoformat().replace("+00:00", "Z")
    with store.connect(write=True) as db:
        previous = db.execute("""SELECT remediation_id,decision,incident_id,investigation_id FROM remediations
                              WHERE app_id=? AND replay_id=?""", (app_id, replay_id)).fetchone()
        if previous:
            if previous[1:] == (decision, incident_id, investigation_id):
                return previous[0]
            raise Conflict("approval_conflict")
        incident = db.execute("SELECT state,category FROM incidents WHERE app_id=? AND incident_id=?",
                              (app_id, incident_id)).fetchone()
        inv = db.execute("""SELECT status,proposal FROM investigations WHERE app_id=? AND incident_id=?
                         AND investigation_id=?""", (app_id, incident_id, investigation_id)).fetchone()
        replay = db.execute("""SELECT status,baseline_version,candidate,mode,policy,report
            FROM replays WHERE app_id=? AND incident_id=? AND investigation_id=? AND replay_id=?""",
            (app_id, incident_id, investigation_id, replay_id)).fetchone()
        if not incident or incident[0] != "AWAITING_APPROVAL" or not inv or inv[0] != "COMPLETED" or not inv[1] or not replay:
            raise Conflict("approval_not_eligible")
        proposal = ProposalArgs.model_validate_json(inv[1])
        candidate = Settings.model_validate_json(replay[2])
        policy = Policy.model_validate_json(replay[4])
        if policy != Policy():
            raise Conflict("unsupported_replay_policy")
        report = json.loads(replay[5]) if replay[5] else None
        required = {"sample_count", "quality", "completion", "runtime_limits",
                    {"latency": "latency", "runaway": "token_reduction", "rate_limit": "provider_success"}[incident[1]]}
        gates = report.get("gates", []) if isinstance(report, dict) else []
        if (replay[0] != "COMPLETED" or not report or report.get("passed") is not True or
                not required <= {g.get("name") for g in gates if g.get("passed") is True} or
                not all(g.get("passed") is True for g in gates)):
            raise Conflict("replay_not_passed")
        active = db.execute("""SELECT c.version,c.payload FROM active_configs a
            JOIN config_versions c USING(app_id,version) WHERE a.app_id=?""", (app_id,)).fetchone()
        if not active or active[0] != replay[1] or active[0] != proposal.config_version:
            raise Conflict("stale_proposal")
        baseline_config = Config.model_validate_json(active[1])
        settings = baseline_config.model_dump(include=set(Settings.model_fields))
        settings.update(proposal.changes.model_dump(exclude_none=True, exclude_unset=True))
        if Settings.model_validate(settings) != candidate:
            raise Conflict("candidate_mismatch")
        if (candidate.cache.enabled and candidate.cache != baseline_config.cache and
                "cache_hit_rate" not in {g.get("name") for g in gates if g.get("passed") is True}):
            raise Conflict("replay_not_passed")
        if (report.get("baseline_metrics", {}).get("samples", 0) < policy.min_samples or
                report.get("candidate_metrics", {}).get("samples", 0) < policy.min_samples or
                report.get("quality", {}).get("candidate", {}).get("rate") != 1.0):
            raise Conflict("replay_not_passed")
        if replay[3] != "real":
            demos = {x.strip() for x in os.getenv("SENTINEL_DEMO_APP_IDS", "").split(",") if x.strip()}
            if app_id not in demos or replay[3] != "mock":
                raise Conflict("demo_policy_required")
        if db.execute("""SELECT 1 FROM remediations WHERE app_id=?
            AND state IN ('WAITING_FOR_ADOPTION','INSUFFICIENT_DATA','VERIFYING')""", (app_id,)).fetchone():
            raise Conflict("remediation_active")
        remediation_id = str(uuid4())
        applied = None
        state = "REJECTED"
        if decision == "approve":
            next_config = Config(**candidate.model_dump(), version=active[0]+1,
                                 parent_version=active[0], applied_by="operator")
            db.execute("INSERT INTO config_versions VALUES (?,?,?,?)",
                       (app_id, next_config.version, active[0], next_config.model_dump_json()))
            changed = db.execute("UPDATE active_configs SET version=? WHERE app_id=? AND version=?",
                                 (next_config.version, app_id, active[0]))
            if changed.rowcount != 1:
                raise Conflict("stale_proposal")
            transition(db, app_id, incident_id, "AWAITING_APPROVAL", "APPLIED", now, remediation_id=remediation_id)
            applied, state = next_config.version, "WAITING_FOR_ADOPTION"
        else:
            transition(db, app_id, incident_id, "AWAITING_APPROVAL", "REJECTED", now, remediation_id=remediation_id)
        deadline = (timestamp + timedelta(seconds=deadline_s)).isoformat().replace("+00:00", "Z")
        db.execute("""INSERT INTO remediations(app_id,remediation_id,incident_id,investigation_id,replay_id,
            decision,actor,approved_at,state,previous_version,applied_version,baseline,thresholds,
            verification_deadline,completed_at,proposal,mode) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (app_id, remediation_id, incident_id, investigation_id, replay_id, decision, actor, now,
             state, active[0], applied, json.dumps(report["baseline_metrics"]), policy.model_dump_json(),
             deadline if applied else None, None if applied else now, inv[1], replay[3]))
        db.execute("""INSERT INTO remediation_events(app_id,remediation_id,timestamp,event_type,details)
            VALUES (?,?,?,?,?)""", (app_id, remediation_id, now, "decision",
            json.dumps({"decision": decision, "actor_claim": actor, "authorization": "operator_token"})))
        return remediation_id
