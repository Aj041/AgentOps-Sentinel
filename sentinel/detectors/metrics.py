"""Cost and token aggregation for a bounded collection of telemetry events."""

from collections.abc import Sequence
from decimal import Decimal

from sentinel.models import Event


def aggregate(events: Sequence[Event]) -> dict[str, int | float | None]:
    """Keep totals unknown whenever any contributing request has unknown cost."""
    count = len(events)
    completed = sum(event.task_completed for event in events)
    tokens_in = sum(event.tokens_in for event in events)
    tokens_out = sum(event.tokens_out for event in events)
    known = [event for event in events if event.estimated_cost is not None]
    total_cost = (
        sum((Decimal(str(event.estimated_cost)) for event in known), Decimal(0))
        if count and len(known) == count else None
    )
    return {
        "request_count": count,
        "completed_tasks": completed,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "total_tokens": tokens_in + tokens_out,
        "tokens_per_completed_task": (tokens_in + tokens_out) / completed if completed else None,
        "estimated_aggregate_cost": float(total_cost) if total_cost is not None else None,
        "cost_per_completed_task": float(total_cost / completed) if total_cost is not None and completed else None,
        "known_cost_percentage": len(known) * 100 / count if count else None,
    }
