"""Validated replay adapter and policy contracts."""
from typing import Literal, Protocol, Self

from pydantic import Field, model_validator

from sentinel.models import ReplayInput, Settings, StrictModel


class Result(StrictModel):
    output: int | None
    task_completed: bool
    latency_ms: float = Field(ge=0, le=86_400_000)
    tokens_in: int = Field(ge=0, le=10_000_000)
    tokens_out: int = Field(ge=0, le=10_000_000)
    iterations: int = Field(ge=0, le=10000)
    cache_hit: bool
    provider: Literal["mock", "openai", "anthropic"]
    model: str = Field(min_length=1, max_length=100)
    status: Literal["ok", "error"]
    error_category: Literal["rate_limit", "timeout", "provider_error", "invalid_output", "internal"] | None
    estimated_cost: float | None = Field(ge=0, le=1_000_000)
    attempts: int = Field(default=1, ge=1, le=100)
    fallback_used: bool = False

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        if (self.status == "ok") != (self.error_category is None):
            raise ValueError("inconsistent request status")
        if self.status == "error" and self.task_completed:
            raise ValueError("failed request cannot complete")
        return self


class Policy(StrictModel):
    version: Literal["1"] = "1"
    min_samples: int = Field(default=50, ge=1, le=200)
    max_samples: int = Field(default=200, ge=50, le=200)
    deadline_s: float = Field(default=30, gt=0, le=90)
    latency_improvement: float = Field(default=0.3, ge=0, le=1)
    cache_hit_rate: float = Field(default=0.4, ge=0, le=1)
    token_reduction: float = Field(default=0.25, ge=0, le=1)
    completion_drop: float = Field(default=0.02, ge=0, le=1)
    success_rate: float = Field(default=0.98, ge=0, le=1)

    @model_validator(mode="after")
    def validate_samples(self) -> Self:
        if self.min_samples > self.max_samples:
            raise ValueError("minimum samples exceed maximum")
        return self


class TargetResult(Result):
    answer_hash: str | None
    quality_passed: bool
    total_attempts: int = Field(ge=1, le=100)
    usage_source: Literal["mock_estimate", "cache_hit"]
    clock_type: Literal["virtual", "monotonic"]


class Adapter(Protocol):
    mode: Literal["mock", "real"]
    name: str
    version: str

    def new_context(self) -> object: ...

    async def execute(self, case: ReplayInput, config: Settings, fixtures: dict,
                      context: object) -> Result: ...
