"""Tests for bench/capture_evidence.py including planted-secret redaction and manifest checks."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from bench.capture_evidence import (
    build_recovery_time_rows,
    capture_evidence_bundle,
    render_recovery_times_markdown,
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_capture_evidence_redacts_planted_secrets_and_builds_valid_manifest(
    tmp_path: Path,
) -> None:
    admin_secret = "adm_super_secret_token_9911"
    app_secret = "app_super_secret_token_8822"
    planted_sk = "sk-plantedSecretKey1234567890"
    planted_gsk = "gsk_plantedGroqKey1234567890"
    planted_email = "ops-secret@example.com"

    log_file = tmp_path / "service.log"
    log_file.write_text(
        "\n".join(
            [
                f"INFO Authorization: Bearer {app_secret}",
                f"WARN SENTINEL_ADMIN_TOKEN={admin_secret} email={planted_email}",
                f"DEBUG provider_key={planted_sk} groq={planted_gsk}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    out_root = tmp_path / "bench_out"
    out_root.mkdir()
    # Seed a case record with adoption_delay_seconds
    (out_root / "latency_cache_20261219.json").write_text(
        json.dumps(
            {
                "case": "latency_cache",
                "data_source": "mock",
                "adoption_delay_seconds": 0.2554,
                "poll_interval_seconds": 0.5,
                "end_time": "2026-12-19T10:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    def fake_http(method: str, url: str, headers: dict[str, str], body: str | None, timeout: float):
        if url.endswith("/api/v1/health"):
            return 200, json.dumps({"status": "ok"})
        if url.endswith("/api/v1/ready"):
            return 200, json.dumps({"status": "ready"})
        if url.endswith("/api/v1/admin/self"):
            return 200, json.dumps(
                {
                    "detector_loop_last_run": "2026-12-19T10:05:00Z",
                    "investigation_failures": 0,
                    "llm_budget_exhausted_count": 0,
                    "stage_timings_ms": {"detect": 12.5, "replay": 45.0},
                    "debug_leak": f"Bearer {admin_secret}",
                }
            )
        if url.endswith("/api/v1/admin/usage"):
            return 200, json.dumps(
                {
                    "by_data_source": [
                        {
                            "data_source": "mock",
                            "llm_calls": 6,
                            "tokens_in": 1200,
                            "tokens_out": 400,
                            "estimated_cost": None,
                        }
                    ]
                }
            )
        if url.endswith("/config"):
            return 200, json.dumps({"version": 2, "parent_version": 1, "applied_by": "remediation"})
        if url.endswith("/config/history"):
            return 200, json.dumps(
                [
                    {"version": 1, "parent_version": None, "applied_by": "bootstrap"},
                    {"version": 2, "parent_version": 1, "applied_by": "remediation"},
                ]
            )
        if "/incidents?" in url:
            return 200, json.dumps(
                {
                    "incidents": [
                        {
                            "incident_id": "inc-1",
                            "category": "latency",
                            "state": "RESOLVED",
                            "fault_started_at": "2026-12-19T10:00:00Z",
                            "detected_at": "2026-12-19T10:00:10Z",
                            "prompt": "RAW USER PROMPT SHOULD BE STRIPPED",
                            "answer": "RAW ANSWER SHOULD BE STRIPPED",
                        }
                    ]
                }
            )
        if "/timeline?" in url:
            return 200, json.dumps(
                {
                    "timeline": [
                        {"to_state": "DETECTED", "timestamp": "2026-12-19T10:00:10Z"},
                        {"to_state": "PROPOSED", "timestamp": "2026-12-19T10:00:25Z"},
                        {"to_state": "APPLIED", "timestamp": "2026-12-19T10:00:40Z"},
                        {"to_state": "RESOLVED", "timestamp": "2026-12-19T10:01:40Z"},
                    ]
                }
            )
        return 404, json.dumps({"detail": "not_found"})

    def fake_cmd(cmd: list[str], timeout: float):
        if cmd[:2] == ["docker", "ps"]:
            return 0, "abc123456789\tagentops-sentinel\tagentops-sentinel:local\tUp 12 minutes\n", ""
        if cmd[:2] == ["docker", "exec"]:
            return 0, "uid=10001(sentinel) gid=10001(sentinel)\n", ""
        if cmd[:2] == ["docker", "logs"]:
            return 0, f"INFO started token={app_secret}\n", ""
        return 1, "", "unsupported"

    bundle_dir = capture_evidence_bundle(
        sentinel_url="http://127.0.0.1:8000",
        app_id="11111111-1111-4111-8111-111111111111",
        app_token=app_secret,
        admin_token=admin_secret,
        out_root=out_root,
        log_files=[log_file],
        include_docker=True,
        http_fn=fake_http,
        cmd_runner=fake_cmd,
    )

    assert bundle_dir.exists()
    manifest = json.loads((bundle_dir / "MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["file_count"] >= 9

    # Verify every file's SHA-256 matches the manifest
    for entry in manifest["files"]:
        file_path = bundle_dir / entry["file"]
        assert file_path.exists()
        assert _sha256(file_path) == entry["sha256"]

    # Planted-secret & raw-content grep across ALL files in the bundle
    forbidden = (
        admin_secret,
        app_secret,
        planted_sk,
        planted_gsk,
        planted_email,
        "RAW USER PROMPT SHOULD BE STRIPPED",
        "RAW ANSWER SHOULD BE STRIPPED",
    )
    for artifact in bundle_dir.iterdir():
        text = artifact.read_text(encoding="utf-8")
        for secret in forbidden:
            assert secret not in text, f"Secret leaked in {artifact.name}: {secret}"

    # Verify unknown cost stays null (never 0)
    usage = json.loads((bundle_dir / "usage.json").read_text(encoding="utf-8"))
    assert usage["data"]["by_data_source"][0]["estimated_cost"] is None

    # Verify container non-root check
    container_info = json.loads((bundle_dir / "container_info.json").read_text(encoding="utf-8"))
    assert container_info["containers"][0]["non_root"] is True

    # Verify adoption delay was picked up
    adoption = json.loads((bundle_dir / "adoption_delays.json").read_text(encoding="utf-8"))
    assert adoption["available"] is True
    assert adoption["measurements"][0]["adoption_delay_seconds"] == 0.2554

    # Verify non-overwrite: second run creates a distinct directory
    bundle_dir_2 = capture_evidence_bundle(
        sentinel_url="http://127.0.0.1:8000",
        app_id="11111111-1111-4111-8111-111111111111",
        app_token=app_secret,
        admin_token=admin_secret,
        out_root=out_root,
        include_docker=False,
        http_fn=fake_http,
    )
    assert bundle_dir_2 != bundle_dir
    assert bundle_dir.exists() and bundle_dir_2.exists()


def test_recovery_time_rows_compute_exact_and_unknown_intervals() -> None:
    rows = build_recovery_time_rows(
        [
            {
                "incident": {
                    "incident_id": "inc-complete",
                    "category": "latency",
                    "state": "RESOLVED",
                    "fault_started_at": "2026-12-19T10:00:00Z",
                    "detected_at": "2026-12-19T10:00:10Z",
                },
                "timeline": [
                    {"to_state": "PROPOSED", "timestamp": "2026-12-19T10:00:25Z"},
                    {"to_state": "APPLIED", "timestamp": "2026-12-19T10:00:40Z"},
                    {"to_state": "RESOLVED", "timestamp": "2026-12-19T10:01:40Z"},
                ],
            },
            {
                "incident": {
                    "incident_id": "inc-partial",
                    "category": "runaway",
                    "state": "DETECTED",
                    "detected_at": "2026-12-19T11:00:00Z",
                },
                "timeline": [],
            },
        ]
    )
    complete = rows[0]["intervals_seconds"]
    assert complete["fault_to_detection"] == 10.0
    assert complete["detection_to_proposal"] == 15.0
    assert complete["proposal_to_approval"] == 15.0
    assert complete["approval_to_terminal"] == 60.0
    assert complete["detection_to_terminal"] == 90.0

    partial = rows[1]["intervals_seconds"]
    assert partial["fault_to_detection"] == "unknown"
    assert partial["detection_to_proposal"] == "unknown"
    assert partial["approval_to_terminal"] == "unknown"

    md = render_recovery_times_markdown(rows, "2026-12-19T12:00:00Z")
    assert "inc-complete" in md
    assert "unknown" in md
