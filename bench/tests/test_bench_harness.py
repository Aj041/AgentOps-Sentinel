"""Unit tests for bench/run_case.py and bench/summarize.py."""

from __future__ import annotations

import json
from pathlib import Path

from bench.run_case import main as run_case_main
from bench.summarize import render_markdown, summarize_records


def test_dry_run_prints_plan_and_exits_zero(capsys: object) -> None:
    code = run_case_main(["latency_cache", "--dry-run"])
    assert code == 0
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    plan = json.loads(captured.out)
    assert plan["dry_run"] is True
    assert plan["case"] == "latency_cache"
    assert plan["thresholds_locked"] is True
    assert "baseline_traffic" in plan["planned_steps"]


def test_harness_refuses_to_run_with_todo_thresholds(
    tmp_path: Path, capsys: object
) -> None:
    todo_file = tmp_path / "todo_thresholds.yaml"
    todo_file.write_text(
        '{"schema_version": "1", "lock_commit": "TODO", "sample_counts": {"dev": "TODO"}}\n',
        encoding="utf-8",
    )
    code = run_case_main(["latency_cache", "--thresholds", str(todo_file)])
    assert code == 2
    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert "TODO" in captured.err


def test_summarize_splits_mock_and_real_and_flags_missed_gate(tmp_path: Path) -> None:
    rec_pass = {
        "case": "latency_cache",
        "seed": 1001,
        "data_source": "mock",
        "provider_label": "mock",
        "split": "dev",
        "thresholds_sha256": "abc123",
        "final_incident_status": "RESOLVED",
        "policy_gates": [
            {
                "name": "p95_improvement",
                "target": ">= 30%",
                "observed": "85%",
                "passed": True,
            }
        ],
    }
    rec_miss = {
        "case": "ratelimit_retry",
        "seed": 9004,
        "data_source": "real",
        "provider_label": "real",
        "split": "held_out",
        "thresholds_sha256": "abc123",
        "final_incident_status": "ROLLED_BACK",
        "policy_gates": [
            {
                "name": "success_rate",
                "target": ">= 98%",
                "observed": "91%",
                "passed": False,
            }
        ],
    }

    summary = summarize_records([rec_pass, rec_miss])
    assert set(summary["groups"].keys()) == {"mock:dev", "real:held_out"}
    assert summary["groups"]["mock:dev"][0]["gate_status"] == "MEETS_GATE"
    assert summary["groups"]["real:held_out"][0]["gate_status"] == "MISSED_GATE"

    md = render_markdown(summary)
    assert "## Provider: `MOCK` | Split: `DEV`" in md
    assert "## Provider: `REAL` | Split: `HELD_OUT`" in md
    assert "MISSED_GATE" in md
    assert "target=>= 98%, observed=91%" in md
    assert "achieved" not in md.lower()
