import asyncio
import sqlite3
import time
from datetime import UTC, datetime, timedelta

import pytest

from sentinel.incidents import detail, record
from sentinel.models import Event
from sentinel.orchestrator import repository
from sentinel.orchestrator.engine import Limits, investigate, tool_definitions
from sentinel.orchestrator.provider import ScriptedProvider
from sentinel.store import Conflict, investigation_deadline


def setup_incident(db, account, examples):
    event = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(event)
    incident_id, _ = record(db, account.app_id, "latency", "1", 1,
                             "2026-12-16T00:00:00Z", [event.event_id], {}, {}, {}, "latency")
    return incident_id, event


def test_expired_recovery_fences_owner_and_preserves_evidence(db, account, examples):
    incident, event = setup_incident(db, account, examples)
    investigation = repository.start(db, account.app_id, incident, "mock", "mock-v1",
                                     owner_id="owner", duration=60)
    assert repository.recover(db, account.app_id) == 0
    later = (datetime.now(UTC) + timedelta(seconds=61)).isoformat()
    assert repository.recover(db, account.app_id, later) == 1
    assert repository.recover(db, account.app_id, later) == 0
    report = repository.get(db, account.app_id, investigation)
    assert report["status"] == "FAILED" and report["error"] == "interrupted"
    assert report["evidence"] == [event.event_id]
    assert report["events"][-1]["event_type"] == "recovered"
    assert detail(db, account.app_id, incident)["state"] == "REVIEW_REQUIRED"
    with pytest.raises(Conflict):
        repository.finish(db, account.app_id, investigation, success=False, evidence=[],
                          hypotheses=[], history=[], proposal=None, input_tokens=0, output_tokens=0,
                          duration_ms=1, error="stale", owner_id="owner")
    with pytest.raises(Conflict):
        repository.add_event(db, account.app_id, investigation, "stale", {}, "owner")
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM incident_timeline WHERE incident_id=?",
                            (incident,)).fetchone()[0] == 3


def test_sqlite_lock_wait_is_bounded(db, account):
    with db.connect(write=True):
        token = investigation_deadline.set(time.monotonic() + .1)
        started = time.monotonic()
        try:
            with pytest.raises((sqlite3.OperationalError, TimeoutError)):
                with db.connect(write=True):
                    pass
        finally:
            investigation_deadline.reset(token)
        assert time.monotonic() - started < 1


def test_missing_usage_fails_closed(db, account, examples):
    incident, _ = setup_incident(db, account, examples)
    provider = ScriptedProvider([{"choices": [{"message": {"content": "{}"}}]}])
    report = asyncio.run(investigate(db, account.app_id, incident, provider))
    assert report["error"] == "missing_usage" and report["status"] == "FAILED"
    assert any(x["event_type"] == "usage_unavailable" for x in report["events"])
    assert db.active(account.app_id).version == 1


def test_remaining_output_budget_is_sent_to_provider(db, account, examples):
    import json
    incident, _ = setup_incident(db, account, examples)
    class CaptureProvider:
        name, model = "mock", "mock-v1"
        output = None
        async def infer(self, messages, tools, max_output, timeout):
            self.output = max_output
            return {"usage": {"prompt_tokens": 1, "completion_tokens": 1},
                    "choices": [{"message": {"content": "{}"}}]}
    provider = CaptureProvider()
    # Determine the exact request bound from the same serialised contract.
    from sentinel.incidents import detail as incident_detail
    info = incident_detail(db, account.app_id, incident)
    context = {k: info[k] for k in ("category", "baseline", "observed", "thresholds", "event_ids")}
    context["active_config"] = db.active(account.app_id).model_dump()
    messages = [{"role": "system", "content": "Investigate using tools. End with JSON object containing ranked hypotheses, each with explanation and evidence_ids. Call propose_config_change with evidence before ending. Do not invent evidence."},
                {"role": "user", "content": json.dumps(context)}]
    estimate = len(json.dumps([messages, tool_definitions()], ensure_ascii=False).encode("utf-8"))
    asyncio.run(investigate(db, account.app_id, incident, provider, Limits(max_tokens=estimate + 5)))
    assert provider.output == 5


