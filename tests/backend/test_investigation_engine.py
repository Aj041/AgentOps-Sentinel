import asyncio
import json

import pytest

from sentinel.incidents import detail, record
from sentinel.models import Event
from sentinel.orchestrator.engine import Limits, investigate
from sentinel.orchestrator.provider import ScriptedProvider


def response(message):
    return {"usage": {"prompt_tokens": 100, "completion_tokens": 20},
            "choices": [{"message": message}]}


def tool(name, arguments):
    return {"id": "call1", "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}


def proposal(event_id):
    return {"config_version": 1, "hypothesis": "iterations", "evidence_ids": [event_id],
            "changes": {"agent": {"max_iterations": 2, "token_budget": 2048}},
            "expected_improvement": "reduce cost", "risks": "lower completion",
            "assumptions": "stable workload", "replay_criteria": "completion and latency acceptable"}


@pytest.mark.parametrize("category", ["latency", "runaway", "rate_limit"])
def test_scripted_model_selects_tool_and_proposes(db, account, examples, category):
    item = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(item)
    incident_id, _ = record(db, account.app_id, category, "1", 1, "2026-12-16T00:00:00Z",
                            [item.event_id], {}, {}, {}, category)
    first = response({"tool_calls": [tool("query_metrics", {}),
                                     tool("propose_config_change", proposal(item.event_id))]})
    second = response({"content": json.dumps({"hypotheses": [{"explanation": "possible cause",
                                          "evidence_ids": [item.event_id]}]})})
    result = asyncio.run(investigate(db, account.app_id, incident_id, ScriptedProvider([first, second])))
    assert result["status"] == "COMPLETED"
    assert [x["tool"] for x in result["tool_history"]] == ["query_metrics", "propose_config_change"]
    assert result["input_tokens"] == 200 and result["output_tokens"] == 40
    assert detail(db, account.app_id, incident_id)["state"] == "PROPOSED"
    assert db.active(account.app_id).version == 1


@pytest.mark.parametrize("reply,expected", [
    (response({"tool_calls": [tool("unknown", {})]}), "invalid_tool"),
    (response({"tool_calls": [tool("query_metrics", {}), tool("query_metrics", {})]}), "duplicate_tool"),
    (response({"content": "not json"}), "invalid_or_failed_investigation"),
])
def test_failures_require_review(db, account, examples, reply, expected):
    item = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(item)
    incident_id, _ = record(db, account.app_id, "latency", "1", 1, "2026-12-16T00:00:00Z",
                            [item.event_id], {}, {}, {}, "latency")
    result = asyncio.run(investigate(db, account.app_id, incident_id, ScriptedProvider([reply])))
    assert result["status"] == "FAILED" and result["error"] == expected
    assert detail(db, account.app_id, incident_id)["state"] == "REVIEW_REQUIRED"


def test_token_budget_fails_before_inference(db, account, examples):
    item = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(item)
    incident_id, _ = record(db, account.app_id, "latency", "1", 1, "2026-12-16T00:00:00Z",
                            [item.event_id], {}, {}, {}, "latency")
    result = asyncio.run(investigate(db, account.app_id, incident_id, ScriptedProvider([]), Limits(max_tokens=1)))
    assert result["error"] == "token_budget"


def test_investigation_api_permission_and_mock(call, db, account, examples, monkeypatch):
    import secrets
    from sentinel.models import Registration
    item = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(item)
    incident_id, _ = record(db, account.app_id, "latency", "1", 1, "2026-12-16T00:00:00Z",
                            [item.event_id], {}, {}, {}, "latency")
    operator = secrets.token_urlsafe(32)
    monkeypatch.setenv("SENTINEL_OPERATOR_TOKEN", operator)
    base = f"/apps/{account.app_id}"
    path = base + f"/incidents/{incident_id}/investigations"
    assert call("POST", path, account.app_token).status_code == 401
    response = call("POST", path, operator)
    assert response.status_code == 201
    report = response.json()
    assert report["provider"] == "mock" and report["status"] == "COMPLETED"
    assert report.keys() == examples["investigation_report"].keys()
    investigation_id = report["investigation_id"]
    for suffix in ("", "/report", "/proposal"):
        assert call("GET", base + f"/investigations/{investigation_id}" + suffix, account.app_token).status_code == 200
    assert call("GET", base + f"/investigations/{investigation_id}", account.app_token).json().keys() == examples["investigation_status"].keys()
    assert call("GET", base + f"/investigations/{investigation_id}/proposal", account.app_token).json().keys() == examples["investigation_proposal"].keys()
    other = db.register(Registration(name="other"))
    assert call("GET", f"/apps/{other.app_id}/investigations/{investigation_id}/report",
                other.app_token).status_code == 404
    assert call("POST", path, operator).status_code == 409


def test_deadline_and_rate_limit_fail_closed(db, account, examples):
    import httpx
    class TimeoutProvider:
        name = "mock"
        model = "mock-v1"
        async def infer(self, messages, tools, max_output, timeout):
            await asyncio.sleep(0.1)
    class RateLimited:
        name = "mock"
        model = "mock-v1"
        async def infer(self, messages, tools, max_output, timeout):
            request = httpx.Request("POST", "https://example.invalid")
            raise httpx.HTTPStatusError("limited", request=request,
                                        response=httpx.Response(429, request=request))
    item = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(item)
    for category, provider, expected in [("latency", TimeoutProvider(), "timeout"),
                                         ("runaway", RateLimited(), "provider_rate_limited")]:
        incident_id, _ = record(db, account.app_id, category, "1", 1, "2026-12-16T00:00:00Z",
                                [item.event_id], {}, {}, {}, category)
        result = asyncio.run(investigate(db, account.app_id, incident_id, provider,
                                          Limits(request_seconds=0.01)))
        assert result["status"] == "FAILED" and result["error"] == expected
        assert any(x["event_type"] == "inference_failed" for x in result["events"])


def test_call_and_tool_budgets(db, account, examples):
    item = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(item)
    incident_id, _ = record(db, account.app_id, "latency", "1", 1, "2026-12-16T00:00:00Z",
                            [item.event_id], {}, {}, {}, "latency")
    calls = [response({"tool_calls": [tool("search_runbooks", {"query": f"latency {i}"})]})
             for i in range(3)]
    result = asyncio.run(investigate(db, account.app_id, incident_id, ScriptedProvider(calls)))
    assert result["error"] == "call_budget"
    assert len([x for x in result["events"] if x["event_type"] == "inference_started"]) == 3
    incident_id, _ = record(db, account.app_id, "runaway", "1", 1, "2026-12-16T00:00:00Z",
                            [item.event_id], {}, {}, {}, "runaway")
    reply = response({"tool_calls": [tool("search_runbooks", {"query": f"cache {i}"}) for i in range(7)]})
    result = asyncio.run(investigate(db, account.app_id, incident_id, ScriptedProvider([reply])))
    assert result["error"] == "tool_budget" and len(result["tool_history"]) == 6


def test_stale_proposal_fails_closed(db, account, examples):
    from sentinel.models import Settings
    item = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(item)
    incident_id, _ = record(db, account.app_id, "latency", "1", 1, "2026-12-16T00:00:00Z",
                            [item.event_id], {}, {}, {}, "latency")
    class ChangingProvider:
        name, model = "mock", "mock-v1"
        count = 0
        async def infer(self, messages, tools, max_output, timeout):
            self.count += 1
            if self.count == 1:
                return response({"tool_calls": [tool("propose_config_change", proposal(item.event_id))]})
            db.update(account.app_id, 1, Settings())
            return response({"content": json.dumps({"hypotheses": [{"explanation": "possible",
                                            "evidence_ids": [item.event_id]}]})})
    result = asyncio.run(investigate(db, account.app_id, incident_id, ChangingProvider()))
    assert result["error"] == "stale_config" and result["proposal"] is None
    assert detail(db, account.app_id, incident_id)["state"] == "REVIEW_REQUIRED"


def test_invalid_evidence_rejected(db, account, examples):
    from uuid import uuid4
    item = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(item)
    incident_id, _ = record(db, account.app_id, "latency", "1", 1, "2026-12-16T00:00:00Z",
                            [item.event_id], {}, {}, {}, "latency")
    invalid = proposal(str(uuid4()))
    result = asyncio.run(investigate(db, account.app_id, incident_id,
                         ScriptedProvider([response({"tool_calls": [tool("propose_config_change", invalid)]})])))
    assert result["error"] == "invalid_evidence"
    assert result["proposal"] is None
