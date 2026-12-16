import asyncio

import pytest
from pydantic import ValidationError

from sentinel.models import Cache, DemoInput, Settings
from sentinel.replay.arithmetic import ArithmeticAdapter
from sentinel.replay.models import Policy, Result


def test_arithmetic_adapter_context_isolation():
    adapter = ArithmeticAdapter()
    config = Settings(cache=Cache(enabled=True))
    case = DemoInput(task="add", left=2, right=3)
    first, second = adapter.new_context(), adapter.new_context()
    a = asyncio.run(adapter.execute(case, config, {}, first))
    b = asyncio.run(adapter.execute(case, config, {}, first))
    c = asyncio.run(adapter.execute(case, config, {}, second))
    assert (a.output, b.output, c.output) == (5, 5, 5)
    assert (a.cache_hit, b.cache_hit, c.cache_hit) == (False, True, False)
    assert a.estimated_cost is None and adapter.mode == "mock"


def test_replay_models_are_strict():
    assert Policy().min_samples == 50
    with pytest.raises(ValidationError):
        DemoInput(task="add", left=1, right=2, prompt="private")
    with pytest.raises(ValidationError):
        Result(output=3, task_completed=True, latency_ms=-1, tokens_in=1, tokens_out=1,
               iterations=1, cache_hit=False, provider="mock", model="mock-v1",
               status="ok", error_category=None, estimated_cost=None)
