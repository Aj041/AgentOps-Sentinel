"""Baseline default configuration and constants for target_app.

Baseline deliberately keeps exact-match caching off, iteration cap high (8),
and retries off (1 attempt, no fallback) so controlled fault scenarios have
measurable failure modes that Sentinel interventions can remediate.
"""

from __future__ import annotations

from client.config_schema import (
    AgentConfig,
    CacheConfig,
    ProviderConfig,
    RetryConfig,
    RuntimeConfig,
)

DEFAULT_TOP_K = 2
DEFAULT_CACHE_MAX_ENTRIES = 256
CORPUS_VERSION = "sentinel-synthetic-v1"

BASELINE_TARGET_CONFIG = RuntimeConfig(
    version=1,
    parent_version=None,
    cache=CacheConfig(enabled=False, mode="exact", ttl_s=60),
    agent=AgentConfig(max_iterations=8, token_budget=2048),
    retry=RetryConfig(max_attempts=1, backoff_ms=250),
    provider=ProviderConfig(primary="mock", fallback=None),
    applied_by="bootstrap",
)
