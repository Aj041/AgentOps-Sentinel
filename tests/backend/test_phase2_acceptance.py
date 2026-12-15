from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from sentinel.detectors.engine import DetectorSettings, latency, rate_limits, runaway
from sentinel.detectors.service import execute, windows
from sentinel.incidents import detail, record, transition
from sentinel.models import Agent, Config, Event, Registration
from sentinel.store import Conflict

NOW = datetime(2026, 12, 16, tzinfo=UTC)


def event(examples, **changes):
    return Event.model_validate({**examples["event"], "event_id": str(uuid4()),
                                 "replay_case_id": None, **changes})


def test_latency_boundaries_and_insufficient_samples(examples):
    settings = DetectorSettings()
    base = [event(examples, latency_ms=100) for _ in range(20)]
    assert latency(base[:19], base, settings)["decision"] == "insufficient_data"
    assert latency(base, base[:19], settings)["decision"] == "insufficient_data"
    assert latency(base, base[:19] + [event(examples, latency_ms=10000)], settings)["decision"] == "healthy"
    assert latency(base, [event(examples, latency_ms=149.99) for _ in base], settings)["decision"] == "healthy"
    assert latency(base, [event(examples, latency_ms=150) for _ in base], settings)["decision"] == "detected"


def test_rate_boundary_and_provider_isolation(examples):
    healthy = [event(examples) for _ in range(10)]
    failed = [event(examples, status="error", error_category="rate_limit", task_completed=False)
              for _ in range(2)]
    assert rate_limits(healthy[:8] + failed[:1], DetectorSettings())[0]["decision"] == "insufficient_data"
    assert rate_limits(healthy[:9] + failed[:1], DetectorSettings())[0]["decision"] == "healthy"
    other = [event(examples, provider="openai", model="gpt-4o-mini") for _ in range(10)]
    results = {x["provider"]: x for x in rate_limits(healthy[:8] + failed + other, DetectorSettings())}
    assert results["mock"]["decision"] == "detected"
    assert results["openai"]["decision"] == "healthy"


def test_runaway_requires_degradation_and_uses_historical_limits(examples):
    config1 = Config(version=1, parent_version=None, applied_by="bootstrap")
    config2 = Config(version=2, parent_version=1, applied_by="operator",
                     agent=Agent(max_iterations=5, token_budget=4096))
    configs = {1: config1, 2: config2}
    good = [event(examples, iterations=3, tokens_in=1700) for _ in range(3)]
    assert runaway(good, configs) == []
    degraded = [event(examples, iterations=2, tokens_in=1700, task_completed=False) for _ in range(3)]
    assert len(runaway(degraded, configs)[0]["event_ids"]) == 3
    incomplete = [event(examples, iterations=3, task_completed=False) for _ in range(3)]
    assert len(runaway(incomplete, configs)[0]["event_ids"]) == 3
    mixed = [event(examples, iterations=4, config_version=1),
             event(examples, iterations=4, config_version=2)]
    assert [x["config_version"] for x in runaway(mixed, configs)] == [1]
    assert runaway([event(examples, tokens_in=2049)], configs)[0]["config_version"] == 1


def test_window_boundaries_and_log_fields(db, account, examples, caplog):
    settings = DetectorSettings()
    for age in (0, 300, 301, 3900, 3901):
        db.ingest(event(examples, app_id=account.app_id,
                        timestamp=(NOW-timedelta(seconds=age)).isoformat().replace("+00:00", "Z")))
    baseline, recent, _ = windows(db, account.app_id, NOW, settings)
    assert len(baseline) == 2 and len(recent) == 2
    with caplog.at_level("INFO", logger="sentinel"):
        summary = execute(db, account.app_id, NOW)
    logs = [r.fields for r in caplog.records if r.msg == "detector_result"]
    assert len(logs) == 3
    assert all({"execution_id", "app_id", "category", "decision", "samples",
                "duration_ms", "incident_action"} <= x.keys() for x in logs)
    assert all(x["execution_id"] == summary["execution_id"] and x["app_id"] == account.app_id for x in logs)


def test_new_evidence_and_state_are_preserved(db, account, examples):
    a, b = (event(examples, app_id=account.app_id) for _ in range(2))
    db.ingest(a)
    db.ingest(b)
    args = (db, account.app_id, "runaway", "1", 1, NOW.isoformat())
    incident_id, _ = record(*args, [a.event_id], {}, {"count": 1}, {}, "first")
    transition(db, account.app_id, incident_id, "INVESTIGATING", NOW.isoformat())
    assert record(*args, [a.event_id, b.event_id], {}, {"count": 2}, {}, "second")[1] == "updated"
    incident = detail(db, account.app_id, incident_id)
    assert incident["occurrence_count"] == 2 and incident["state"] == "INVESTIGATING"
    assert incident["observed"] == {"count": 2} and set(incident["event_ids"]) == {a.event_id, b.event_id}
    other = db.register(Registration(name="other"))
    with pytest.raises(Conflict):
        transition(db, other.app_id, incident_id, "PROPOSED", NOW.isoformat())
    foreign = event(examples, app_id=other.app_id)
    db.ingest(foreign)
    import sqlite3
    with pytest.raises(sqlite3.IntegrityError):
        record(*args, [foreign.event_id], {}, {}, {}, "cross app")
    assert detail(db, account.app_id, incident_id)["occurrence_count"] == 2


