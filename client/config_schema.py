"""Strict configuration schema and defaults matching docs/API_CONTRACTS.md (v1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MAX_INT64 = 9223372036854775807
VALID_PROVIDERS = frozenset({"mock", "openai", "anthropic"})
VALID_APPLIED_BY = frozenset({"bootstrap", "operator", "rollback"})
VALID_CACHE_MODES = frozenset({"exact"})

_TOP_LEVEL_KEYS = frozenset({
    "version",
    "parent_version",
    "cache",
    "agent",
    "retry",
    "provider",
    "applied_by",
})
_CACHE_KEYS = frozenset({"enabled", "mode", "ttl_s"})
_AGENT_KEYS = frozenset({"max_iterations", "token_budget"})
_RETRY_KEYS = frozenset({"max_attempts", "backoff_ms"})
_PROVIDER_KEYS = frozenset({"primary", "fallback"})


class ConfigSchemaError(ValueError):
    """Raised when a configuration payload violates the strict v1 contract."""


@dataclass(frozen=True)
class CacheConfig:
    """Exact-match cache runtime settings."""

    enabled: bool
    mode: str
    ttl_s: int

    def to_dict(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "mode": self.mode, "ttl_s": self.ttl_s}


@dataclass(frozen=True)
class AgentConfig:
    """Agent loop and token budget limits."""

    max_iterations: int
    token_budget: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_iterations": self.max_iterations,
            "token_budget": self.token_budget,
        }


@dataclass(frozen=True)
class RetryConfig:
    """Bounded retry settings."""

    max_attempts: int
    backoff_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {"max_attempts": self.max_attempts, "backoff_ms": self.backoff_ms}


@dataclass(frozen=True)
class ProviderConfig:
    """Primary and optional fallback provider identifiers."""

    primary: str
    fallback: str | None

    def to_dict(self) -> dict[str, Any]:
        return {"primary": self.primary, "fallback": self.fallback}


@dataclass(frozen=True)
class RuntimeConfig:
    """Validated immutable runtime configuration snapshot."""

    version: int
    parent_version: int | None
    cache: CacheConfig
    agent: AgentConfig
    retry: RetryConfig
    provider: ProviderConfig
    applied_by: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "parent_version": self.parent_version,
            "cache": self.cache.to_dict(),
            "agent": self.agent.to_dict(),
            "retry": self.retry.to_dict(),
            "provider": self.provider.to_dict(),
            "applied_by": self.applied_by,
        }


# Safe built-in fallback used only when neither backend nor LKG disk file is available.
# Uses version=0 so the server's initial bootstrap version (1) is monotonically adopted.
DEFAULT_CONFIG = RuntimeConfig(
    version=0,
    parent_version=None,
    cache=CacheConfig(enabled=False, mode="exact", ttl_s=60),
    agent=AgentConfig(max_iterations=3, token_budget=2048),
    retry=RetryConfig(max_attempts=1, backoff_ms=250),
    provider=ProviderConfig(primary="mock", fallback=None),
    applied_by="bootstrap",
)


def _require_dict_exact_keys(
    obj: Any, expected_keys: frozenset[str], path: str
) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ConfigSchemaError(f"{path} must be a JSON object")
    keys = set(obj.keys())
    unknown = keys - expected_keys
    if unknown:
        raise ConfigSchemaError(f"{path} has unknown keys: {sorted(unknown)}")
    missing = expected_keys - keys
    if missing:
        raise ConfigSchemaError(f"{path} is missing keys: {sorted(missing)}")
    return obj


def _require_bool(val: Any, path: str) -> bool:
    if not isinstance(val, bool):
        raise ConfigSchemaError(f"{path} must be a boolean")
    return val


def _require_int(val: Any, min_val: int, max_val: int, path: str) -> int:
    # bool is a subclass of int in Python; explicitly reject booleans.
    if isinstance(val, bool) or not isinstance(val, int):
        raise ConfigSchemaError(f"{path} must be an integer")
    if val < min_val or val > max_val:
        raise ConfigSchemaError(f"{path} must be in [{min_val}, {max_val}]")
    return val


def _require_enum(val: Any, allowed: frozenset[str], path: str) -> str:
    if not isinstance(val, str) or val not in allowed:
        raise ConfigSchemaError(f"{path} must be one of {sorted(allowed)}")
    return val


def validate_config_payload(payload: Any) -> RuntimeConfig:
    """Strictly validate a v1 active-config JSON object without type coercion."""
    data = _require_dict_exact_keys(payload, _TOP_LEVEL_KEYS, "config")

    version = _require_int(data["version"], 1, MAX_INT64, "config.version")
    raw_parent = data["parent_version"]
    if raw_parent is None:
        parent_version = None
    else:
        parent_version = _require_int(
            raw_parent, 1, MAX_INT64, "config.parent_version"
        )

    cache_raw = _require_dict_exact_keys(data["cache"], _CACHE_KEYS, "config.cache")
    cache = CacheConfig(
        enabled=_require_bool(cache_raw["enabled"], "config.cache.enabled"),
        mode=_require_enum(cache_raw["mode"], VALID_CACHE_MODES, "config.cache.mode"),
        ttl_s=_require_int(cache_raw["ttl_s"], 1, 86400, "config.cache.ttl_s"),
    )

    agent_raw = _require_dict_exact_keys(data["agent"], _AGENT_KEYS, "config.agent")
    agent = AgentConfig(
        max_iterations=_require_int(
            agent_raw["max_iterations"], 1, 10, "config.agent.max_iterations"
        ),
        token_budget=_require_int(
            agent_raw["token_budget"], 1, 32768, "config.agent.token_budget"
        ),
    )

    retry_raw = _require_dict_exact_keys(data["retry"], _RETRY_KEYS, "config.retry")
    retry = RetryConfig(
        max_attempts=_require_int(
            retry_raw["max_attempts"], 1, 3, "config.retry.max_attempts"
        ),
        backoff_ms=_require_int(
            retry_raw["backoff_ms"], 0, 5000, "config.retry.backoff_ms"
        ),
    )

    provider_raw = _require_dict_exact_keys(
        data["provider"], _PROVIDER_KEYS, "config.provider"
    )
    primary = _require_enum(
        provider_raw["primary"], VALID_PROVIDERS, "config.provider.primary"
    )
    raw_fallback = provider_raw["fallback"]
    if raw_fallback is None:
        fallback = None
    else:
        fallback = _require_enum(
            raw_fallback, VALID_PROVIDERS, "config.provider.fallback"
        )
        if fallback == primary:
            raise ConfigSchemaError(
                "config.provider.fallback must differ from config.provider.primary"
            )

    applied_by = _require_enum(
        data["applied_by"], VALID_APPLIED_BY, "config.applied_by"
    )

    return RuntimeConfig(
        version=version,
        parent_version=parent_version,
        cache=cache,
        agent=agent,
        retry=retry,
        provider=ProviderConfig(primary=primary, fallback=fallback),
        applied_by=applied_by,
    )
