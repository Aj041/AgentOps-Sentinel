import io
import json
from uuid import UUID, uuid4

import pytest

from sentinel.main import app, handler
from sentinel.models import Registration, Settings


def test_fixture_round_trip(call, admin, db, examples):
    for path in ("/health", "/ready"):
        response = call("GET", path)
        assert response.status_code == 200
        assert response.json() == examples[path[1:]]
    response = call("POST", "/apps", admin, json=examples["register"])
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    assert response.json().keys() == examples["registered"].keys()
    key, token = response.json()["app_id"], response.json()["app_token"]
    assert UUID(key).version == 4
    assert len(token) == 43
    duplicate = call("POST", "/apps", admin, json=examples["register"])
    assert duplicate.status_code == 409 and duplicate.json() == {"detail": "duplicate_app"}
    base = f"/apps/{key}"
    for suffix, fixture in [("/config", "active"), ("/config/history", "history")]:
        assert call("GET", base + suffix, token).json() == examples[fixture]
    examples = json.loads(json.dumps(examples).replace(examples["event"]["app_id"], key))
    for route, fixture in [("/replay-inputs", "replay"), ("/telemetry", "event")]:
        created = call("POST", base + route, token, json=examples[fixture])
        assert created.status_code == 201
        assert created.json() == examples[fixture + "_created"]
        duplicate = call("POST", base + route, token, json=examples[fixture])
        assert duplicate.status_code == 409
        assert duplicate.json() == {"detail": "duplicate_" + fixture}
    assert call("GET", base + "/telemetry", token).json() == examples["events"]
    with db.connect() as conn:
        assert json.loads(conn.execute("SELECT payload FROM replay_inputs").fetchone()[0]) == examples["replay"]["input"]
        event = json.loads(conn.execute("SELECT payload FROM telemetry").fetchone()[0])
        assert "input" not in event and event["estimated_cost"] is None


def test_openapi_routes():
    routes = app.openapi()["paths"]
    assert {path: set(methods) for path, methods in routes.items() if path.startswith("/api/")} == {
        "/api/v1/health": {"get"}, "/api/v1/ready": {"get"}, "/api/v1/apps": {"post"},
        "/api/v1/apps/{app_id}/config": {"get"},
        "/api/v1/apps/{app_id}/config/history": {"get"},
        "/api/v1/apps/{app_id}/telemetry": {"get", "post"},
        "/api/v1/apps/{app_id}/replay-inputs": {"post"},
        "/api/v1/apps/{app_id}/incidents": {"get"},
        "/api/v1/apps/{app_id}/incidents/{incident_id}": {"get"},
        "/api/v1/apps/{app_id}/incidents/{incident_id}/timeline": {"get"},
        "/api/v1/apps/{app_id}/metrics": {"get"},
        "/api/v1/apps/{app_id}/detectors/run": {"post"},
        "/api/v1/apps/{app_id}/incidents/{incident_id}/investigations": {"post"},
        "/api/v1/apps/{app_id}/investigations/{investigation_id}": {"get"},
        "/api/v1/apps/{app_id}/investigations/{investigation_id}/report": {"get"},
        "/api/v1/apps/{app_id}/investigations/{investigation_id}/proposal": {"get"},
        "/api/v1/apps/{app_id}/incidents/{incident_id}/replays": {"post"},
        "/api/v1/apps/{app_id}/replays/{replay_id}": {"get"},
        "/api/v1/apps/{app_id}/replays/{replay_id}/report": {"get"},
        "/api/v1/apps/{app_id}/replays/{replay_id}/metrics": {"get"},
        "/api/v1/apps/{app_id}/replays/{replay_id}/decision": {"get"},
        "/api/v1/apps/{app_id}/telemetry/{event_id}/verification-evidence": {"post"},
        "/api/v1/apps/{app_id}/incidents/{incident_id}/remediations": {"post"},
        "/api/v1/apps/{app_id}/remediations/{remediation_id}": {"get"},
        "/api/v1/apps/{app_id}/remediations/{remediation_id}/report": {"get"},
        "/api/v1/apps/{app_id}/remediations/{remediation_id}/metrics": {"get"},
        "/api/v1/apps/{app_id}/remediations/{remediation_id}/rollback": {"get"},
    }


