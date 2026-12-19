"""Deterministic metrics and fail-closed scenario policies."""
from math import ceil

from sentinel.models import ReplayInput, RagInput, Settings
from .models import Policy, Result, TargetResult


def metrics(results: list[Result]) -> dict:
    n = len(results)
    if not n:
        return {"samples": 0}
    completed = sum(r.task_completed for r in results)
    latencies = sorted(r.latency_ms for r in results)
    total_tokens = sum(r.tokens_in + r.tokens_out for r in results)
    costs = [r.estimated_cost for r in results]
    total_cost = sum(costs) if all(c is not None for c in costs) else None
    return {"samples": n, "p50_ms": latencies[ceil(.5*n)-1], "p95_ms": latencies[ceil(.95*n)-1],
            "tokens_in": sum(r.tokens_in for r in results), "tokens_out": sum(r.tokens_out for r in results),
            "total_tokens": total_tokens, "tokens_per_completed_task": total_tokens / completed if completed else None,
            "success_rate": sum(r.status == "ok" for r in results) / n,
            "completion_rate": completed / n, "cache_hit_rate": sum(r.cache_hit for r in results) / n,
            "rate_limit_frequency": sum(r.error_category == "rate_limit" for r in results) / n,
            "known_cost_percentage": sum(c is not None for c in costs) / n * 100,
            "estimated_request_cost": total_cost / n if total_cost is not None else None,
            "estimated_aggregate_cost": total_cost,
            "cost_per_completed_task": total_cost / completed if total_cost is not None and completed else None}


def quality(cases: list[ReplayInput], results: list[Result]) -> dict:
    passed = 0
    for case, result in zip(cases, results):
        if isinstance(case, RagInput):
            passed += isinstance(result, TargetResult) and result.status == "ok" and result.task_completed and result.quality_passed
        else:
            expected = case.left + case.right if case.task == "add" else case.left - case.right
            passed += result.status == "ok" and result.task_completed and result.output == expected
    return {"correct": passed, "total": len(cases), "rate": passed / len(cases) if cases else None}


def verify(category: str, baseline: list[Result], candidate: list[Result],
           cases: list[ReplayInput], base_config: Settings, config: Settings, policy: Policy) -> dict:
    base, cand = metrics(baseline), metrics(candidate)
    base_quality, cand_quality = quality(cases, baseline), quality(cases, candidate)
    gates = []
    def gate(name, passed, explanation):
        gates.append({"name": name, "passed": bool(passed), "explanation": explanation})
    enough = len(cases) >= policy.min_samples and len(baseline) == len(candidate) == len(cases)
    gate("sample_count", enough, "Both runs must complete the required workload.")
    quality_ok = enough and cand_quality["rate"] == 1.0 and cand_quality["rate"] >= base_quality["rate"]
    gate("quality", quality_ok, "Every candidate output must match the expected arithmetic or pinned fixture result.")
    completion = enough and cand["completion_rate"] >= base["completion_rate"] - policy.completion_drop
    gate("completion", completion, "Candidate completion must remain within the permitted drop.")
    within_limits = all(r.iterations <= config.agent.max_iterations and
                        r.tokens_in + r.tokens_out <= config.agent.token_budget and
                        r.attempts <= config.retry.max_attempts and
                        ((r.fallback_used and config.provider.fallback is not None and
                          r.provider == config.provider.fallback) or
                         (not r.fallback_used and r.provider == config.provider.primary))
                        for r in candidate)
    gate("runtime_limits", enough and within_limits,
         "Candidate iterations, tokens, retries and fallback must respect its configuration.")
    if enough and category == "latency":
        improvement = ((base["p95_ms"] - cand["p95_ms"]) / base["p95_ms"]
                       if base["p95_ms"] > 0 else None)
        gate("latency", improvement is not None and improvement >= policy.latency_improvement,
             "Candidate p95 must improve by the configured fraction from a nonzero baseline.")
        if config.cache.enabled and config.cache != base_config.cache:
            gate("cache_hit_rate", cand["cache_hit_rate"] >= policy.cache_hit_rate,
                 "Caching interventions require the configured cache hit rate.")
    elif enough and category == "runaway":
        before, after = base["tokens_per_completed_task"], cand["tokens_per_completed_task"]
        improvement = (before - after) / before if before is not None and before > 0 and after is not None else None
        gate("token_reduction", improvement is not None and improvement >= policy.token_reduction,
             "Tokens per completed task must improve by the configured fraction from a nonzero baseline.")
    elif enough and category == "rate_limit":
        gate("provider_success", cand["success_rate"] >= policy.success_rate and
             cand["success_rate"] > base["success_rate"],
             "Candidate success rate must meet the target and exceed the baseline.")
    else:
        gate("scenario", False, "Scenario evidence is insufficient or the category is unsupported.")
    return {"baseline_metrics": base, "candidate_metrics": cand,
            "quality": {"baseline": base_quality, "candidate": cand_quality},
            "gates": gates, "passed": all(g["passed"] for g in gates)}
