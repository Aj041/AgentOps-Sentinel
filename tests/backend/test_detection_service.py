from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sentinel.detectors.service import execute
from sentinel.models import Event
from sentinel.models import Registration

NOW = datetime(2026, 12, 16, tzinfo=UTC)


def add(db, account, examples, count, age, **changes):
    for _ in range(count):
        raw = {**examples["event"], "app_id": account.app_id, "event_id": str(uuid4()),
               "timestamp": (NOW - timedelta(seconds=age)).isoformat().replace("+00:00", "Z"),
               "replay_case_id": None, **changes}
        db.ingest(Event.model_validate(raw))


def test_healthy(db, account, examples):
    add(db, account, examples, 20, 600, latency_ms=100)
    add(db, account, examples, 20, 60, latency_ms=100)
    results = execute(db, account.app_id, NOW)["findings"]
    assert all(r["decision"] != "detected" for r in results)


def test_all_scenarios_and_repeated_execution(db, account, examples):
    add(db, account, examples, 20, 600, latency_ms=100)
    add(db, account, examples, 18, 60, latency_ms=200)
    add(db, account, examples, 2, 60, latency_ms=200, status="error",
        error_category="rate_limit", task_completed=False, iterations=4)
    # Ten percent failures are healthy for rate limits, add enough failures for 20%.
    add(db, account, examples, 3, 60, latency_ms=200, status="error",
        error_category="rate_limit", task_completed=False, iterations=4)
    first = execute(db, account.app_id, NOW)
    second = execute(db, account.app_id, NOW)
    detected = [x for x in first["findings"] if x["decision"] == "detected"]
    assert {x["category"] for x in detected} == {"latency", "runaway", "rate_limit"}
    assert all(x["incident_action"] == "unchanged" for x in second["findings"] if x["decision"] == "detected")
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM incidents").fetchone()[0] == 3


def test_sustained_incomplete_and_token_use(db, account, examples):
    add(db, account, examples, 3, 60, iterations=3, task_completed=False,
        tokens_in=1640, tokens_out=10)
    result = execute(db, account.app_id, NOW)
    assert any(x["category"] == "runaway" and x["decision"] == "detected"
               for x in result["findings"])
    assert any(x["category"] == "latency" and x["decision"] == "insufficient_data"
               for x in result["findings"])


def test_incident_api_isolation_and_filters(call, db, account, examples):
    from sentinel.incidents import record
    from datetime import datetime

    now = datetime.now(UTC)
    add(db, account, examples, 1, 60)
    event = db.events(account.app_id, 1, 0)[0]
    incident_id, _ = record(db, account.app_id, "runaway", "1", 1,
                            now.isoformat(), [event.event_id], {}, {}, {}, "Example")
    base = f"/apps/{account.app_id}"
    token = account.app_token
    assert call("GET", base + "/incidents", token).json()[0]["incident_id"] == incident_id
    assert call("GET", base + f"/incidents/{incident_id}", token).status_code == 200
    assert len(call("GET", base + f"/incidents/{incident_id}/timeline", token).json()) == 1
    assert call("GET", base + "/incidents?category=unknown", token).status_code == 422
    assert call("GET", base + "/incidents?limit=201", token).status_code == 422
    assert call("GET", base + "/metrics", token).status_code == 200
    assert call("POST", base + "/detectors/run", token).status_code == 200
    other = db.register(Registration(name="other"))
    assert call("GET", base + "/incidents", other.app_token).status_code == 401
    assert call("GET", f"/apps/{other.app_id}/incidents/{incident_id}", other.app_token).status_code == 404