def test_deadline_before_inference_uses_monotonic_clock(db, account, examples, monkeypatch):
    from sentinel.orchestrator import engine
    incident, _ = setup_incident(db, account, examples)
    clock = [time.monotonic()]
    monkeypatch.setattr(engine, "monotonic", lambda: clock[0])
    original_start = repository.start
    def advance_after_start(*args, **kwargs):
        result = original_start(*args, **kwargs)
        clock[0] += 2
        return result
    monkeypatch.setattr(repository, "start", advance_after_start)
    class NeverCall:
        name, model = "mock", "mock-v1"
        async def infer(self, *args):
            raise AssertionError("provider must not be called")
    report = asyncio.run(investigate(db, account.app_id, incident, NeverCall(),
                                      Limits(wall_seconds=1)))
    assert report["status"] == "FAILED" and report["error"] == "timeout"
    assert db.active(account.app_id).version == 1


def test_failed_inference_is_not_retried(db, account, examples):
    incident, _ = setup_incident(db, account, examples)
    class FailingProvider:
        name, model = "mock", "mock-v1"
        calls = 0
        async def infer(self, *args):
            self.calls += 1
            raise RuntimeError("failed")
    provider = FailingProvider()
    report = asyncio.run(investigate(db, account.app_id, incident, provider))
    assert provider.calls == 1
    assert [x["event_type"] for x in report["events"]].count("inference_started") == 1
    assert report["status"] == "FAILED"


def test_operator_cannot_be_any_application_token(call, db, account, examples, monkeypatch):
    from sentinel.models import Registration
    incident, _ = setup_incident(db, account, examples)
    other = db.register(Registration(name="other"))
    monkeypatch.setenv("SENTINEL_OPERATOR_TOKEN", other.app_token)
    response = call("POST", f"/apps/{account.app_id}/incidents/{incident}/investigations", other.app_token)
    assert response.status_code == 503 and response.json() == {"detail": "operator_auth_unavailable"}
    assert detail(db, account.app_id, incident)["state"] == "DETECTED"


def test_v3_unowned_running_investigation_is_recovered(tmp_path, examples):
    from sentinel.models import Config
    from sentinel.store import MIGRATION_2, MIGRATION_3, SCHEMA, Store
    path = tmp_path / "legacy.sqlite3"
    app = examples["event"]["app_id"]
    incident_id = examples["incident"]["incident_id"]
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.executescript(MIGRATION_2)
        conn.executescript(MIGRATION_3)
        conn.execute("INSERT INTO applications VALUES (?,?,?)", (app, "old", b"hash"))
        config = Config(version=1, parent_version=None, applied_by="bootstrap")
        conn.execute("INSERT INTO config_versions VALUES (?,1,NULL,?)", (app, config.model_dump_json()))
        conn.execute("INSERT INTO active_configs VALUES (?,1)", (app,))
        conn.execute("""INSERT INTO incidents VALUES (?,?,'latency','1','warning','INVESTIGATING',
            '2020-01-01T00:00:00Z','2020-01-01T00:00:00Z',1,'{}','{}','{}','test',1)""",
            (app, incident_id))
        conn.execute("""INSERT INTO investigations(app_id,investigation_id,incident_id,status,
            started_at,provider,model) VALUES (?,?,?,'RUNNING','2020-01-01T00:00:00Z','mock','mock-v1')""",
            (app, "legacy-id", incident_id))
    store = Store(path)
    report = repository.get(store, app, "legacy-id")
    assert report["status"] == "FAILED" and report["error"] == "interrupted"
    assert detail(store, app, incident_id)["state"] == "REVIEW_REQUIRED"
    assert store.active(app).version == 1
