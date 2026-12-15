"""Provider interface and a scriptable offline provider."""
import json
import os
from typing import Protocol

import httpx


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
        if len(messages) == 2:
            arguments = {"config_version": incident["active_config"]["version"],
                "hypothesis": "Cache settings may contribute to the observed incident.",
                "evidence_ids": [event_id],
                "changes": {"cache": {"enabled": not incident["active_config"]["cache"]["enabled"],
                                      "mode": "exact", "ttl_s": 60}},
                "expected_improvement": "Potentially reduce repeated work.",
                "risks": "Stale cache entries may affect results.",
                "assumptions": "Requests are safe to cache.",
                "replay_criteria": "Check correctness and latency against the baseline."}
            calls = [{"id": "mock_metrics", "type": "function",
                      "function": {"name": "query_metrics", "arguments": "{}"}},
                     {"id": "mock_proposal", "type": "function",
                      "function": {"name": "propose_config_change", "arguments": json.dumps(arguments)}}]
            message = {"tool_calls": calls}
        else:
            message = {"content": json.dumps({"hypotheses": [{"explanation":
                "Cache behavior is a possible contributor and requires replay validation.",
                "evidence_ids": [event_id]}]})}
        return {"usage": usage, "choices": [{"message": message}]}


class OpenAIProvider:
    name = "openai"
    model = "gpt-4o-mini"
    endpoint = "https://api.openai.com/v1/chat/completions"

    async def infer(self, messages, tools, max_output, timeout):
        key = os.getenv("OPENAI_API_KEY", "")
        if not key:
            raise ValueError("provider_auth_unavailable")
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout), trust_env=False,
                                     follow_redirects=False) as client:
            async with client.stream("POST", self.endpoint,
                    headers={"Authorization": "Bearer " + key},
                    json={"model": self.model, "messages": messages, "tools": tools,
                          "max_tokens": max_output}) as response:
                response.raise_for_status()
                chunks = bytearray()
                async for chunk in response.aiter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > 65536:
                        raise ValueError("provider_response_too_large")
        return json.loads(chunks)
