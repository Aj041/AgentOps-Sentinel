from uuid import uuid4

import pytest
from pydantic import ValidationError

from sentinel.incidents import record
from sentinel.models import Event, Registration
from sentinel.orchestrator.repository import get, start
from sentinel.orchestrator.retrieval import retrieve
from sentinel.orchestrator.tools import call
from sentinel.store import Conflict


def test_runbook_retrieval():
    assert retrieve("rate limit provider errors")[0]["source"] == "rate_limit"
    assert retrieve("xyzzynonsense") == []
    assert retrieve("") == []


def test_scoped_tools_and_investigation_start(db, account, examples):
    item = Event.model_validate({**examples["event"], "app_id": account.app_id,
                                 "replay_case_id": None})
    db.ingest(item)
    incident, _ = record(db, account.app_id, "runaway", "1", 1,
                         "2026-12-16T00:00:00Z", [item.event_id], {}, {}, {}, "runaway")
    investigation = start(db, account.app_id, incident, "mock", "mock-v1")
    assert get(db, account.app_id, investigation)["status"] == "RUNNING"
    with pytest.raises(Conflict):
        start(db, account.app_id, incident, "mock", "mock-v1")
    assert call(db, account.app_id, incident, "get_traces", {})["traces"][0]["event_id"] == item.event_id
    other = db.register(Registration(name="other"))
    assert get(db, other.app_id, investigation) is None
    with pytest.raises(ValueError):
        call(db, other.app_id, incident, "query_metrics", {})
    with pytest.raises(ValidationError):
        call(db, account.app_id, incident, "get_traces", {"api_key": "secret"})
    proposal = {"config_version": 1, "hypothesis": "iterations", "evidence_ids": [item.event_id],
                "changes": {"agent": {"max_iterations": 2, "token_budget": 2048}},
                "expected_improvement": "lower usage", "risks": "completion", "assumptions": "same workload",
                "replay_criteria": "completion remains acceptable"}
    assert call(db, account.app_id, incident, "propose_config_change", proposal)["config_version"] == 1
    proposal["evidence_ids"] = [str(uuid4())]
    with pytest.raises(ValueError, match="invalid_evidence"):
        call(db, account.app_id, incident, "propose_config_change", proposal)


def test_concurrent_start_has_one_winner(db, account, examples):
    from concurrent.futures import ThreadPoolExecutor
    item = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(item)
    incident, _ = record(db, account.app_id, "latency", "1", 1,
                         "2026-12-16T00:00:00Z", [item.event_id], {}, {}, {}, "latency")
    def attempt(_):
        try:
            return start(db, account.app_id, incident, "mock", "mock-v1")
        except Conflict:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(x is not None for x in pool.map(attempt, range(2))) == 1


def test_rejects_unsupported_changes_and_stale_config(db, account, examples):
    from sentinel.models import Settings
    item = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(item)
    incident, _ = record(db, account.app_id, "latency", "1", 1,
                         "2026-12-16T00:00:00Z", [item.event_id], {}, {}, {}, "latency")
    args = {"config_version": 1, "hypothesis": "latency", "evidence_ids": [item.event_id],
            "changes": {"unknown": {"value": 1}}, "expected_improvement": "latency",
            "risks": "risk", "assumptions": "assumption", "replay_criteria": "criterion"}
    with pytest.raises(ValidationError):
        call(db, account.app_id, incident, "propose_config_change", args)
    args["changes"] = {"retry": {"max_attempts": 1, "backoff_ms": 100}}
    db.update(account.app_id, 1, Settings())
    with pytest.raises(ValueError, match="stale_config"):
        call(db, account.app_id, incident, "propose_config_change", args)
    args["config_version"] = 2
    args["changes"] = {"retry": {"max_attempts": 1, "backoff_ms": 250}}
    with pytest.raises(ValueError, match="unchanged_config"):
        call(db, account.app_id, incident, "propose_config_change", args)
