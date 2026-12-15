"""Cost aggregation does not turn missing data into a free request."""

from sentinel.detectors.metrics import aggregate
from sentinel.detectors.engine import DetectorSettings, latency, rate_limits, runaway
from sentinel.models import Config, Event


def test_unknown_and_known_costs(examples):
    raw = examples["event"]
    unknown = Event.model_validate(raw)
    known = Event.model_validate({**raw, "estimated_cost": 0.25,
                                  "pricing_assumptions": {"input_usd_per_million": 1,
                                                          "output_usd_per_million": 2}})
    mixed = aggregate([unknown, known])
    assert mixed["known_cost_percentage"] == 50
    assert mixed["estimated_aggregate_cost"] is None
    assert mixed["cost_per_completed_task"] is None
    assert mixed["tokens_per_completed_task"] == 120
    assert aggregate([known])["estimated_aggregate_cost"] == 0.25
    assert aggregate([])["known_cost_percentage"] is None


def test_latency_and_historical_configuration(examples):
    event = Event.model_validate(examples["event"])
    baseline = [event.model_copy(update={"latency_ms": 100}) for _ in range(20)]
    elevated = [event.model_copy(update={"latency_ms": 150}) for _ in range(20)]
    settings = DetectorSettings()
    assert latency(baseline, elevated, settings)["decision"] == "detected"
    assert latency(baseline[:1], elevated, settings)["decision"] == "insufficient_data"
    spike = baseline[:-1] + [event.model_copy(update={"latency_ms": 500})]
    assert latency(baseline, spike, settings)["decision"] == "healthy"
    config = Config(version=1, parent_version=None, applied_by="bootstrap")
    assert runaway([event.model_copy(update={"iterations": 3})], {1: config}) == []
    assert runaway([event.model_copy(update={"iterations": 4})], {1: config})[0]["config_version"] == 1


def test_rate_limit_boundary(examples):
    event = Event.model_validate(examples["event"])
    failed = event.model_copy(update={"status": "error", "error_category": "rate_limit", "task_completed": False})
    result = rate_limits([event] * 8 + [failed] * 2, DetectorSettings())[0]
    assert result["decision"] == "detected"
    assert result["rate_limit_frequency"] == .2
