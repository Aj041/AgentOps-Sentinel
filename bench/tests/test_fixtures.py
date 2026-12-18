"""Integrity, determinism, leakage, and sanitizer tests for bench/fixtures/."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from bench.make_fixtures import generate_all_fixtures

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"

# Sanitizer patterns matching client/telemetry.py and docs/API_CONTRACTS.md rules.
_FORBIDDEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("bearer_token", re.compile(r"Bearer\s+[^\s\"',;]+", re.IGNORECASE)),
    ("key_prefix", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,})\b")),
    (
        "kv_secret",
        re.compile(
            r"(?:api[_-]?key|secret|password|authorization)\s*[:=]\s*[^\s\"',;}]+",
            re.IGNORECASE,
        ),
    ),
    ("raw_url", re.compile(r"https?://", re.IGNORECASE)),
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_make_fixtures_is_byte_identical_across_runs(tmp_path: Path) -> None:
    dir_a = tmp_path / "run_a"
    dir_b = tmp_path / "run_b"

    generate_all_fixtures(dir_a, generated_date="2026-12-18")
    generate_all_fixtures(dir_b, generated_date="2026-12-18")

    files_a = sorted(p.name for p in dir_a.glob("*.json"))
    files_b = sorted(p.name for p in dir_b.glob("*.json"))
    assert files_a == files_b
    assert "MANIFEST.json" in files_a

    for name in files_a:
        assert _sha256(dir_a / name) == _sha256(dir_b / name), f"Non-deterministic file: {name}"


def test_manifest_counts_and_hashes_match_disk() -> None:
    manifest_path = FIXTURES_DIR / "MANIFEST.json"
    assert manifest_path.exists()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(manifest["files"]) == 8

    for filename, meta in manifest["files"].items():
        file_path = FIXTURES_DIR / filename
        assert file_path.exists(), f"Missing fixture file listed in manifest: {filename}"
        assert _sha256(file_path) == meta["sha256"], f"SHA-256 mismatch for {filename}"
        payload = json.loads(file_path.read_text(encoding="utf-8"))
        assert payload["count"] == meta["count"]
        assert len(payload["cases"]) == meta["count"]
        assert payload["data_source"] == "mock"


def test_zero_leakage_between_dev_and_held_out() -> None:
    dev_ids: set[str] = set()
    dev_questions: set[str] = set()
    held_ids: set[str] = set()
    held_questions: set[str] = set()

    for path in sorted(FIXTURES_DIR.glob("*.json")):
        if path.name == "MANIFEST.json":
            continue
        payload = json.loads(path.read_text(encoding="utf-8"))
        is_held = path.name.endswith("_HELD_OUT.json")
        for case in payload["cases"]:
            cid = case["case_id"]
            norm_q = " ".join(case["sanitized_input"]["question"].strip().lower().split())
            if is_held:
                held_ids.add(cid)
                held_questions.add(norm_q)
            else:
                dev_ids.add(cid)
                dev_questions.add(norm_q)

    assert dev_ids and held_ids
    assert dev_ids.isdisjoint(held_ids), "case_id leaked between dev and HELD_OUT!"
    assert dev_questions.isdisjoint(held_questions), (
        "question text leaked between dev and HELD_OUT!"
    )


def test_sanitizer_scan_finds_no_secrets_or_pii_in_fixtures() -> None:
    for path in sorted(FIXTURES_DIR.glob("*.json")):
        content = path.read_text(encoding="utf-8")
        for label, pattern in _FORBIDDEN_PATTERNS:
            match = pattern.search(content)
            assert match is None, (
                f"Sanitizer matched '{label}' in {path.name}: {match.group(0)!r}"
            )
