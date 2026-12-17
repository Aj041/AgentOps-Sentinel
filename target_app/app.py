"""FastAPI service exposing the Sentinel-instrumented target RAG agent."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from client.config_manager import ConfigState, ConfigStatus
from client.config_schema import RuntimeConfig
from target_app.agent import ConfigProviderProtocol, TargetAgent
from target_app.defaults import BASELINE_TARGET_CONFIG


class _StaticBaselineConfigManager:
    """Fallback local config manager used when create_app() is called with no args."""

    def __init__(self, initial: RuntimeConfig = BASELINE_TARGET_CONFIG) -> None:
        self._cfg = initial
        self._listeners: list[Any] = []

    def current(self) -> RuntimeConfig:
        return self._cfg

    def status(self) -> ConfigStatus:
        return ConfigStatus(
            state=ConfigState.DEFAULTS,
            current_version=self._cfg.version,
            last_success_ts=None,
            consecutive_failures=0,
            adopted_count=0,
            stale_count=0,
            rejected_count=0,
        )

    def on_config_change(self, callback: Any) -> None:
        self._listeners.append(callback)


class AskRequest(BaseModel):
    """Input body for POST /ask."""

    question: str = Field(min_length=1, max_length=4000)
    request_id: str | None = None


class AskResponse(BaseModel):
    """Response body for POST /ask."""

    answer: str
    sources: list[str]
    config_version: int
    cache_hit: bool
    iterations: int
    latency_ms: float
    status: str


def create_app(agent: TargetAgent | None = None) -> FastAPI:
    """Create the target_app FastAPI instance."""
    resolved_agent = agent
    if resolved_agent is None:
        resolved_agent = TargetAgent(
            config_manager=_StaticBaselineConfigManager(),
        )

    service = FastAPI(title="AgentOps Sentinel Target App")

    @service.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @service.get("/state")
    async def state() -> dict[str, Any]:
        return resolved_agent.state_snapshot()

    @service.post("/ask", response_model=AskResponse)
    async def ask(payload: AskRequest) -> AskResponse:
        result = resolved_agent.ask(
            payload.question,
            request_id=payload.request_id,
        )
        return AskResponse(
            answer=result.answer,
            sources=list(result.sources),
            config_version=result.config_version,
            cache_hit=result.cache_hit,
            iterations=result.iterations,
            latency_ms=result.latency_ms,
            status=result.status,
        )

    return service


app = create_app()
