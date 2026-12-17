"""Model-directed investigation with bounded calls and scoped tools."""
import asyncio
import json
from time import monotonic
from uuid import uuid4

import httpx
from pydantic import Field

from sentinel.incidents import detail
from sentinel.models import Id, StrictModel
from sentinel.store import Conflict, Store, investigation_deadline
from . import repository
from .provider import Provider
from .tools import SCHEMAS, call


class Limits(StrictModel):
    max_calls: int = Field(default=3, ge=1, le=3)
    max_tools: int = Field(default=6, ge=1, le=6)
    max_tokens: int = Field(default=12000, ge=1, le=12000)
    wall_seconds: float = Field(default=90, gt=0, le=90)
    request_seconds: float = Field(default=30, gt=0, le=30)
    max_output: int = Field(default=1024, ge=1, le=2048)


class Hypothesis(StrictModel):
    explanation: str = Field(min_length=1, max_length=500)
    evidence_ids: list[Id] = Field(min_length=1, max_length=20)


class Final(StrictModel):
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=3)


def tool_definitions() -> list[dict]:
    return [{"type": "function", "function": {"name": name, "description": name,
              "parameters": model.model_json_schema()}} for name, model in SCHEMAS.items()]


async def investigate(store: Store, app_id: str, incident_id: str, provider: Provider,
                      limits: Limits | None = None) -> dict:
    limits = limits or Limits()
    started = monotonic()
    owner_id = str(uuid4())
    deadline = started + limits.wall_seconds
    token = investigation_deadline.set(deadline)
    try:
        return await _investigate(store, app_id, incident_id, provider, limits, started, owner_id)
    finally:
        investigation_deadline.reset(token)


