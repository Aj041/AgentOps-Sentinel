"""Strict wire and persisted models for API v1."""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Id = Annotated[str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")]
Version = Annotated[int, Field(ge=1, le=2**63 - 1)]
Amount = Annotated[float, Field(ge=0, le=1_000_000)]
Provider = Literal["mock", "openai", "anthropic"]
Operand = Annotated[int, Field(ge=-1000, le=1000)]


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False)


class Registration(StrictModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")


class Registered(StrictModel):
    app_id: Id
    app_token: str = Field(repr=False)


class Cache(StrictModel):
    enabled: bool = False
    mode: Literal["exact"] = "exact"
    ttl_s: int = Field(default=60, ge=1, le=86400)


class Agent(StrictModel):
    max_iterations: int = Field(default=3, ge=1, le=10)
    token_budget: int = Field(default=2048, ge=1, le=32768)


class Retry(StrictModel):
    max_attempts: int = Field(default=1, ge=1, le=3)
    backoff_ms: int = Field(default=250, ge=0, le=5000)


class Providers(StrictModel):
    primary: Provider = "mock"
    fallback: Provider | None = None

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if self.primary == self.fallback:
            raise ValueError("fallback must differ from primary")
        return self


class Settings(StrictModel):
    cache: Cache = Cache()
    agent: Agent = Agent()
    retry: Retry = Retry()
    provider: Providers = Providers()


class Config(Settings):
    version: Version
    parent_version: Version | None
    applied_by: Literal["bootstrap", "operator", "rollback"]

    @model_validator(mode="after")
    def lineage(self) -> Self:
        if self.parent_version != (self.version - 1 or None):
            raise ValueError("invalid parent")
        if (self.version == 1) != (self.applied_by == "bootstrap"):
            raise ValueError("invalid origin")
        return self


class Pricing(StrictModel):
    input_usd_per_million: Amount
    output_usd_per_million: Amount


class EventCreated(StrictModel):
    event_id: Id


class Event(EventCreated):
    app_id: Id
    request_id: Id
    timestamp: str = Field(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?Z$")
    config_version: Version
    latency_ms: float = Field(ge=0, le=86_400_000)
    tokens_in: int = Field(ge=0, le=10_000_000)
    tokens_out: int = Field(ge=0, le=10_000_000)
    iterations: int = Field(ge=0, le=10_000)
    cache_hit: bool
    provider: Provider
    model: Literal["mock-v1", "gpt-4o-mini", "claude-3-5-haiku"]
    status: Literal["ok", "error"]
    error_category: Literal["timeout", "rate_limit", "provider_error", "invalid_output", "internal"] | None
    prompt_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    task_completed: bool
    estimated_cost: Amount | None
    pricing_assumptions: Pricing | None
    replay_case_id: Id | None = None

    @field_validator("timestamp")
    @classmethod
    def normalize(cls, value: str) -> str:
        return datetime.fromisoformat(value).isoformat().replace("+00:00", "Z")

    @model_validator(mode="after")
    def consistent(self) -> Self:
        models = {"mock": "mock-v1", "openai": "gpt-4o-mini", "anthropic": "claude-3-5-haiku"}
        if self.model != models[self.provider]:
            raise ValueError("invalid provider/model")
        if (self.estimated_cost is None) != (self.pricing_assumptions is None):
            raise ValueError("price and assumptions must both be known or unknown")
        if (self.status == "ok") != (self.error_category is None):
            raise ValueError("invalid error category")
        if self.status == "error" and self.task_completed:
            raise ValueError("failed task cannot be complete")
        return self


class DemoInput(StrictModel):
    task: Literal["add", "subtract"]
    left: Operand
    right: Operand


class RagInput(StrictModel):
    task: Literal["rag"]
    corpus_version: Literal["sentinel-synthetic-v1"]
    fixture_id: str = Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-5[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


ReplayInput = Annotated[DemoInput | RagInput, Field(discriminator="task")]


class ReplayCreated(StrictModel):
    replay_case_id: Id


class Replay(ReplayCreated):
    app_id: Id
    input: ReplayInput
