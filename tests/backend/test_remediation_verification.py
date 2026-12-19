import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sentinel.incidents import detail
from sentinel.models import Event
from sentinel.remediation.approval import decide
from sentinel.remediation.verification import register_evidence, tick
from sentinel.replay.service import execute
from test_replay_engine import SyntheticAdapter, prepare


def approved(db, account, examples, monkeypatch):
    incident, investigation, ids = prepare(db, account, examples)
    replay = asyncio.run(execute(db, account.app_id, incident, investigation, ids*13, SyntheticAdapter()))
    monkeypatch.setenv("SENTINEL_DEMO_APP_IDS", account.app_id)
    remediation = decide(db, account.app_id, incident, investigation, replay["replay_id"], "approve", "operator")
    return incident, remediation


def telemetry(db, account, examples, *, version, latency, origin="demo", quality=True):
    event = Event.model_validate({**examples["event"], "app_id": account.app_id, "event_id": str(uuid4()),
         "timestamp": datetime.now(UTC).isoformat().replace("+00:00","Z"), "config_version": version,
         "replay_case_id": None, "latency_ms": latency, "cache_hit": True})
    db.ingest(event)
    register_evidence(db, account.app_id, event.event_id, origin, quality)
    return event


def test_live_adoption_and_success(db, account, examples, monkeypatch):
    incident, remediation = approved(db, account, examples, monkeypatch)
    telemetry(db, account, examples, version=1, latency=1)
    assert tick(db, account.app_id, remediation, min_samples=1) == "WAITING_FOR_ADOPTION"
    telemetry(db, account, examples, version=2, latency=1, origin="replay")
    assert tick(db, account.app_id, remediation, min_samples=1) == "WAITING_FOR_ADOPTION"
    telemetry(db, account, examples, version=2, latency=1)
    assert tick(db, account.app_id, remediation, min_samples=1) == "PASSED"
    assert detail(db, account.app_id, incident)["state"] == "RESOLVED"
    assert db.active(account.app_id).version == 2
    assert tick(db, account.app_id, remediation, min_samples=1) == "PASSED"


def test_failed_verification_restores_new_version(db, account, examples, monkeypatch):
    incident, remediation = approved(db, account, examples, monkeypatch)
    telemetry(db, account, examples, version=2, latency=1000)
    assert tick(db, account.app_id, remediation, min_samples=1) == "FAILED"
    assert detail(db, account.app_id, incident)["state"] == "ROLLED_BACK"
    assert db.active(account.app_id).version == 3
    assert db.active(account.app_id).cache.enabled is False
    assert db.active(account.app_id).parent_version == 2


def test_deadline_rollback_and_newer_version_protection(db, account, examples, monkeypatch):
    from sentinel.models import Settings
    incident, remediation = approved(db, account, examples, monkeypatch)
    db.update(account.app_id, 2, Settings())
    assert tick(db, account.app_id, remediation, now=datetime.now(UTC)+timedelta(seconds=121)) == "ROLLBACK_FAILED"
    assert detail(db, account.app_id, incident)["state"] == "REVIEW_REQUIRED"
    assert db.active(account.app_id).version == 3


def test_timeout_and_rollback_adoption(db, account, examples, monkeypatch):
    from sentinel.remediation.verification import observe_rollback_adoption
    incident, remediation = approved(db, account, examples, monkeypatch)
    future = datetime.now(UTC) + timedelta(seconds=121)
    assert tick(db, account.app_id, remediation, now=future) == "TIMED_OUT"
    assert detail(db, account.app_id, incident)["state"] == "ROLLED_BACK"
    # Capture an adoption timestamp after the rollback completion.
    event = Event.model_validate({**examples["event"], "app_id": account.app_id, "event_id": str(uuid4()),
         "timestamp": (future + timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
         "config_version": 3, "replay_case_id": None})
    db.ingest(event)
    register_evidence(db, account.app_id, event.event_id, "demo", True)
    assert observe_rollback_adoption(db, account.app_id, remediation)
    assert observe_rollback_adoption(db, account.app_id, remediation)
    with db.connect() as conn:
        assert conn.execute("""SELECT count(*) FROM remediation_events
            WHERE remediation_id=? AND event_type='rollback_adopted'""", (remediation,)).fetchone()[0] == 1


def test_quality_failure_forces_rollback(db, account, examples, monkeypatch):
    incident, remediation = approved(db, account, examples, monkeypatch)
    telemetry(db, account, examples, version=2, latency=1, quality=False)
    assert tick(db, account.app_id, remediation, min_samples=50) == "FAILED"
    assert detail(db, account.app_id, incident)["state"] == "ROLLED_BACK"
    assert db.active(account.app_id).version == 3


def test_rollback_failure_is_recorded_and_requires_review(db, account, examples, monkeypatch):
    from sentinel.remediation.verification import sweep
    incident, remediation = approved(db, account, examples, monkeypatch)
    telemetry(db, account, examples, version=2, latency=1, quality=False)
    with db.connect(write=True) as conn:
        conn.execute("""CREATE TRIGGER force_rollback_failure BEFORE INSERT ON config_versions
                        BEGIN SELECT RAISE(ABORT, 'simulated failure'); END""")
    sweep(db)
    with db.connect() as conn:
        row = conn.execute("SELECT state,failure_reason FROM remediations WHERE remediation_id=?",
                           (remediation,)).fetchone()
    assert row == ("ROLLBACK_FAILED", "rollback_failed")
    assert detail(db, account.app_id, incident)["state"] == "REVIEW_REQUIRED"
    assert db.active(account.app_id).version == 2