async def _investigate(store, app_id, incident_id, provider, limits, started, owner_id):
    def remaining():
        left = limits.wall_seconds - (monotonic() - started)
        if left <= 0:
            raise TimeoutError("deadline")
        return left

    remaining()
    investigation_id = repository.start(store, app_id, incident_id, provider.name, provider.model,
                                        owner_id=owner_id, duration=remaining())
    def add_event(event_type, payload):
        remaining()
        repository.add_event(store, app_id, investigation_id, event_type, payload, owner_id)
        remaining()

    history, evidence, hypotheses = [], [], []
    proposal = None
    input_tokens = output_tokens = 0
    success = False
    error = None
    try:
        incident = detail(store, app_id, incident_id)
        remaining()
        evidence = incident["event_ids"]
        if not evidence or len(evidence) > 100:
            raise ValueError("insufficient_or_excess_evidence")
        context = {k: incident[k] for k in ("category", "baseline", "observed", "thresholds", "event_ids")}
        context["active_config"] = store.active(app_id).model_dump()
        remaining()
        messages = [{"role": "system", "content": "Investigate using tools. End with JSON object containing ranked hypotheses, each with explanation and evidence_ids. Call propose_config_change with evidence before ending. Do not invent evidence."},
                    {"role": "user", "content": json.dumps(context)}]
        definitions = tool_definitions()
        seen = set()
        for attempt in range(limits.max_calls):
            remaining()
            # Byte count is a conservative estimate, not a provider tokenizer guarantee.
            estimated = len(json.dumps([messages, definitions], ensure_ascii=False).encode("utf-8"))
            if estimated > 48000:
                raise ValueError("conversation_too_large")
            available_output = limits.max_tokens - input_tokens - output_tokens - estimated
            max_output = min(limits.max_output, available_output)
            if max_output < 1:
                raise ValueError("token_budget")
            add_event("inference_started",
                      {"attempt": attempt + 1, "estimated_input_tokens": estimated,
                       "output_token_limit": max_output})
            attempt_started = monotonic()
            try:
                timeout = min(remaining(), limits.request_seconds)
                reply = await asyncio.wait_for(provider.infer(messages, definitions, max_output, timeout),
                                               timeout=timeout)
                remaining()
            except Exception as exc:
                if monotonic() - started < limits.wall_seconds:
                    add_event("inference_failed", {"attempt": attempt + 1,
                              "duration_ms": round((monotonic()-attempt_started)*1000, 2),
                              "error": type(exc).__name__})
                raise
            if len(json.dumps(reply, ensure_ascii=False).encode("utf-8")) > 65536:
                raise ValueError("provider_response_too_large")
            usage = reply.get("usage")
            if not isinstance(usage, dict) or "prompt_tokens" not in usage or "completion_tokens" not in usage:
                add_event("usage_unavailable", {"attempt": attempt + 1, "reported_usage": None})
                raise ValueError("missing_usage")
            used_input, used_output = usage["prompt_tokens"], usage["completion_tokens"]
            if (type(used_input) is not int or type(used_output) is not int or
                    min(used_input, used_output) < 0):
                raise ValueError("invalid_usage")
            input_tokens += used_input
            output_tokens += used_output
            add_event("inference_completed",
                {"attempt": attempt + 1, "reported_input_tokens": used_input,
                 "reported_output_tokens": used_output, "estimated_input_tokens": estimated,
                 "duration_ms": round((monotonic()-attempt_started)*1000, 2)})
            if used_input > estimated or used_output > max_output or input_tokens + output_tokens > limits.max_tokens:
                raise ValueError("token_budget")
            message = reply["choices"][0]["message"]
            calls = message.get("tool_calls") or []
            if calls:
                messages.append({"role": "assistant", "content": None, "tool_calls": calls})
                for tool in calls:
                    if len(history) >= limits.max_tools:
                        raise ValueError("tool_budget")
                    name, raw = tool["function"]["name"], tool["function"]["arguments"]
                    arguments = json.loads(raw)
                    signature = json.dumps([name, arguments], sort_keys=True)
                    if signature in seen:
                        raise ValueError("duplicate_tool")
                    seen.add(signature)
                    if monotonic() - started >= limits.wall_seconds:
                        raise TimeoutError("deadline")
                    tool_started = monotonic()
                    add_event("tool_started", {"tool": name})
                    try:
                        remaining()
                        result = call(store, app_id, incident_id, name, arguments)
                        remaining()
                        if len(json.dumps(result).encode()) > 16000:
                            raise ValueError("tool_output_too_large")
                    except Exception as exc:
                        if monotonic() - started < limits.wall_seconds:
                            add_event("tool_failed", {"tool": name, "error": type(exc).__name__})
                        raise
                    duration = round((monotonic() - tool_started) * 1000, 2)
                    history.append({"tool": name, "duration_ms": duration})
                    add_event("tool_completed", {"tool": name, "duration_ms": duration})
                    if name == "propose_config_change":
                        proposal = result
                    messages.append({"role": "tool", "tool_call_id": tool["id"], "content": json.dumps(result)})
                continue
            final = Final.model_validate_json(message["content"])
            hypotheses = [x.model_dump() for x in final.hypotheses]
            if not proposal or any(not set(x["evidence_ids"]) <= set(evidence) for x in hypotheses):
                raise ValueError("invalid_evidence_or_missing_proposal")
            if monotonic() - started >= limits.wall_seconds:
                raise TimeoutError("deadline")
            success = True
            break
        if not success:
            raise ValueError("call_budget")
    except Exception as exc:
        if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
            error = "provider_rate_limited"
        elif isinstance(exc, (TimeoutError, httpx.TimeoutException)):
            error = "timeout"
        elif isinstance(exc, ValueError) and str(exc) in {"token_budget", "tool_budget", "call_budget", "duplicate_tool", "invalid_tool", "stale_config", "invalid_evidence", "insufficient_or_excess_evidence", "missing_usage", "conversation_too_large", "provider_response_too_large"}:
            error = str(exc)
        else:
            error = "invalid_or_failed_investigation"
    # Cleanup is bounded separately so failure can be persisted after the deadline.
    cleanup = investigation_deadline.set(monotonic() + 3.0)
    try:
        try:
            repository.finish(store, app_id, investigation_id, success=success, evidence=evidence,
                              hypotheses=hypotheses, history=history, proposal=proposal,
                              input_tokens=input_tokens, output_tokens=output_tokens,
                              duration_ms=round((monotonic()-started)*1000, 2), error=error,
                              owner_id=owner_id)
        except Conflict:
            repository.recover(store, app_id)
    finally:
        investigation_deadline.reset(cleanup)
    # Retrieving the report has the store's normal bounded lock timeout.
    read_token = investigation_deadline.set(None)
    try:
        return repository.get(store, app_id, investigation_id)
    finally:
        investigation_deadline.reset(read_token)
