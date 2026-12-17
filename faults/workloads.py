"""Seeded deterministic workload generators for fault and benchmark runs."""

from __future__ import annotations

import random

REPEATED_POOL: tuple[str, ...] = (
    "What is the exact-match caching policy in the corpus?",
    "How do runaway agent loop guardrails bound max_iterations?",
    "How does provider rate-limit retry and fallback work in the policy?",
    "How does monotonic configuration rollback work in Sentinel?",
    "How does telemetry privacy and redaction handle prompt hashes?",
    "What does the replay verification sandbox check before approval?",
)

_UNIQUE_TOPICS: tuple[str, ...] = (
    "exact-match caching policy",
    "runaway agent loop guardrails",
    "provider rate-limit retry policy",
    "replay verification sandbox",
    "monotonic configuration rollback",
    "telemetry privacy and redaction",
)


def generate_repeated_workload(
    count: int,
    *,
    seed: int = 42,
    unique_pool_size: int = 4,
) -> list[str]:
    """Generate `count` questions drawn deterministically from a small repeated pool."""
    if count < 0:
        raise ValueError("count must be non-negative")
    pool_size = max(1, min(int(unique_pool_size), len(REPEATED_POOL)))
    rng = random.Random(seed)
    pool = list(REPEATED_POOL[:pool_size])
    return [rng.choice(pool) for _ in range(count)]


def generate_unique_workload(count: int, *, seed: int = 42) -> list[str]:
    """Generate `count` guaranteed-unique questions (zero exact-match duplicates)."""
    if count < 0:
        raise ValueError("count must be non-negative")
    rng = random.Random(seed)
    questions: list[str] = []
    for idx in range(count):
        topic = rng.choice(_UNIQUE_TOPICS)
        case_tag = f"case-{seed}-{idx:04d}-{rng.randint(1000, 9999)}"
        questions.append(
            f"Explain the {topic} for synthetic corpus request {case_tag}."
        )
    return questions


def generate_mixed_workload(
    count: int,
    *,
    seed: int = 42,
    repeated_ratio: float = 0.5,
    unique_pool_size: int = 4,
) -> list[str]:
    """Generate a deterministic mix of repeated and unique questions."""
    if count < 0:
        raise ValueError("count must be non-negative")
    if not 0.0 <= repeated_ratio <= 1.0:
        raise ValueError("repeated_ratio must be in [0.0, 1.0]")
    n_repeated = round(count * repeated_ratio)
    n_unique = count - n_repeated
    repeated = generate_repeated_workload(
        n_repeated, seed=seed, unique_pool_size=unique_pool_size
    )
    unique = generate_unique_workload(n_unique, seed=seed + 10_000)
    combined = repeated + unique
    rng = random.Random(seed + 20_000)
    rng.shuffle(combined)
    return combined


def generate_shift_workload(
    count: int,
    *,
    seed: int = 42,
    switch_at_index: int | None = None,
    unique_pool_size: int = 4,
) -> list[str]:
    """Start with repeated questions and switch to unique questions at `switch_at_index`.

    Used to drive the automatic rollback scenario: replay passes on repeated
    traffic, then live traffic shifts to unique queries where caching cannot hit.
    """
    if count < 0:
        raise ValueError("count must be non-negative")
    split = count // 2 if switch_at_index is None else max(0, min(count, int(switch_at_index)))
    first_half = generate_repeated_workload(
        split, seed=seed, unique_pool_size=unique_pool_size
    )
    second_half = generate_unique_workload(count - split, seed=seed + 30_000)
    return first_half + second_half
