import asyncio
import json

import httpx
import pytest

from sentinel.orchestrator.provider import GroqProvider
from sentinel.orchestrator.live_smoke import run


def test_groq_native_request(monkeypatch):
    requests = []
    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 2}})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(
        transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setenv("GROQ_API_KEY", "offline-placeholder")
    from sentinel.orchestrator.compact import compact_definitions
    asyncio.run(GroqProvider().infer([{"role": "user", "content": "test"}], compact_definitions(), 100, 1))
    assert len(requests) == 1
    request = requests[0]
    assert str(request.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert request.headers["Authorization"] == "Bearer offline-placeholder"
    body = json.loads(request.content)
    assert body["model"] == "qwen/qwen3.8-27b"
    assert body["parallel_tool_calls"] is True and body["tool_choice"] == "auto"
    assert body["max_completion_tokens"] == 100
    assert "max_tokens" not in body


class OfflineGroq(GroqProvider):
    def __init__(self, error=None):
        self.error = error
        self.calls = 0

    async def infer(self, messages, tools, max_output, timeout):
        self.calls += 1
        if isinstance(self.error, int):
            req = httpx.Request("POST", self.endpoint)
            raise httpx.HTTPStatusError("offline", request=req, response=httpx.Response(self.error, request=req))
        if self.error == "invalid":
            return {"choices": []}
        context = json.loads(messages[1]["content"])
        event_id = context["event_ids"][0]
        if self.calls == 1:
            proposal = {"config_version": 1, "hypothesis": "Repeated work", "evidence_ids": [event_id],
                        "changes": {"cache": {"enabled": True, "mode": "exact", "ttl_s": 60}},
                        "expected_improvement": "Lower latency", "risks": "Staleness",
                        "assumptions": "Cacheable", "replay_criteria": "Correctness and p95"}
            message = {"tool_calls": [{"id": "a", "type": "function", "function": {"name": "search_runbooks", "arguments": '{"query":"latency","limit":1}'}},
                                      {"id": "b", "type": "function", "function": {"name": "propose_config_change", "arguments": json.dumps(proposal)}}]}
        else:
            assert tools == []
            assert context["validated_proposal"]["evidence_ids"] == [event_id]
            assert "search_runbooks" in context["tool_evidence"]
            message = {"content": json.dumps({"hypotheses": [{"explanation": "Repeated work", "evidence_ids": [event_id]}]})}
        return {"choices": [{"message": message}], "usage": {"prompt_tokens": 800, "completion_tokens": 100}}


def test_offline_smoke_parallel_tools_and_usage(db):
    provider = OfflineGroq()
    report = asyncio.run(run(db, provider))
    assert report["status"] == "COMPLETED" and report["proposal_validated"]
    assert report["inference_requests"] == provider.calls == 2
    assert report["reported_input_tokens"] == 1600 and report["reported_output_tokens"] == 200
    assert report["active_version_before"] == report["active_version_after"] == 1
    assert all(e["payload"]["estimated_input_tokens"] + e["payload"]["output_token_limit"] <= 6000
               for e in report["events"] if e["event_type"] == "inference_started")


@pytest.mark.parametrize(("error", "expected"), [(401, "provider_auth_failed"), (429, "provider_rate_limited"), ("invalid", "missing_usage")])
def test_groq_failure_stops_without_retry(db, error, expected):
    provider = OfflineGroq(error)
    report = asyncio.run(run(db, provider))
    assert report["status"] == "FAILED" and report["error"] == expected
    assert provider.calls == report["inference_requests"] == 1
    assert report["active_version_after"] == 1


def test_groq_budget_exhaustion_stops_before_next_request(db):
    class ExpensiveGroq(OfflineGroq):
        async def infer(self, messages, tools, max_output, timeout):
            reply = await super().infer(messages, tools, max_output, timeout)
            reply["usage"]["completion_tokens"] = max_output + 1
            return reply
    provider = ExpensiveGroq()
    report = asyncio.run(run(db, provider))
    assert report["status"] == "FAILED" and report["error"] == "token_budget"
    assert provider.calls == 1
    started = next(e["payload"] for e in report["events"] if e["event_type"] == "inference_started")
    assert report["reported_output_tokens"] > started["output_token_limit"]
    assert report["active_version_after"] == 1


def test_groq_malformed_parallel_calls_are_not_executed(db):
    class MalformedGroq(OfflineGroq):
        async def infer(self, messages, tools, max_output, timeout):
            reply = await super().infer(messages, tools, max_output, timeout)
            reply["choices"][0]["message"]["tool_calls"][1]["id"] = "a"
            return reply
    provider = MalformedGroq()
    report = asyncio.run(run(db, provider))
    assert report["error"] == "invalid_provider_response"
    assert provider.calls == 1
    assert not any(e["event_type"] == "tool_started" for e in report["events"])


def test_groq_pre_request_budget_prevents_inference(db, monkeypatch):
    from sentinel.orchestrator import live_smoke
    from sentinel.orchestrator.engine import Limits

    monkeypatch.setattr(live_smoke, "Limits", lambda **kwargs: Limits(max_tokens=1))
    provider = OfflineGroq()
    report = asyncio.run(run(db, provider))
    assert report["error"] == "token_budget"
    assert provider.calls == report["inference_requests"] == 0
    assert report["active_version_after"] == 1
    blocked = next(e["payload"] for e in report["events"] if e["event_type"] == "inference_budget_blocked")
    assert blocked["remaining_tokens"] == 1
    assert blocked["required_tokens"] > blocked["remaining_tokens"]


@pytest.mark.parametrize(("status", "code", "kind", "expected"), [
    (400, "tool_use_failed", "invalid_request_error", "provider_bad_request"),
    (401, "invalid_api_key", "authentication_error", "provider_auth_failed"),
    (429, "rate_limit_exceeded", "rate_limit_error", "provider_rate_limited"),
    (503, "service_unavailable", "server_error", "provider_server_error"),
])
def test_http_failure_diagnostics_are_sanitized(db, monkeypatch, status, code, kind, expected):
    requests = []
    secret = "offline-secret-key-for-test"
    def handler(request):
        requests.append(request)
        return httpx.Response(status, headers={"x-request-id": "req_test123",
                                               "authorization": "Bearer " + secret},
                              json={"error": {"code": code, "type": kind,
                                  "message": "private prompt " + secret,
                                  "failed_generation": "private generated tool arguments"}})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(
        transport=httpx.MockTransport(handler), **kwargs))
    monkeypatch.setenv("GROQ_API_KEY", secret)
    report = asyncio.run(run(db, GroqProvider()))
    assert report["status"] == "FAILED" and report["error"] == expected
    assert report["inference_requests"] == len(requests) == 1
    assert report["reported_input_tokens"] is None and report["reported_output_tokens"] is None
    failure = next(e["payload"] for e in report["events"] if e["event_type"] == "inference_failed")
    assert failure["http_status"] == status
    assert failure["provider_error_code"] == code and failure["provider_error_type"] == kind
    assert failure["request_id"] == "req_test123"
    assert failure["model"] == GroqProvider.model
    assert failure["duration_ms"] >= 0 and failure["error_description"]
    assert failure["reported_input_tokens"] is None and failure["reported_output_tokens"] is None
    serialized = json.dumps(report)
    for sensitive in (secret, "private prompt", "private generated tool arguments", "failed_generation", "authorization"):
        assert sensitive not in serialized
    assert report["active_version_after"] == 1


def test_unrecognized_error_metadata_is_discarded():
    from sentinel.orchestrator.provider import http_diagnostics
    response = httpx.Response(400, headers={"x-request-id": "private prompt"})
    result = http_diagnostics(response, b'{"error":{"code":"private raw output","type":"secret","message":"private"}}')
    assert result["provider_error_code"] is None
    assert result["provider_error_type"] is None
    assert result["request_id"] is None
    assert result["error_description"] == "Provider rejected the request."


def test_three_call_latency_investigation_fits_budget(db):
    from sentinel.orchestrator.engine import tool_definitions
    from sentinel.orchestrator.tools import call
    from sentinel.incidents import detail

    class ThreeCalls(GroqProvider):
        def __init__(self):
            self.estimates = []
            self.usage = []
            self.original_estimates = []

        async def infer(self, messages, tools, max_output, timeout):
            index = len(self.estimates)
            size = len(json.dumps([messages, tools], separators=(",", ":")).encode())
            estimate = (size + 1) // 2 + 256
            self.estimates.append(estimate)
            context = json.loads(messages[1]["content"])
            if index == 0:
                assert max_output == 768
                assert "native function calls" in messages[0]["content"]
                assert "Use {} for query_metrics and get_traces" in messages[0]["content"]
                calls = [{"id": key, "type": "function", "function": {"name": name, "arguments": "{}"}}
                         for key, name in (("a", "query_metrics"), ("b", "get_traces"))]
                message = {"tool_calls": calls}
                with db.connect() as conn:
                    app_id, incident_id = conn.execute("SELECT app_id, incident_id FROM incidents").fetchone()
                incident = detail(db, app_id, incident_id)
                old_context = {k: incident[k] for k in ("category", "baseline", "observed", "thresholds", "event_ids")}
                old_context["active_config"] = db.active(app_id).model_dump()
                old_messages = [{"role": "system", "content": "Investigate using tools. End with JSON object containing ranked hypotheses, each with explanation and evidence_ids. Call propose_config_change with evidence before ending. Do not invent evidence."},
                                {"role": "user", "content": json.dumps(old_context, separators=(",", ":"))}]
                def old_estimate():
                    return (len(json.dumps([old_messages, tool_definitions()], separators=(",", ":")).encode()) + 1) // 2 + 256
                self.original_estimates.append(old_estimate())
                old_messages.append({"role": "assistant", "content": None, "tool_calls": calls})
                for entry in calls:
                    name = entry["function"]["name"]
                    result = call(db, app_id, incident_id, name, {})
                    if name == "get_traces":
                        result = {"traces": result["traces"][:5], "truncated": len(result["traces"]) > 5}
                    old_messages.append({"role": "tool", "tool_call_id": entry["id"],
                                         "content": json.dumps(result, separators=(",", ":"))})
                self.original_estimates.append(old_estimate())
                output = 29
            elif index == 1:
                tool_results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
                assert tool_results[0]["observed"]["observed_p95_ms"] == 250
                assert len(tool_results[1]["representatives"]) == 1
                alias = tool_results[1]["representatives"][0]["id"]
                self.alias = alias
                proposal = {"config_version": 1,"hypothesis": "Repeated work","evidence_ids": [alias],
                            "changes": {"cache": {"enabled": True,"mode": "exact","ttl_s": 60}},
                            "expected_improvement": "Reduce latency","risks": "Stale cache",
                            "assumptions": "Cacheable workload","replay_criteria": "Preserve correctness and reduce p95"}
                message = {"tool_calls": [{"id": "c","type": "function","function": {
                    "name": "propose_config_change","arguments": json.dumps(proposal)}}]}
                output = 150
            else:
                assert tools == []
                assert context["validated_proposal"]["evidence_ids"] == [self.alias]
                assert "query_metrics" in context["tool_evidence"] and "get_traces" in context["tool_evidence"]
                message = {"content": json.dumps({"hypotheses": [
                    {"explanation": "Repeated work may increase latency", "evidence_ids": [self.alias]}]})}
                output = 60
            # Offline usage assumption based on the observed 2416/2934 ratio.
            tokens_in = round(estimate * 2416 / 2934)
            self.usage.append((tokens_in, output))
            assert output <= max_output
            return {"choices": [{"message": message}], "usage": {"prompt_tokens": tokens_in, "completion_tokens": output}}

    provider = ThreeCalls()
    report = asyncio.run(run(db, provider))
    print("Original estimates:", provider.original_estimates, "compact estimates:", provider.estimates,
          "simulated usage:", provider.usage)
    assert report["status"] == "COMPLETED" and report["proposal_validated"]
    assert report["inference_requests"] == 3
    assert report["reported_input_tokens"] + report["reported_output_tokens"] <= 6000
    assert set(report["proposal"]["evidence_ids"]) <= set(report["evidence"])
    assert set(report["hypotheses"][0]["evidence_ids"]) <= set(report["evidence"])
    assert report["active_version_after"] == 1


def test_compact_schemas_preserve_required_properties_defaults_and_constraints():
    from sentinel.orchestrator.compact import compact_definitions
    from sentinel.orchestrator.tools import SCHEMAS

    def without_titles(value):
        if isinstance(value, dict):
            return {key: without_titles(item) for key, item in value.items() if key != "title"}
        if isinstance(value, list):
            return [without_titles(item) for item in value]
        return value

    for definition in compact_definitions():
        function = definition["function"]
        name = function["name"]
        expected = without_titles(SCHEMAS[name].model_json_schema())
        if name == "propose_config_change":
            expected["properties"]["evidence_ids"]["items"] = {
                "type": "string", "pattern": "^e[1-9][0-9]{0,2}$"}
        assert function["parameters"] == expected
        assert function["parameters"]["additionalProperties"] is False
        if name in ("query_metrics", "get_traces"):
            assert function["parameters"]["properties"] == {}
            assert "Arguments: {}" in function["description"]


def test_first_request_output_is_bounded_by_remaining_tokens(db, monkeypatch):
    from sentinel.orchestrator import live_smoke
    from sentinel.orchestrator.engine import Limits

    monkeypatch.setattr(live_smoke, "Limits", lambda **kwargs: Limits(max_tokens=2500, max_output=768))
    report = asyncio.run(run(db, OfflineGroq(400)))
    started = next(e["payload"] for e in report["events"] if e["event_type"] == "inference_started")
    assert 0 < started["output_token_limit"] < 768
    assert started["output_token_limit"] + started["estimated_input_tokens"] == 2500
    assert report["inference_requests"] == 1


@pytest.mark.parametrize("invalid", ["unknown_alias", "unsupported_field"])
def test_compacted_proposal_preserves_server_validation(db, invalid):
    class InvalidProposal(OfflineGroq):
        async def infer(self, messages, tools, max_output, timeout):
            reply = await super().infer(messages, tools, max_output, timeout)
            function = reply["choices"][0]["message"]["tool_calls"][1]["function"]
            proposal = json.loads(function["arguments"])
            if invalid == "unknown_alias":
                proposal["evidence_ids"] = ["e999"]
            else:
                proposal["changes"]["endpoint"] = "unsupported"
            function["arguments"] = json.dumps(proposal)
            return reply
    provider = InvalidProposal()
    result = asyncio.run(run(db, provider))
    assert result["status"] == "FAILED" and result["proposal"] is None
    assert provider.calls == 1 and result["active_version_after"] == 1
