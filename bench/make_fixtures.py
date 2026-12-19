"""Deterministic generator for dev and HELD_OUT replay & benchmark fixtures.

Runs the real offline SyntheticCorpus tools (search_docs) and MockProvider
with VirtualClock to record authentic tool outputs and baseline outcomes.
Never hand-edit generated files under bench/fixtures/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from target_app.corpus import SyntheticCorpus
from target_app.defaults import BASELINE_TARGET_CONFIG, CORPUS_VERSION, DEFAULT_TOP_K
from target_app.replay_adapter import hash_answer

_FIXTURE_NAMESPACE = uuid.UUID("a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d")

DEV_COUNT = 60
HELD_OUT_COUNT = 20

# 3 base questions across 60 dev samples -> 3 cold misses (5%) and 57 hits (95%),
# so nearest-rank p95 (rank 57/60) genuinely reflects cache-hit latency.
DEV_REPEATED_POOL: tuple[str, ...] = (
    "What is the exact-match caching policy in the corpus?",
    "How do runaway agent loop guardrails bound max_iterations?",
    "How does provider rate-limit retry and fallback work in the policy?",
)

# Disjoint pool for HELD_OUT repeated questions (zero text overlap with dev).
HELD_OUT_REPEATED_POOL: tuple[str, ...] = (
    "How does telemetry privacy and redaction handle prompt hashes?",
    "What does the replay verification sandbox check before approval?",
    "Which TTL range applies to exact-match caching in the policy?",
    "Why does rollback create a strictly higher version number?",
)

_TOPICS: tuple[str, ...] = (
    "exact-match caching policy",
    "runaway agent loop guardrails",
    "provider rate-limit retry and fallback",
    "replay verification sandbox",
    "monotonic configuration rollback",
    "telemetry privacy and redaction",
)

SEEDS: dict[str, dict[str, int]] = {
    "dev": {
        "repeated_questions": 1001,
        "unique_questions": 1002,
        "loop_cases": 1003,
        "ratelimit_cases": 1004,
    },
    "held_out": {
        "repeated_questions": 9001,
        "unique_questions": 9002,
        "loop_cases": 9003,
        "ratelimit_cases": 9004,
    },
}


def _deterministic_case_id(split: str, kind: str, seed: int, idx: int) -> str:
    return str(uuid.uuid5(_FIXTURE_NAMESPACE, f"{split}:{kind}:{seed}:{idx}"))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_questions(split: str, kind: str, count: int, seed: int) -> list[str]:
    rng = random.Random(seed)
    if kind == "repeated_questions":
        pool = DEV_REPEATED_POOL if split == "dev" else HELD_OUT_REPEATED_POOL
        return [rng.choice(pool) for _ in range(count)]

    prefix = "dev" if split == "dev" else "heldout"
    questions: list[str] = []
    for idx in range(count):
        topic = rng.choice(_TOPICS)
        tag = f"{prefix}-{kind}-{seed}-{idx:04d}-{rng.randint(1000, 9999)}"
        if kind == "unique_questions":
            questions.append(f"Explain the {topic} for synthetic corpus case {tag}.")
        elif kind == "loop_cases":
            questions.append(
                f"Investigate the {topic} runbook policy step by step for {tag}."
            )
        elif kind == "ratelimit_cases":
            questions.append(
                f"Summarize the {topic} document guidance for burst case {tag}."
            )
        else:
            raise ValueError(f"Unknown fixture kind: {kind}")
    return questions


def _build_cases(
    corpus: SyntheticCorpus,
    *,
    split: str,
    kind: str,
    count: int,
    seed: int,
) -> list[dict[str, Any]]:
    questions = _build_questions(split, kind, count, seed)
    cases: list[dict[str, Any]] = []
    for idx, question in enumerate(questions):
        # Run the REAL offline SyntheticCorpus tool (never hand-typed).
        hits = corpus.search_docs(question, top_k=DEFAULT_TOP_K)
        tool_output = (
            " | ".join(f"[{h.doc_id}] {h.snippet}" for h in hits)
            if hits
            else "No matching documents found."
        )
        expected_doc = hits[0].doc_id if hits else None
        expected_answer = f"Answer based on retrieved evidence: {tool_output}"

        cases.append(
            {
                "case_id": _deterministic_case_id(split, kind, seed, idx),
                "split": split,
                "kind": kind,
                "sanitized_input": {
                    "question": question,
                    "corpus_version": corpus.version,
                },
                "recorded_tool_outputs": [
                    {
                        "tool": "search_docs",
                        "arguments": {"query": question[:120]},
                        "output": tool_output,
                    }
                ],
                "original_config_version": BASELINE_TARGET_CONFIG.version,
                "original_outcome": {
                    "status": "ok",
                    "expected_doc_id": expected_doc,
                    "expected_answer_hash": hash_answer(expected_answer),
                },
            }
        )
    return cases


def generate_all_fixtures(
    out_dir: str | Path = "bench/fixtures",
    *,
    dev_count: int = DEV_COUNT,
    held_out_count: int = HELD_OUT_COUNT,
    generated_date: str | None = None,
) -> dict[str, Any]:
    """Generate all dev and HELD_OUT JSON fixtures plus MANIFEST.json."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    corpus = SyntheticCorpus()
    date_str = generated_date or datetime.now(UTC).strftime("%Y-%m-%d")

    manifest_files: dict[str, dict[str, Any]] = {}

    for split, count in (("dev", dev_count), ("held_out", held_out_count)):
        suffix = "" if split == "dev" else "_HELD_OUT"
        for kind, seed in SEEDS[split].items():
            filename = f"{kind}{suffix}.json"
            cases = _build_cases(
                corpus, split=split, kind=kind, count=count, seed=seed
            )
            payload = {
                "data_source": "mock",
                "split": split,
                "kind": kind,
                "seed": seed,
                "corpus_version": corpus.version,
                "count": len(cases),
                "cases": cases,
            }
            raw_bytes = (
                json.dumps(payload, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")
            (target_dir / filename).write_bytes(raw_bytes)
            manifest_files[filename] = {
                "split": split,
                "kind": kind,
                "seed": seed,
                "count": len(cases),
                "sha256": _sha256_bytes(raw_bytes),
            }

    manifest: dict[str, Any] = {
        "schema_version": "1",
        "data_source": "mock",
        "corpus_version": CORPUS_VERSION,
        "split_ratio": f"{dev_count}/{held_out_count}",
        "generated_date": date_str,
        "seeds": SEEDS,
        "files": manifest_files,
    }
    manifest_bytes = (
        json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    (target_dir / "MANIFEST.json").write_bytes(manifest_bytes)
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate reproducible dev and HELD_OUT replay fixtures."
    )
    parser.add_argument("--out-dir", default="bench/fixtures")
    parser.add_argument("--dev-count", type=int, default=DEV_COUNT)
    parser.add_argument("--held-out-count", type=int, default=HELD_OUT_COUNT)
    args = parser.parse_args(argv)

    manifest = generate_all_fixtures(
        out_dir=args.out_dir,
        dev_count=args.dev_count,
        held_out_count=args.held_out_count,
    )
    print(
        f"Generated {len(manifest['files'])} fixture files in {args.out_dir} "
        f"(split {manifest['split_ratio']}, date {manifest['generated_date']})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
