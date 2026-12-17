"""FastAPI service exposing the Sentinel-instrumented target RAG agent."""

from __future__ import annotations

import os
import secrets
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from client.config_manager import ConfigState, ConfigStatus
from client.config_schema import RuntimeConfig
from target_app.agent import TargetAgent
from target_app.defaults import BASELINE_TARGET_CONFIG
from target_app.mock_provider import FaultState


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


class FaultControlRequest(BaseModel):
    """Admin-only fault injection toggle payload for POST /_faults."""

    reset: bool = False
    slow_mode: bool | None = None
    slow_extra_latency_ms: float | None = Field(default=None, ge=0.0, le=30000.0)
    slow_fraction: float | None = Field(default=None, ge=0.0, le=1.0)
    loop_mode: bool | None = None
    rate_limit_mode: bool | None = None
    rate_limit_window_seconds: float | None = Field(default=None, gt=0.0, le=3600.0)
    rate_limit_max_calls: int | None = Field(default=None, ge=0, le=10000)


def create_app(
    agent: TargetAgent | None = None,
    *,
    fault_control_secret: str | None = None,
) -> FastAPI:
    """Create the target_app FastAPI instance.

    POST /_faults is disabled (returns 404) unless FAULT_CONTROL_SECRET is
    explicitly configured. Never enable it in a shared or public deployment.
    """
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

    @service.post("/_faults")
    async def control_faults(
        payload: FaultControlRequest,
        x_fault_secret: str | None = Header(default=None, alias="X-Fault-Secret"),
    ) -> dict[str, Any]:
        expected = (
            fault_control_secret
            if fault_control_secret is not None
            else os.getenv("FAULT_CONTROL_SECRET", "")
        ).strip()
        if not expected:
            raise HTTPException(status_code=404, detail="fault_control_disabled")
        if not x_fault_secret or not secrets.compare_digest(x_fault_secret, expected):
            raise HTTPException(status_code=401, detail="unauthorized")

        provider = getattr(resolved_agent, "_provider", None)
        fs = getattr(provider, "fault_state", None)
        if not isinstance(fs, FaultState):
            raise HTTPException(status_code=409, detail="fault_state_unavailable")

        if payload.reset:
            defaults = FaultState()
            fs.slow_mode = defaults.slow_mode
            fs.slow_extra_latency_ms = defaults.slow_extra_latency_ms
            fs.slow_fraction = defaults.slow_fraction
            fs.loop_mode = defaults.loop_mode
            fs.rate_limit_mode = defaults.rate_limit_mode
            fs.rate_limit_window_seconds = defaults.rate_limit_window_seconds
            fs.rate_limit_max_calls = defaults.rate_limit_max_calls
            reset_fn = getattr(provider, "reset_rate_limit_window", None)
            if callable(reset_fn):
                reset_fn()
        else:
            if payload.slow_mode is not None:
                fs.slow_mode = payload.slow_mode
            if payload.slow_extra_latency_ms is not None:
                fs.slow_extra_latency_ms = payload.slow_extra_latency_ms
            if payload.slow_fraction is not None:
                fs.slow_fraction = payload.slow_fraction
            if payload.loop_mode is not None:
                fs.loop_mode = payload.loop_mode
            if payload.rate_limit_mode is not None:
                fs.rate_limit_mode = payload.rate_limit_mode
            if payload.rate_limit_window_seconds is not None:
                fs.rate_limit_window_seconds = payload.rate_limit_window_seconds
            if payload.rate_limit_max_calls is not None:
                fs.rate_limit_max_calls = payload.rate_limit_max_calls

        return {"fault_state": resolved_agent.fault_state()}

    return service


app = create_app()
