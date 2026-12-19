"""Offline arithmetic adapter. Timings are measured locally and not production benchmarks."""
from time import perf_counter

from sentinel.models import DemoInput, Settings
from .models import Result


class ArithmeticAdapter:
    mode = "mock"
    name = "arithmetic"
    version = "1"

    def new_context(self) -> dict:
        return {}

    async def execute(self, case: DemoInput, config: Settings, fixtures: dict, context: dict) -> Result:
        start = perf_counter()
        key = (case.task, case.left, case.right)
        hit = config.cache.enabled and key in context
        if hit:
            output = context[key]
        else:
            output = case.left + case.right if case.task == "add" else case.left - case.right
            if config.cache.enabled:
                context[key] = output
        return Result(output=output, task_completed=True,
                      latency_ms=(perf_counter() - start) * 1000,
                      tokens_in=0, tokens_out=0, iterations=0, cache_hit=hit,
                      provider="mock", model="arithmetic-v1", status="ok",
                      error_category=None, estimated_cost=None)