def test_permissions_and_scope(call, db, account, admin, examples):
    other = db.register(Registration(name="other"))
    base = "/apps/" + account.app_id
    for token in (None, "invalid", account.app_token):
        assert call("POST", "/apps", token, json=examples["register"]).status_code == 401
    for token in (None, admin, other.app_token):
        for route in ("/config", "/config/history", "/telemetry"):
            assert call("GET", base + route, token).status_code == 401
    duplicate_headers = [("Authorization", "Bearer " + account.app_token)] * 2
    assert call("GET", base + "/config", headers=duplicate_headers).status_code == 401
    for route, fixture in [("/telemetry", "event"), ("/replay-inputs", "replay")]:
        body = dict(examples[fixture], app_id=other.app_id)
        assert call("POST", base + route, account.app_token, json=body).status_code == 403
        assert call("POST", base + route, other.app_token, json=body).status_code == 401
    assert call("GET", base + "/telemetry", account.app_token).json() == []


def test_scoped_references_and_pagination(call, db, account, examples):
    other = db.register(Registration(name="other"))
    db.update(other.app_id, 1, Settings())
    db.update(other.app_id, 2, Settings())
    assert call("POST", f"/apps/{other.app_id}/replay-inputs", other.app_token,
                json=dict(examples["replay"], app_id=other.app_id)).status_code == 201
    path = f"/apps/{account.app_id}/telemetry"
    token = account.app_token
    event = dict(examples["event"], app_id=account.app_id)
    assert call("POST", path, token, json=event).json() == {"detail": "unknown_replay"}
    event.pop("replay_case_id")
    assert call("POST", path, token, json=dict(event, config_version=2)).json() == {"detail": "unknown_config"}
    db.update(account.app_id, 1, Settings())
    assert call("POST", path, token, json=event).status_code == 201
    newer = dict(event, event_id=str(uuid4()), timestamp="2026-12-15T12:00:00.1Z",
                 estimated_cost=0, pricing_assumptions={"input_usd_per_million": 0,
                                                        "output_usd_per_million": 0})
    assert call("POST", path, token, json=newer).status_code == 201
    first = call("GET", path + "?limit=1", token).json()
    assert len(first) == 1 and first[0]["estimated_cost"] == 0
    assert first[0]["timestamp"] == "2026-12-15T12:00:00.100000Z"
    assert call("GET", path + "?offset=1", token).json()[0]["estimated_cost"] is None
    assert call("GET", path + "?limit=201", token).status_code == 422
    assert call("GET", f"/apps/{other.app_id}/telemetry", other.app_token).json() == []


@pytest.mark.parametrize("change", [
    {"timestamp": "2026-02-30T12:00:00Z"}, {"timestamp": "2026-10-10T12:00:00"},
    {"latency_ms": -1}, {"iterations": True}, {"tokens_in": "3"}, {"status": "error"},
    {"error_category": "timeout"}, {"estimated_cost": 0}, {"estimated_cost": -2},
    {"provider": "openai"}, {"model": "raw text"}, {"prompt_hash": "prompt"},
    {"cache_hit": 1}, {"request_id": "not-a-uuid"}, {"config_version": 0},
    {"pricing_assumptions": {"api_key": "private"}}, {"authorization": "private"},
])
def test_bad_telemetry(call, account, examples, change):
    body = dict(examples["event"], app_id=account.app_id, replay_case_id=None, **change)
    response = call("POST", f"/apps/{account.app_id}/telemetry", account.app_token, json=body)
    assert response.status_code == 422 and response.json() == {"detail": "invalid_request"}


