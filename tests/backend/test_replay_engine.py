import asyncio
import sqlite3
from uuid import uuid4

import pytest

from sentinel.incidents import detail, record
from sentinel.models import Event, Replay
from sentinel.orchestrator.provider import DemoProvider
from sentinel.orchestrator.engine import investigate
from sentinel.replay import repository
from sentinel.replay.models import Policy, Result
from sentinel.replay.service import execute
from sentinel.store import Conflict


def prepare(db, account, examples, category="latency", unique=False):
    event = Event.model_validate({**examples["event"], "app_id": account.app_id,
                                  "event_id": str(uuid4()), "replay_case_id": None})
    db.ingest(event)
    incident, _ = record(db, account.app_id, category, "1", 1, "2026-12-16T00:00:00Z",
                         [event.event_id], {}, {}, {}, category)
    inv = asyncio.run(investigate(db, account.app_id, incident, DemoProvider()))
    assert inv["status"] == "COMPLETED"
    ids = []
    for i in range(4 if unique else 1):
        case_id = str(uuid4())
        db.save_replay(Replay.model_validate({"app_id": account.app_id, "replay_case_id": case_id,
                                              "input": {"task": "add", "left": i, "right": 2}}))
        ids.append(case_id)
    return incident, inv["investigation_id"], ids if unique else ids * 4


class SyntheticAdapter:
    mode, name, version = "mock", "synthetic-test", "1"
    def __init__(self, wrong=False):
        self.wrong = wrong
        self.order = []
    def new_context(self):
        return {}
    async def execute(self, case, config, fixtures, context):
        self.order.append((config.cache.enabled, case.left))
        key = (case.task, case.left, case.right)
        hit = config.cache.enabled and key in context
        context[key] = True
        return Result(output=0 if self.wrong and config.cache.enabled else case.left + case.right,
                      task_completed=True, latency_ms=10 if hit else 100, tokens_in=1, tokens_out=1,
                      iterations=1, cache_hit=hit, provider="mock", model="test", status="ok",
                      error_category=None, estimated_cost=None)


def test_pass_isolated_replay_and_immutable_report(db, account, examples):
    incident, investigation, ids = prepare(db, account, examples)
    ids = ids * 13
    adapter = SyntheticAdapter()
    result = asyncio.run(execute(db, account.app_id, incident, investigation, ids, adapter, Policy(min_samples=4)))
    assert result["status"] == "COMPLETED" and result["report"]["passed"]
    assert result["mode"] == "mock" and result["report"]["candidate_metrics"]["cache_hit_rate"] == 51 / 52
    assert result["report"]["candidate_metrics"]["estimated_aggregate_cost"] is None
    assert adapter.order == [(False, 0)] * 52 + [(True, 0)] * 52
    assert detail(db, account.app_id, incident)["state"] == "AWAITING_APPROVAL"
    assert db.active(account.app_id).version == 1
    with db.connect(write=True) as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE replays SET report='{}' WHERE replay_id=?", (result["replay_id"],))
    assert repository.get(db, account.app_id, result["replay_id"])["report"]["passed"]


@pytest.mark.parametrize(("unique", "wrong"), [(True, False), (False, True)])
def test_ineffective_and_incorrect_proposals_rejected(db, account, examples, unique, wrong):
    incident, investigation, ids = prepare(db, account, examples, unique=unique)
    result = asyncio.run(execute(db, account.app_id, incident, investigation, ids,
                                 SyntheticAdapter(wrong), Policy(min_samples=4)))
    assert not result["report"]["passed"]
    assert any(not gate["passed"] for gate in result["report"]["gates"])
    assert detail(db, account.app_id, incident)["state"] == "REJECTED"
    assert db.active(account.app_id).version == 1


def test_insufficient_evidence_requires_review(db, account, examples):
    incident, investigation, ids = prepare(db, account, examples)
    result = asyncio.run(execute(db, account.app_id, incident, investigation, ids, SyntheticAdapter()))
    assert result["status"] == "FAILED" and result["error"] == "insufficient_evidence"
    assert detail(db, account.app_id, incident)["state"] == "REVIEW_REQUIRED"


