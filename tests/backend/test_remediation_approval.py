import asyncio

import pytest

from sentinel.incidents import detail
from sentinel.remediation.approval import decide
from sentinel.replay.service import execute
from sentinel.store import Conflict
from test_replay_engine import SyntheticAdapter, prepare


def test_mock_requires_explicit_demo_and_atomic_approval(db, account, examples, monkeypatch):
    incident, investigation, ids = prepare(db, account, examples)
    replay = asyncio.run(execute(db, account.app_id, incident, investigation,
                                 ids * 13, SyntheticAdapter()))
    assert replay["report"]["passed"]
    with pytest.raises(Conflict, match="demo_policy_required"):
        decide(db, account.app_id, incident, investigation, replay["replay_id"], "approve", "test-operator")
    assert db.active(account.app_id).version == 1
    monkeypatch.setenv("SENTINEL_DEMO_APP_IDS", account.app_id)
    result = decide(db, account.app_id, incident, investigation, replay["replay_id"], "approve", "test-operator")
    assert result == decide(db, account.app_id, incident, investigation, replay["replay_id"], "approve", "test-operator")
    assert db.active(account.app_id).version == 2
    assert db.active(account.app_id).parent_version == 1
    assert detail(db, account.app_id, incident)["state"] == "APPLIED"
    with pytest.raises(Conflict, match="approval_conflict"):
        decide(db, account.app_id, incident, investigation, replay["replay_id"], "reject", "test-operator")


def test_stale_approval_is_rejected(db, account, examples, monkeypatch):
    from sentinel.models import Settings
    incident, investigation, ids = prepare(db, account, examples)
    replay = asyncio.run(execute(db, account.app_id, incident, investigation, ids * 13, SyntheticAdapter()))
    monkeypatch.setenv("SENTINEL_DEMO_APP_IDS", account.app_id)
    db.update(account.app_id, 1, Settings())
    with pytest.raises(Conflict, match="stale_proposal"):
        decide(db, account.app_id, incident, investigation, replay["replay_id"], "approve", "operator")
    assert db.active(account.app_id).version == 2


def test_approval_api_authorization_isolation_and_report(call, db, account, examples, monkeypatch):
    import secrets
    from sentinel.models import Registration
    incident, investigation, ids = prepare(db, account, examples)
    replay = asyncio.run(execute(db, account.app_id, incident, investigation, ids * 13, SyntheticAdapter()))
    monkeypatch.setenv("SENTINEL_DEMO_APP_IDS", account.app_id)
    operator = secrets.token_urlsafe(32)
    monkeypatch.setenv("SENTINEL_OPERATOR_TOKEN", operator)
    route = f"/apps/{account.app_id}/incidents/{incident}/remediations"
    payload = {"investigation_id": investigation, "replay_id": replay["replay_id"],
               "decision": "approve", "actor": "test-operator"}
    assert call("POST", route, account.app_token, json=payload).status_code == 401
    response = call("POST", route, operator, json=payload)
    assert response.status_code == 200
    assert response.json().keys() == examples["remediation_report_example"].keys()
    remediation = response.json()["remediation_id"]
    assert call("POST", route, operator, json=payload).json()["remediation_id"] == remediation
    base = f"/apps/{account.app_id}/remediations/{remediation}"
    for suffix in ("", "/report", "/metrics", "/rollback"):
        assert call("GET", base + suffix, account.app_token).status_code == 200
    other = db.register(Registration(name="other"))
    assert call("GET", f"/apps/{other.app_id}/remediations/{remediation}/report", other.app_token).status_code == 404


def test_failed_replay_and_concurrent_approval(db, account, examples, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setenv("SENTINEL_DEMO_APP_IDS", account.app_id)
    incident, investigation, ids = prepare(db, account, examples, unique=True)
    failed = asyncio.run(execute(db, account.app_id, incident, investigation, ids * 13, SyntheticAdapter()))
    assert failed["report"]["passed"] is False
    with pytest.raises(Conflict):
        decide(db, account.app_id, incident, investigation, failed["replay_id"], "approve", "operator")
    incident, investigation, ids = prepare(db, account, examples, category="runaway")
    # This test needs a passing latency gate, use a different grouping context for the second incident.
    with db.connect(write=True) as conn:
        conn.execute("UPDATE incidents SET category='latency', context='second' WHERE app_id=? AND incident_id=?",
                     (account.app_id, incident))
    passed = asyncio.run(execute(db, account.app_id, incident, investigation, ids*13, SyntheticAdapter()))
    assert passed["report"]["passed"]
    def approval(_):
        return decide(db, account.app_id, incident, investigation, passed["replay_id"], "approve", "operator")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(approval, range(2)))
    assert results[0] == results[1] and db.active(account.app_id).version == 2