def test_existing_v1_records_survive_migration(tmp_path, examples):
    import sqlite3
    from sentinel.store import SCHEMA, Store, digest
    path = tmp_path / "legacy.sqlite3"
    app_id = examples["event"]["app_id"]
    payload = event(examples)
    config = Config(version=1, parent_version=None, applied_by="bootstrap")
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO applications VALUES (?,?,?)", (app_id, "legacy", digest("token")))
        conn.execute("INSERT INTO config_versions VALUES (?,1,NULL,?)", (app_id, config.model_dump_json()))
        conn.execute("INSERT INTO active_configs VALUES (?,1)", (app_id,))
        conn.execute("INSERT INTO telemetry VALUES (?,?,?,?,?,?)",
                     (app_id, payload.event_id, "2026-12-15T12:00:00.000000+00:00",
                      1, None, payload.model_dump_json()))
    store = Store(path)
    assert store.active(app_id) == config
    assert store.events(app_id, 10, 0) == [payload]
    incident_id, _ = record(store, app_id, "runaway", "1", 1, NOW.isoformat(),
                            [payload.event_id], {}, {}, {}, "legacy evidence")
    assert detail(store, app_id, incident_id)["event_ids"] == [payload.event_id]


def test_all_incident_endpoints_and_fixtures(call, db, account, examples):
    from datetime import datetime
    item = event(examples, app_id=account.app_id)
    db.ingest(item)
    incident_id, _ = record(db, account.app_id, "runaway", "1", 1,
                            datetime.now(UTC).isoformat(), [item.event_id], {}, {}, {}, "test")
    base = f"/apps/{account.app_id}"
    paths = [("/incidents", "GET"), (f"/incidents/{incident_id}", "GET"),
             (f"/incidents/{incident_id}/timeline", "GET"), ("/metrics", "GET"),
             ("/detectors/run", "POST")]
    other = db.register(Registration(name="other"))
    for path, method in paths:
        assert call(method, base + path).status_code == 401
        assert call(method, base + path, other.app_token).status_code == 401
        assert call(method, base + path, account.app_token).status_code == 200
    body = call("GET", base + f"/incidents/{incident_id}", account.app_token).json()
    assert body.keys() == examples["incident"].keys()
    timeline = call("GET", base + f"/incidents/{incident_id}/timeline", account.app_token).json()
    assert timeline[0].keys() == examples["incident_timeline"][0].keys()
    assert call("GET", base + "/metrics", account.app_token).json().keys() == examples["metrics"].keys()
    assert call("POST", base + "/detectors/run", account.app_token).json().keys() == examples["detector_execution"].keys()
    for query in ("?limit=0", "?limit=201", "?offset=-1", "?offset=1000001",
                  "?state=wrong", "?severity=wrong", "?category=wrong"):
        assert call("GET", base + "/incidents" + query, account.app_token).json() == {"detail": "invalid_request"}
    assert call("GET", base + "/incidents?limit=1&offset=1000000", account.app_token).json() == []
    for query in ("?limit=0", "?offset=-1"):
        assert call("GET", base + f"/incidents/{incident_id}/timeline" + query, account.app_token).status_code == 422
    missing = str(uuid4())
    for suffix in ("", "/timeline"):
        response = call("GET", base + f"/incidents/{missing}" + suffix, account.app_token)
        assert response.status_code == 404 and response.json() == {"detail": "incident_not_found"}
        response = call("GET", f"/apps/{other.app_id}/incidents/{incident_id}" + suffix, other.app_token)
        assert response.status_code == 404


def test_lifecycle_transitions_and_terminal_recurrence(db, account, examples):
    item = event(examples, app_id=account.app_id)
    db.ingest(item)
    args = (db, account.app_id, "runaway", "1", 1, NOW.isoformat())
    incident_id, _ = record(*args, [item.event_id], {}, {}, {}, "first")
    for state in ("INVESTIGATING", "PROPOSED", "REPLAYED", "AWAITING_APPROVAL",
                  "APPLIED", "VERIFYING", "RESOLVED"):
        transition(db, account.app_id, incident_id, state, NOW.isoformat())
    with pytest.raises(Conflict):
        transition(db, account.app_id, incident_id, "INVESTIGATING", NOW.isoformat())
    new_id, action = record(*args, [item.event_id], {}, {}, {}, "recurrence")
    assert action == "created" and incident_id != new_id
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM incident_timeline WHERE app_id=? AND incident_id=?",
                            (account.app_id, incident_id)).fetchone()[0] == 8


def test_provider_incident_grouping(db, account, examples):
    for provider, model, failures in (("mock", "mock-v1", 2), ("openai", "gpt-4o-mini", 0)):
        for index in range(10):
            error = index < failures
            db.ingest(event(examples, app_id=account.app_id, provider=provider, model=model,
                            timestamp=(NOW-timedelta(seconds=60)).isoformat().replace("+00:00", "Z"),
                            status="error" if error else "ok",
                            error_category="rate_limit" if error else None, task_completed=not error))
    findings = execute(db, account.app_id, NOW)["findings"]
    rates = {x["provider"]: x for x in findings if x["category"] == "rate_limit"}
    assert rates["mock"]["decision"] == "detected"
    assert rates["openai"]["decision"] == "healthy"
    with db.connect() as conn:
        assert conn.execute("SELECT context FROM incidents WHERE category='rate_limit'").fetchall() == [("mock",)]