def test_replay_recovery_and_duplicate_guard(db, account, examples):
    from datetime import UTC, datetime, timedelta
    incident, investigation, ids = prepare(db, account, examples)
    replay, owner, *_ = repository.start(db, account.app_id, incident, investigation, ids,
                                         Policy(min_samples=4), "mock", {})
    with pytest.raises(Conflict):
        repository.start(db, account.app_id, incident, investigation, ids, Policy(min_samples=4), "mock", {})
    later = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
    assert repository.recover(db, account.app_id, later) == 1
    assert repository.recover(db, account.app_id, later) == 0
    with pytest.raises(Conflict):
        repository.finish(db, account.app_id, replay, owner, {"passed": True}, 1)
    assert detail(db, account.app_id, incident)["state"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("category", ["runaway", "rate_limit"])
def test_other_scenario_policies_execute(db, account, examples, category):
    incident, investigation, ids = prepare(db, account, examples, category=category)
    class ScenarioAdapter(SyntheticAdapter):
        async def execute(self, case, config, fixtures, context):
            result = await super().execute(case, config, fixtures, context)
            if category == "runaway":
                return result.model_copy(update={"tokens_in": 5 if config.agent.max_iterations < 3 else 10})
            if config.provider.fallback is None:
                return result.model_copy(update={"status": "error", "error_category": "rate_limit",
                                                 "task_completed": False, "output": None})
            return result.model_copy(update={"fallback_used": True, "provider": config.provider.fallback})
    result = asyncio.run(execute(db, account.app_id, incident, investigation, ids,
                                 ScenarioAdapter(), Policy(min_samples=4)))
    assert result["report"]["passed"]
    assert detail(db, account.app_id, incident)["state"] == "AWAITING_APPROVAL"


def test_stale_proposal_requires_review(db, account, examples):
    from sentinel.models import Settings
    incident, investigation, ids = prepare(db, account, examples)
    db.update(account.app_id, 1, Settings())
    with pytest.raises(Conflict, match="stale_proposal"):
        asyncio.run(execute(db, account.app_id, incident, investigation, ids, SyntheticAdapter()))
    assert detail(db, account.app_id, incident)["state"] == "REVIEW_REQUIRED"
    assert db.active(account.app_id).version == 2


def test_api_authorization_and_replay_report(call, db, account, examples, monkeypatch):
    import secrets
    from sentinel.api import replay_adapter
    from sentinel.main import app
    from sentinel.models import Registration
    incident, investigation, ids = prepare(db, account, examples)
    operator = secrets.token_urlsafe(32)
    monkeypatch.setenv("SENTINEL_OPERATOR_TOKEN", operator)
    app.dependency_overrides[replay_adapter] = lambda: SyntheticAdapter()
    base = f"/apps/{account.app_id}"
    route = base + f"/incidents/{incident}/replays"
    body = {"investigation_id": investigation, "input_ids": ids * 13}
    try:
        assert call("POST", route, account.app_token, json=body).status_code == 401
        response = call("POST", route, operator, json=body)
        assert response.status_code == 201
        replay = response.json()
        assert replay["report"]["passed"] and replay["mode"] == "mock"
        assert replay.keys() == examples["replay_report_example"].keys()
        assert replay["report"].keys() == examples["replay_report_example"]["report"].keys()
        for suffix in ("", "/report", "/metrics", "/decision"):
            assert call("GET", base + f"/replays/{replay['replay_id']}" + suffix, account.app_token).status_code == 200
        other = db.register(Registration(name="other"))
        assert call("GET", f"/apps/{other.app_id}/replays/{replay['replay_id']}/report", other.app_token).status_code == 404
    finally:
        app.dependency_overrides.pop(replay_adapter, None)


def test_concurrent_start_allows_one(db, account, examples):
    from concurrent.futures import ThreadPoolExecutor
    incident, investigation, ids = prepare(db, account, examples)
    def attempt(_):
        try:
            return repository.start(db, account.app_id, incident, investigation, ids,
                                    Policy(min_samples=4), "mock", {})[0]
        except Conflict:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    assert sum(x is not None for x in results) == 1


def test_invalid_candidate_is_rejected(db, account, examples):
    import json
    incident, investigation, ids = prepare(db, account, examples)
    with db.connect(write=True) as conn:
        proposal = json.loads(conn.execute("SELECT proposal FROM investigations WHERE investigation_id=?",
                                          (investigation,)).fetchone()[0])
        proposal["changes"]["unsupported"] = {"enabled": True}
        conn.execute("UPDATE investigations SET proposal=? WHERE investigation_id=?",
                     (json.dumps(proposal), investigation))
    with pytest.raises(Conflict, match="invalid_candidate"):
        asyncio.run(execute(db, account.app_id, incident, investigation, ids, SyntheticAdapter()))
    assert db.active(account.app_id).version == 1


def test_deadline_fails_closed(db, account, examples):
    incident, investigation, ids = prepare(db, account, examples)
    class SlowAdapter(SyntheticAdapter):
        async def execute(self, case, config, fixtures, context):
            await asyncio.sleep(2)
            return await super().execute(case, config, fixtures, context)
    result = asyncio.run(execute(db, account.app_id, incident, investigation, ids,
                                 SlowAdapter(), Policy(min_samples=4, deadline_s=1.0)))
    assert result["status"] == "FAILED"
    assert result["error"] in ("interrupted", "timeout")
    assert detail(db, account.app_id, incident)["state"] == "REVIEW_REQUIRED"
    assert db.active(account.app_id).version == 1


def test_candidate_provider_and_retry_limits_fail_closed(db, account, examples):
    incident, investigation, ids = prepare(db, account, examples)
    class OverRetry(SyntheticAdapter):
        async def execute(self, case, config, fixtures, context):
            result = await super().execute(case, config, fixtures, context)
            return result.model_copy(update={"attempts": 2 if config.cache.enabled else 1})
    result = asyncio.run(execute(db, account.app_id, incident, investigation, ids,
                                 OverRetry(), Policy(min_samples=4)))
    assert not next(gate for gate in result["report"]["gates"] if gate["name"] == "runtime_limits")["passed"]
    assert detail(db, account.app_id, incident)["state"] == "REJECTED"