def test_reject_sensitive_inputs_without_echo(call, account, examples, monkeypatch, admin):
    stream = io.StringIO()
    monkeypatch.setattr(handler, "stream", stream)
    base = "/apps/" + account.app_id
    for field, value in [("prompt", "private"), ("task", "private"), ("left", 1001),
                         ("right", "private"), ("api_key", "private")]:
        replay = dict(examples["replay"], app_id=account.app_id)
        replay["input"][field] = value
        response = call("POST", base + "/replay-inputs", account.app_token, json=replay)
        assert response.status_code == 422 and "private" not in response.text
    response = call("POST", base + "/telemetry", account.app_token,
                    content='{"prompt":"private"', headers={"Content-Type": "application/json"})
    assert response.status_code == 422 and "private" not in response.text
    call("POST", "/apps", admin, json=examples["register"])
    for secret in ("private", account.app_token, admin):
        assert secret not in stream.getvalue()


def test_unavailable_database(call, monkeypatch, tmp_path, admin, examples):
    monkeypatch.setenv("SENTINEL_DB_PATH", str(tmp_path))
    response = call("GET", "/ready")
    assert response.status_code == 503 and response.json() == {"detail": "database_unavailable"}
    assert call("POST", "/apps", admin, json=examples["register"]).status_code == 503
    assert call("GET", "/health").status_code == 200


@pytest.mark.parametrize("secret", [None, "", "weak"])
def test_fail_closed(call, monkeypatch, admin, account, examples, secret):
    if secret is None:
        monkeypatch.delenv("SENTINEL_ADMIN_TOKEN")
    else:
        monkeypatch.setenv("SENTINEL_ADMIN_TOKEN", secret)
    assert call("GET", "/ready").status_code == 503
    assert call("POST", "/apps", admin, json=examples["register"]).status_code == 503
    assert call("GET", f"/apps/{account.app_id}/config", account.app_token).status_code == 503
    assert call("GET", "/health").status_code == 200


@pytest.mark.parametrize(("provider", "model"), [
    ("openai", "gpt-4o-mini"),
    ("anthropic", "claude-3-5-haiku"),
])
def test_approved_provider_settings_and_events(call, db, account, examples, provider, model):
    settings = Settings(provider={"primary": provider, "fallback": "mock"})
    db.update(account.app_id, 1, settings)
    base = f"/apps/{account.app_id}"
    config = call("GET", base + "/config", account.app_token).json()
    assert config["provider"] == {"primary": provider, "fallback": "mock"}
    event = dict(examples["event"], app_id=account.app_id, config_version=2,
                 provider=provider, model=model, replay_case_id=None)
    assert call("POST", base + "/telemetry", account.app_token, json=event).status_code == 201
    duplicate = call("POST", base + "/telemetry", account.app_token, json=event)
    assert duplicate.status_code == 409 and duplicate.json() == examples["error"]
    assert call("GET", base + "/telemetry", account.app_token).json() == [event]


@pytest.mark.parametrize("field", ["api_key", "base_url", "endpoint", "headers"])
def test_provider_overrides_rejected(field, examples):
    from pydantic import ValidationError

    from sentinel.models import Event

    with pytest.raises(ValidationError):
        Settings(provider={"primary": "openai", field: "https://example.invalid"})
    with pytest.raises(ValidationError):
        Event.model_validate({**examples["event"], field: "https://example.invalid"})


@pytest.mark.parametrize("body", [
    {"task": "rag", "question_id": "demo"},
    {"task": "tool", "output_fixture_id": "demo"},
    {"task": "add", "left": 1, "right": 2, "tool_output": "private"},
])
def test_unapproved_replay_shapes_stay_closed(call, account, examples, body):
    replay = dict(examples["replay"], app_id=account.app_id, input=body)
    response = call("POST", f"/apps/{account.app_id}/replay-inputs", account.app_token, json=replay)
    assert response.status_code == 422 and response.json() == {"detail": "invalid_request"}
