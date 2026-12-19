"""Provider interface and a scriptable offline provider."""
import json
import os
import re
from typing import Protocol

import httpx


# Provider error bodies can echo prompts, generated arguments or credentials.
# Only recognized metadata is retained. Descriptions are controlled summaries.
ERROR_CODES = {
    "invalid_request_error", "invalid_request", "invalid_api_key", "authentication_error",
    "permission_denied", "rate_limit_exceeded", "rate_limit_error", "insufficient_quota",
    "model_not_found", "model_decommissioned", "tool_use_failed", "tool_choice_required",
    "context_length_exceeded", "invalid_json", "server_error", "internal_server_error",
    "service_unavailable", "invalid_parameter", "unsupported_parameter", "invalid_value",
    "tokens", "requests", "overloaded_error", "invalid_tool_call",
}
ERROR_DESCRIPTIONS = {
    "tool_use_failed": "Provider could not produce a valid tool call.",
    "invalid_tool_call": "Provider rejected a tool call.",
    "context_length_exceeded": "Provider context limit exceeded.",
    "model_not_found": "Requested model was not found or accessible.",
    "model_decommissioned": "Requested model is no longer available.",
    "invalid_parameter": "Provider rejected a request parameter.",
    "unsupported_parameter": "Provider reported an unsupported request parameter.",
    "invalid_value": "Provider rejected a request value.",
    "insufficient_quota": "Provider reported insufficient quota.",
}


def http_diagnostics(response: httpx.Response, body: bytes = b"") -> dict:
    try:
        payload = json.loads(body)
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
    except (ValueError, UnicodeError):
        error = {}
    if not isinstance(error, dict):
        error = {}
    def recognized(value):
        return value if isinstance(value, str) and value in ERROR_CODES else None

    code, kind = recognized(error.get("code")), recognized(error.get("type"))
    status = response.status_code
    description = ERROR_DESCRIPTIONS.get(code)
    if description is None:
        description = {
            400: "Provider rejected the request.",
            401: "Provider authentication failed.",
            403: "Provider denied access.",
            429: "Provider rate or quota limit reached.",
        }.get(status, "Provider service error." if status >= 500 else "Provider HTTP request failed.")
    request_id = response.headers.get("x-request-id") or response.headers.get("request-id")
    # Accept only recognized opaque ID shapes; never retain arbitrary header text.
    if not request_id or not re.fullmatch(r"(?:req_[A-Za-z0-9_-]{1,100}|[0-9a-fA-F-]{36})", request_id):
        request_id = None
    if request_id and any(key and key in request_id for key in
                          (os.getenv("GROQ_API_KEY"), os.getenv("OPENAI_API_KEY"))):
        request_id = None
    return {"http_status": status, "provider_error_code": code, "provider_error_type": kind,
            "error_description": description, "request_id": request_id}


class ProviderHTTPError(httpx.HTTPStatusError):
    def __init__(self, response: httpx.Response, diagnostics: dict):
        super().__init__("Provider HTTP request failed", request=response.request, response=response)
        self.diagnostics = diagnostics


class Provider(Protocol):
    name: str
    model: str

    async def infer(self, messages: list[dict], tools: list[dict],
                    max_output: int, timeout: float) -> dict: ...


class ScriptedProvider:
    name = "mock"
    model = "mock-v1"

    def __init__(self, replies: list[dict]):
        self.replies = iter(replies)

    async def infer(self, messages, tools, max_output, timeout):
        return next(self.replies)


