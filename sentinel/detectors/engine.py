"""Pure deterministic detection over explicitly supplied telemetry windows."""

from collections import defaultdict
from math import ceil

from pydantic import Field

from sentinel.models import Config, Event, StrictModel


class DetectorSettings(StrictModel):
    latency_min_samples: int = Field(default=20, ge=2, le=10000)
    latency_increase: float = Field(default=0.5, gt=0, le=100)
    rate_min_samples: int = Field(default=10, ge=2, le=10000)
    rate_threshold: float = Field(default=0.2, gt=0, le=1)
    baseline_seconds: int = Field(default=3600, ge=1, le=604800)
    observation_seconds: int = Field(default=300, ge=1, le=86400)
    max_events: int = Field(default=10000, ge=20, le=100000)
    sustained_samples: int = Field(default=3, ge=2, le=10000)
    sustained_token_fraction: float = Field(default=0.8, gt=0, le=1)


def percentile(values: list[float], percentile_value: float) -> float:
    return sorted(values)[ceil(percentile_value * len(values)) - 1]


def latency(baseline: list[Event], recent: list[Event], settings: DetectorSettings) -> dict:
    healthy = [e for e in baseline if e.status == "ok" and e.task_completed]
    if len(healthy) < settings.latency_min_samples or len(recent) < settings.latency_min_samples:
        return {"decision": "insufficient_data", "baseline_samples": len(healthy), "samples": len(recent)}
    base = [e.latency_ms for e in healthy]
    observed = [e.latency_ms for e in recent]
    base95 = percentile(base, .95)
    recent95 = percentile(observed, .95)
    # A single extreme request cannot explain the sustained requirement.
    elevated = sum(e.latency_ms > base95 for e in recent)
    detected = recent95 > base95 and recent95 >= base95 * (1 + settings.latency_increase) and elevated >= 2
    return {"decision": "detected" if detected else "healthy", "samples": len(recent),
            "baseline_p50_ms": percentile(base, .5), "baseline_p95_ms": base95,
            "observed_p50_ms": percentile(observed, .5), "observed_p95_ms": recent95,
            "percentage_change": (recent95 / base95 - 1) * 100 if base95 else None,
            "event_ids": [e.event_id for e in recent if e.latency_ms > base95] if detected else []}


def runaway(events: list[Event], configs: dict[int, Config],
            settings: DetectorSettings | None = None) -> list[dict]:
    settings = settings or DetectorSettings()
    groups = defaultdict(list)
    high_tokens = defaultdict(list)
    incomplete = defaultdict(list)
    for event in events:
        config = configs[event.config_version]
        total = event.tokens_in + event.tokens_out
        if event.iterations > config.agent.max_iterations or total > config.agent.token_budget:
            groups[event.config_version].append(event.event_id)
        if (total >= config.agent.token_budget * settings.sustained_token_fraction
                and (not event.task_completed or event.status == "error")):
            high_tokens[event.config_version].append(event.event_id)
        if not event.task_completed and event.iterations >= config.agent.max_iterations:
            incomplete[event.config_version].append(event.event_id)
    for candidates in (high_tokens, incomplete):
        for version, ids in candidates.items():
            if len(ids) >= settings.sustained_samples:
                groups[version].extend(ids)
    results = []
    for version, ids in sorted(groups.items()):
        evidence = set(ids)
        affected = [event for event in events if event.event_id in evidence]
        results.append({"config_version": version, "event_ids": sorted(evidence),
                        "request_ids": sorted({event.request_id for event in affected}),
                        "max_iterations": max(event.iterations for event in affected),
                        "max_tokens": max(event.tokens_in + event.tokens_out for event in affected),
                        "iteration_limit": configs[version].agent.max_iterations,
                        "token_budget": configs[version].agent.token_budget})
    return results


def rate_limits(events: list[Event], settings: DetectorSettings) -> list[dict]:
    groups = defaultdict(list)
    for event in events:
        groups[event.provider].append(event)
    results = []
    for provider, items in sorted(groups.items()):
        failures = [e for e in items if e.error_category == "rate_limit"]
        frequency = len(failures) / len(items)
        decision = ("insufficient_data" if len(items) < settings.rate_min_samples else
                    "detected" if frequency >= settings.rate_threshold else "healthy")
        results.append({"provider": provider, "samples": len(items), "decision": decision,
                        "rate_limit_frequency": frequency,
                        "success_rate": sum(e.status == "ok" for e in items) / len(items),
                        "event_ids": [e.event_id for e in failures] if decision == "detected" else []})
    return results
