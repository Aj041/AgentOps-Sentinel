"""Benchmark harness skeleton for the five controlled AgentOps Sentinel cases.

Supported cases:
  - latency_cache
  - runaway_loop
  - ratelimit_retry
  - rejection_unique
  - rollback_shift

Refuses to execute live benchmarks if bench/thresholds.yaml contains TODO
markers or was modified after its recorded lock_commit. Never deletes old
records in bench/out/.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CASES: dict[str, tuple[str, ...]] = {
    "latency_cache": (
        "setup",
        "baseline_traffic",
        "fault_latency",
        "trigger_detection",
        "trigger_investigation",
        "run_replay",
        "approve_via_proxy",
        "verify_recovery",
    ),
    "runaway_loop": (
        "setup",
        "baseline_traffic",
        "fault_loop",
        "trigger_detection",
        "trigger_investigation",
        "run_replay",
        "approve_via_proxy",
        "verify_recovery",
    ),
    "ratelimit_retry": (
        "setup",
        "baseline_traffic",
        "fault_ratelimit",
        "trigger_detection",
        "trigger_investigation",
        "run_replay",
        "approve_via_proxy",
        "verify_recovery",
    ),
    "rejection_unique": (
        "setup",
        "baseline_traffic",
        "fault_latency_unique",
        "trigger_detection",
        "trigger_investigation",
        "run_replay_expect_rejected",
        "verify_config_unchanged",
    ),
    "rollback_shift": (
        "setup",
        "baseline_traffic",
        "fault_latency_repeated",
        "trigger_detection",
        "trigger_investigation",
        "run_replay_pass",
        "approve_via_proxy",
        "shift_to_unique_traffic",
        "verify_automatic_rollback",
    ),
}


class ThresholdLockError(RuntimeError):
    """Raised when thresholds.yaml contains TODOs or changed after lock_commit."""


@dataclass
class BenchmarkRecord:
    """Structured benchmark output record saved to bench/out/<case>_<ts>.json."""

    case: str
    seed: int
    data_source: str  # "mock" | "real"
    provider_label: str  # "mock" | "real"
    thresholds_file: str
    thresholds_sha256: str
    split: str  # "dev" | "held_out"
    started_at: str
    ended_at: str
    step_durations_ms: dict[str, float] = field(default_factory=dict)
    metrics_before: dict[str, Any] = field(default_factory=dict)
    metrics_after: dict[str, Any] = field(default_factory=dict)
    policy_gates: list[dict[str, Any]] = field(default_factory=list)
    final_incident_status: str = "UNKNOWN"
    config_versions: list[int] = field(default_factory=list)
    incident_ids: list[str] = field(default_factory=list)
    git_commits: dict[str, str] = field(default_factory=dict)
    failures: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_thresholds(path: str | Path) -> tuple[dict[str, Any], str, str]:
    """Load thresholds file (JSON-compatible YAML), strip comments, return (data, raw_text, sha256)."""
    file_path = Path(path)
    if not file_path.exists():
        raise ThresholdLockError(f"Thresholds file not found: {file_path}")
    raw_bytes = file_path.read_bytes()
    raw_text = raw_bytes.decode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()
    non_comment = "\n".join(
        line for line in raw_text.splitlines() if not line.lstrip().startswith("#")
    )
    data = json.loads(non_comment)
    return data, raw_text, digest


def assert_thresholds_locked(path: str | Path) -> tuple[dict[str, Any], str]:
    """Refuse execution if thresholds contain TODO or changed after lock_commit."""
    data, raw_text, digest = load_thresholds(path)
    if "TODO" in raw_text:
        raise ThresholdLockError(
            f"Refusing to run benchmark: {path} still contains TODO placeholders. "
            "Coordinate final thresholds and lock_commit with Person 1 first."
        )
    lock_commit = str(data.get("lock_commit", "")).strip()
    if lock_commit:
        diff = subprocess.run(
            ["git", "diff", "--quiet", lock_commit, "--", str(path)],
            capture_output=True,
            check=False,
        )
        if diff.returncode == 1:
            raise ThresholdLockError(
                f"Refusing to run benchmark: {path} was modified after lock_commit {lock_commit}."
            )
    return data, digest


def _git_rev(ref: str) -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "--short", ref],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout.strip() if proc.returncode == 0 else "unknown"


def build_dry_run_plan(
    case: str,
    *,
    seed: int,
    split: str,
    provider_label: str,
    thresholds_path: str | Path,
) -> dict[str, Any]:
    """Build a non-destructive execution plan without running any traffic."""
    data, raw_text, digest = load_thresholds(thresholds_path)
    has_todo = "TODO" in raw_text
    gates = data.get("proposed_gates", {}).get(case, {})
    return {
        "dry_run": True,
        "case": case,
        "seed": seed,
        "split": split,
        "provider_label": provider_label,
        "thresholds_file": str(thresholds_path),
        "thresholds_sha256": digest,
        "thresholds_locked": not has_todo,
        "proposed_gates": gates,
        "planned_steps": list(CASES[case]),
        "git_commits": {
            "frontend_infra": _git_rev("HEAD"),
            "backend": _git_rev("origin/backend"),
        },
    }


def write_record(record: BenchmarkRecord, out_dir: str | Path = "bench/out") -> Path:
    """Write a new timestamped benchmark record JSON (never deletes old records)."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_path = target_dir / f"{record.case}_{ts}.json"
    out_path.write_text(json.dumps(record.to_dict(), indent=2) + "\n", encoding="utf-8")
    return out_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark harness skeleton for AgentOps Sentinel controlled cases."
    )
    parser.add_argument("case", choices=tuple(CASES.keys()))
    parser.add_argument("--seed", type=int, default=1001)
    parser.add_argument("--split", choices=("dev", "held_out"), default="dev")
    parser.add_argument("--provider", choices=("mock", "real"), default="mock")
    parser.add_argument("--thresholds", default="bench/thresholds.yaml")
    parser.add_argument("--out-dir", default="bench/out")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if args.dry_run:
        plan = build_dry_run_plan(
            args.case,
            seed=args.seed,
            split=args.split,
            provider_label=args.provider,
            thresholds_path=args.thresholds,
        )
        print(json.dumps(plan, indent=2))
        return 0

    try:
        _data, _digest = assert_thresholds_locked(args.thresholds)
    except ThresholdLockError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    print(
        "ERROR: Benchmark execution steps for live cases are wired in Phase 5/6. "
        "Use --dry-run to inspect the skeleton plan.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