class DemoProvider:
    """Offline synthetic provider for demonstrations, not real model inference."""
    name = "mock"
    model = "mock-v1"

    async def infer(self, messages, tools, max_output, timeout):
        incident = json.loads(messages[1]["content"])
        event_id = incident["event_ids"][0]
        usage = {"prompt_tokens": 100, "completion_tokens": 100}
        active = incident["active_config"]
        category = incident["category"]
        if category == "runaway":
            changes = {"agent": {"max_iterations": max(1, active["agent"]["max_iterations"] - 1),
                                 "token_budget": max(1, active["agent"]["token_budget"] // 2)}}
            hypothesis = "Excessive agent rounds or token use may contribute to runaway execution."
            improvement, risks = "Reduce tokens per completed task.", "Tighter limits may truncate valid tasks."
            assumptions, criteria = "Useful tasks can finish within the reduced limits.", "Verify token reduction and correct completion."
        elif category == "rate_limit":
            fallback = "anthropic" if active["provider"]["primary"] != "anthropic" else "mock"
            changes = {"retry": {"max_attempts": min(3, active["retry"]["max_attempts"] + 1),
                                  "backoff_ms": min(5000, max(500, active["retry"]["backoff_ms"] * 2))},
                       "provider": {"primary": active["provider"]["primary"], "fallback": fallback}}
            hypothesis = "Provider throttling may require bounded retries and an approved fallback."
            improvement, risks = "Recover request success.", "Retries may increase latency or cost."
            assumptions, criteria = "Fallback is available in the isolated mock workload.", "Verify success, correctness and bounded retries."
        else:
            changes = {"cache": {"enabled": not active["cache"]["enabled"], "mode": "exact", "ttl_s": 60}}
            hypothesis = "Cache settings may contribute to the observed incident."
            improvement, risks = "Potentially reduce repeated work.", "Stale cache entries may affect results."
            assumptions, criteria = "Requests are safe to cache.", "Check correctness and latency against the baseline."
        if len(messages) == 2:
            arguments = {"config_version": active["version"],
                "hypothesis": hypothesis,
                "evidence_ids": [event_id],
                "changes": changes, "expected_improvement": improvement,
                "risks": risks, "assumptions": assumptions, "replay_criteria": criteria}
            calls = [{"id": "mock_metrics", "type": "function",
                      "function": {"name": "query_metrics", "arguments": "{}"}},
                     {"id": "mock_proposal", "type": "function",
                      "function": {"name": "propose_config_change", "arguments": json.dumps(arguments)}}]
            message = {"tool_calls": calls}
        else:
            message = {"content": json.dumps({"hypotheses": [{"explanation":
                hypothesis + " Replay validation is required.",
                "evidence_ids": [event_id]}]})}
        return {"usage": usage, "choices": [{"message": message}]}


class OpenAIProvider:
    name = "openai"
    model = "gpt-4o-mini"
    endpoint = "https://api.openai.com/v1/chat/completions"
    key_variable = "OPENAI_API_KEY"

    def request_body(self, messages, tools, max_output):
        return {"model": self.model, "messages": messages, "tools": tools,
                "max_tokens": max_output}

    async def infer(self, messages, tools, max_output, timeout):
        key = os.getenv(self.key_variable, "")
        if not key:
            raise ValueError("provider_auth_unavailable")
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout), trust_env=False,
                                     follow_redirects=False) as client:
            async with client.stream("POST", self.endpoint,
                    headers={"Authorization": "Bearer " + key},
                    json=self.request_body(messages, tools, max_output)) as response:
                if not response.is_success:
                    error_body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(error_body) + len(chunk) > 16384:
                            error_body.clear()
                            break
                        error_body.extend(chunk)
                    raise ProviderHTTPError(response, http_diagnostics(response, bytes(error_body)))
                chunks = bytearray()
                async for chunk in response.aiter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > 65536:
                        raise ValueError("provider_response_too_large")
        return json.loads(chunks)


class GroqProvider(OpenAIProvider):
    name = "groq"
    model = "qwen/qwen3.8-27b"
    endpoint = "https://api.groq.com/openai/v1/chat/completions"
    key_variable = "GROQ_API_KEY"
    token_limit = 6000

    def request_body(self, messages, tools, max_output):
        body = {"model": self.model, "messages": messages,
                "max_completion_tokens": max_output}
        if tools:
            body.update(tools=tools, tool_choice="auto", parallel_tool_calls=True)
        return body
