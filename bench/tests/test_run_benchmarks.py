"""Unit tests for bench/run_benchmarks.py statistical helpers and report rendering."""

from __future__ import annotations

import math

from bench.run_benchmarks import (
    compute_spread,
    nearest_rank_percentile,
    render_benchmark_markdown,
)


def test_nearest_rank_percentile_matches_backend_formula() -> None:
    values = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]
    expected_p95 = sorted(values)[math.ceil(0.95 * len(values)) - 1]
    expected_p50 = sorted(values)[math.ceil(0.50 * len(values)) - 1]
    assert nearest_rank_percentile(values, 0.95) == expected_p95 == 100.0
    assert nearest_rank_percentile(values, 0.50) == expected_p50 == 50.0
    assert nearest_rank_percentile([], 0.95) is None


def test_compute_spread_reports_min_median_max_and_unknown() -> None:
    assert compute_spread([0.8, 0.9, 0.85]) == {
        "min": 0.8,
        "median": 0.85,
        "max": 0.9,
    }
    assert compute_spread([None, None]) == {
        "min": "unknown",
        "median": "unknown",
        "max": "unknown",
    }


def test_render_benchmark_markdown_preserves_fail_and_unknown_and_separates_splits() -> None:
    report = {
        "generated_at": "2026-12-19T15:02:41Z",
        "data_source": "mock",
        "thresholds_sha256": "abc123",
        "thresholds_lock_commit": "origin/backend@31e1902",
        "fixtures_manifest_sha256": "def456",
        "p95_method": "nearest_rank",
        "repeats": 3,
        "git_commits": {"frontend": "d40646f", "backend": "31e1902"},
        "rows": [
            {
                "case": "latency_cache",
                "split": "dev",
                "data_source": "mock",
                "replay_baseline_summary": "p95=181.7ms, cache=0.0%",
                "replay_after_summary": "p95=0.01ms, cache=95.0%",
                "live_baseline_summary": "p95=189.4ms, cache=0.0%",
                "live_after_summary": "p95=0.01ms, cache=95.0%",
                "target": "p95 >= 30% drop",
                "observed_vs_target": "PASS",
                "final_status": "RESOLVED",
                "repeats_agree": True,
                "repeat_spread": {"min": 0.9999, "median": 0.9999, "max": 0.9999},
            },
            {
                "case": "latency_cache",
                "split": "held_out",
                "data_source": "mock",
                "replay_baseline_summary": "p95=189.0ms, cache=0.0%",
                "replay_after_summary": "p95=183.9ms, cache=80.0%",
                "live_baseline_summary": "p95=182.8ms, cache=0.0%",
                "live_after_summary": "p95=181.7ms, cache=80.0%",
                "target": "p95 >= 30% drop",
                "observed_vs_target": "FAIL",
                "final_status": "FAILED_GATE",
                "repeats_agree": True,
                "repeat_spread": {"min": 0.027, "median": 0.027, "max": 0.027},
            },
        ],
        "person1_crosscheck": [],
    }
    md = render_benchmark_markdown(report)
    assert "| `latency_cache` | `dev` | `MOCK` |" in md
    assert "| `latency_cache` | `held_out` | `MOCK` |" in md
    assert "**PASS**" in md
    assert "**FAIL**" in md
    assert "Replay Baseline" in md and "Live Baseline" in md
    assert "achieved" not in md.lower()
