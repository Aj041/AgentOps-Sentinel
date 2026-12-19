"""Automated operational evidence & infrastructure diagnostics collector.

Captures a redacted, integrity-hashed evidence bundle into:
    bench/out/evidence_<YYYYMMDDTHHMMSSZ>/

Never overwrites earlier evidence folders and never copies files into
docs/evidence/ automatically (prints copy commands for human review instead).
Never includes raw prompts, answers, or replay inputs beyond sanitized metadata.
Never represents unknown costs as zero.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

from bench.check_deploy import HttpRequestFn, run_deploy_checks
from client.telemetry import redact_text

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_ROOT = REPO_ROOT / "bench" / "out"

_EXTRA_KEY_PREFIX_RE = re.compile(
    r"\b(?:gsk_[A-Za-z0-9_-]{8,}|xox[baprs]-[A-Za-z0-9-]{8,}|"
    r"AIza[0-9A-Za-z_-]{20,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})\b"
)
_EXTRA_HEADER_SECRET_RE = re.compile(
    r"((?:x-api-key|x-dashboard-auth|x-csrf-token|x-fault-secret|"
    r"sentinel_admin_token|sentinel_operator_token|sentinel_app_token|"
    r"dashboard_auth_secret|fault_control_secret)\s*[:=]\s*)([^\s\"',;}]+)",
    re.IGNORECASE,
)

# Keys whose values must never be dumped raw into operational evidence bundles.
_STRIPPED_CONTENT_KEYS = frozenset(
    {
        "prompt",
        "raw_prompt",
        "answer",
        "raw_answer",
        "question",
        "replay_input",
        "replay_inputs",
        "sanitized_input",
        "messages",
    }
)

CommandRunnerFn = Callable[[list[str], float], tuple[int, str, str]]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _utc_iso(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def redact_evidence_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Apply client sanitizer rules plus extended token/header patterns."""
    cleaned = redact_text(text, extra_secrets=extra_secrets)
    cleaned = _EXTRA_KEY_PREFIX_RE.sub("[REDACTED_KEY]", cleaned)
    cleaned = _EXTRA_HEADER_SECRET_RE.sub(r"\1[REDACTED]", cleaned)
    for secret in extra_secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def sanitize_evidence_value(
    value: Any,
    extra_secrets: tuple[str, ...] = (),
) -> Any:
    """Recursively redact secrets and strip raw prompt/answer/replay content."""
    if isinstance(value, str):
        return redact_evidence_text(value, extra_secrets)
    if isinstance(value, list):
        return [sanitize_evidence_value(item, extra_secrets) for item in value]
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_str = redact_evidence_text(str(k), extra_secrets)
            if key_str.lower() in _STRIPPED_CONTENT_KEYS:
                cleaned[key_str] = "[OMITTED_CONTENT]"
                continue
            cleaned[key_str] = sanitize_evidence_value(v, extra_secrets)
        return cleaned
    return value


def _default_http_request(
    method: str,
    url: str,
    headers: dict[str, str],
    body: str | None,
    timeout: float,
) -> tuple[int, str]:
    data = body.encode("utf-8") if body is not None else None
    req = urllib_request.Request(url=url, data=data, headers=headers, method=method)
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")
    except urllib_error.HTTPError as exc:
        return int(exc.code), exc.read().decode("utf-8", errors="replace")


def _default_cmd_runner(cmd: list[str], timeout: float) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except FileNotFoundError:
        return 127, "", f"command not found: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"command timed out after {timeout}s"


def _fetch_json_first_available(
    http_fn: HttpRequestFn,
    urls: list[str],
    headers: dict[str, str],
    timeout: float,
    extra_secrets: tuple[str, ...],
) -> dict[str, Any]:
    """Query candidate URLs in order; return structured not_available_yet on 404/405."""
    last_status: int | None = None
    last_error: str | None = None
    for url in urls:
        try:
            code, body = http_fn("GET", url, headers, None, timeout)
            last_status = code
            if code == 200:
                try:
                    parsed = json.loads(body)
                except json.JSONDecodeError:
                    return {
                        "available": False,
                        "status": "invalid_json",
                        "http_status": code,
                        "endpoint": url,
                    }
                return {
                    "available": True,
                    "status": "ok",
                    "http_status": code,
                    "endpoint": url,
                    "data": sanitize_evidence_value(parsed, extra_secrets),
                }
            if code in (404, 405):
                continue
            return {
                "available": False,
                "status": f"http_{code}",
                "http_status": code,
                "endpoint": url,
                "detail": redact_evidence_text(body[:300], extra_secrets),
            }
        except Exception as exc:
            last_error = redact_evidence_text(str(exc), extra_secrets)
    return {
        "available": False,
        "status": "not available yet" if last_status in (404, 405) else "unreachable",
        "http_status": last_status,
        "checked_endpoints": urls,
        "detail": last_error or "endpoint not exposed by backend",
    }


def _normalize_usage_unknown_costs(payload: Any) -> Any:
    """Ensure unknown/null cost fields are never converted to 0."""
    if isinstance(payload, list):
        return [_normalize_usage_unknown_costs(item) for item in payload]
    if isinstance(payload, dict):
        out: dict[str, Any] = {}
        for k, v in payload.items():
            if "cost" in k.lower() and (v is None or v == "" or v == "unknown"):
                out[k] = None
            else:
                out[k] = _normalize_usage_unknown_costs(v)
        return out
    return payload


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        normalized = ts.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def _diff_seconds(start_ts: str | None, end_ts: str | None) -> float | str:
    t0 = _parse_iso(start_ts)
    t1 = _parse_iso(end_ts)
    if t0 is None or t1 is None:
        return "unknown"
    delta = (t1 - t0).total_seconds()
    if delta < 0:
        return "unknown"
    return round(delta, 3)


def build_recovery_time_rows(
    incidents_with_audits: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute fault -> detection -> proposal -> approval -> recovery/rollback durations.

    Every timestamp comes strictly from the stored incident/audit trail.
    Missing intervals are reported as the literal string "unknown".
    """
    rows: list[dict[str, Any]] = []
    for item in incidents_with_audits:
        incident = item.get("incident") or {}
        timeline = item.get("timeline") or []

        incident_id = str(incident.get("incident_id") or incident.get("id") or "unknown")
        category = str(incident.get("category") or incident.get("kind") or "unknown")
        final_state = str(incident.get("state") or incident.get("status") or "unknown")

        fault_start_ts: str | None = incident.get("fault_started_at")
        detected_ts: str | None = incident.get("detected_at") or incident.get("created_at")
        proposed_ts: str | None = None
        approved_ts: str | None = None
        terminal_ts: str | None = None
        terminal_kind: str = "unknown"

        for entry in timeline:
            if not isinstance(entry, dict):
                continue
            ts = entry.get("timestamp") or entry.get("created_at") or entry.get("ts")
            to_state = str(
                entry.get("to_state")
                or entry.get("state")
                or entry.get("event_type")
                or entry.get("kind")
                or ""
            ).upper()
            if not detected_ts and "DETECT" in to_state:
                detected_ts = ts
            if not proposed_ts and ("PROPOS" in to_state or "AWAITING_APPROVAL" in to_state):
                proposed_ts = ts
            if not approved_ts and ("APPROV" in to_state or to_state == "APPLIED"):
                approved_ts = ts
            if to_state in ("RESOLVED", "ROLLED_BACK", "REJECTED"):
                terminal_ts = ts
                terminal_kind = to_state
            elif "ROLLBACK" in to_state or "ROLLED_BACK" in to_state:
                terminal_ts = ts
                terminal_kind = "ROLLED_BACK"
            elif "RESOLV" in to_state or "VERIFIED" in to_state:
                terminal_ts = ts
                terminal_kind = "RESOLVED"

        rows.append(
            {
                "incident_id": incident_id,
                "category": category,
                "final_state": final_state,
                "terminal_outcome": terminal_kind if terminal_kind != "unknown" else final_state,
                "timestamps": {
                    "fault_start": fault_start_ts or "unknown",
                    "detected": detected_ts or "unknown",
                    "proposed": proposed_ts or "unknown",
                    "approved": approved_ts or "unknown",
                    "terminal": terminal_ts or "unknown",
                },
                "intervals_seconds": {
                    "fault_to_detection": _diff_seconds(fault_start_ts, detected_ts),
                    "detection_to_proposal": _diff_seconds(detected_ts, proposed_ts),
                    "proposal_to_approval": _diff_seconds(proposed_ts, approved_ts),
                    "approval_to_terminal": _diff_seconds(approved_ts, terminal_ts),
                    "detection_to_terminal": _diff_seconds(detected_ts, terminal_ts),
                    "fault_to_terminal": _diff_seconds(fault_start_ts, terminal_ts),
                },
            }
        )
    return rows


def render_recovery_times_markdown(rows: list[dict[str, Any]], captured_at: str) -> str:
    """Render recovery-time rows as a Markdown table."""
    lines = [
        "# Operational Recovery-Time Summary",
        "",
        f"- **Captured at (UTC):** `{captured_at}`",
        "- **Source:** Incident audit trails / timelines (unknown intervals shown as `unknown`).",
        "",
        "| Incident ID | Category | Final State | Fault -> Detect (s) | Detect -> Propose (s) | Propose -> Approve (s) | Approve -> Recovery/Rollback (s) | Detect -> Terminal (s) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    if not rows:
        lines.append("| *(no incidents captured)* | - | - | unknown | unknown | unknown | unknown | unknown |")
    else:
        for row in rows:
            iv = row["intervals_seconds"]
            lines.append(
                f"| `{row['incident_id']}` | `{row['category']}` | `{row['final_state']}` "
                f"| `{iv['fault_to_detection']}` | `{iv['detection_to_proposal']}` "
                f"| `{iv['proposal_to_approval']}` | `{iv['approval_to_terminal']}` "
                f"| `{iv['detection_to_terminal']}` |"
            )
    lines.append("")
    return "\n".join(lines)


def collect_adoption_delays(
    bench_out_dir: Path,
    extra_secrets: tuple[str, ...],
) -> dict[str, Any]:
    """Read adoption_delay_seconds measurements from existing bench/out/*.json case records."""
    measurements: list[dict[str, Any]] = []
    if bench_out_dir.exists():
        for path in sorted(bench_out_dir.glob("*.json")):
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(data, dict):
                continue
            delay = data.get("adoption_delay_seconds")
            if delay is None and isinstance(data.get("metrics"), dict):
                delay = data["metrics"].get("adoption_delay_seconds")
            if delay is not None:
                measurements.append(
                    sanitize_evidence_value(
                        {
                            "source_file": path.name,
                            "case": data.get("case", "unknown"),
                            "data_source": data.get("data_source", "unknown"),
                            "adoption_delay_seconds": delay,
                            "poll_interval_seconds": data.get("poll_interval_seconds", "unknown"),
                            "captured_at": data.get("end_time") or data.get("timestamp") or "unknown",
                        },
                        extra_secrets,
                    )
                )
    return {
        "available": bool(measurements),
        "count": len(measurements),
        "measurements": measurements,
        "note": (
            "Measured from stored bench/out/*.json case records."
            if measurements
            else "No adoption_delay_seconds records found in bench/out/ yet."
        ),
    }


def collect_container_info(
    cmd_runner: CommandRunnerFn,
    extra_secrets: tuple[str, ...],
    *,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Collect running container image tags, uptime, and non-root `id` checks."""
    rc, stdout, stderr = cmd_runner(
        [
            "docker",
            "ps",
            "--format",
            "{{.ID}}\t{{.Names}}\t{{.Image}}\t{{.Status}}",
        ],
        timeout,
    )
    if rc != 0:
        return {
            "available": False,
            "status": "unavailable",
            "detail": redact_evidence_text((stderr or stdout).strip()[:300], extra_secrets)
            or f"docker ps exited {rc}",
            "containers": [],
        }

    containers: list[dict[str, Any]] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 4:
            continue
        cid, name, image, status_text = parts[0], parts[1], parts[2], parts[3]
        if not any(tok in (name + " " + image).lower() for tok in ("sentinel", "agentops", "target", "dashboard")):
            continue
        id_rc, id_out, id_err = cmd_runner(["docker", "exec", cid, "id"], timeout)
        id_str = (id_out if id_rc == 0 else id_err).strip()
        is_non_root: bool | str = (
            ("uid=0(" not in id_str and "uid=" in id_str) if id_rc == 0 else "unknown"
        )
        containers.append(
            {
                "container_id": cid[:12],
                "name": redact_evidence_text(name, extra_secrets),
                "image": redact_evidence_text(image, extra_secrets),
                "status_uptime": redact_evidence_text(status_text, extra_secrets),
                "id_output": redact_evidence_text(id_str[:200], extra_secrets) or "unknown",
                "non_root": is_non_root,
            }
        )
    return {
        "available": True,
        "status": "ok" if containers else "no_matching_containers",
        "containers": containers,
    }


def collect_log_excerpts(
    *,
    container_info: dict[str, Any],
    log_files: list[Path],
    cmd_runner: CommandRunnerFn,
    extra_secrets: tuple[str, ...],
    tail_lines: int = 80,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Collect redacted log excerpts from local files and running containers."""
    excerpts: list[dict[str, Any]] = []

    for log_path in log_files:
        if not log_path.exists() or not log_path.is_file():
            excerpts.append(
                {
                    "source": str(log_path),
                    "kind": "file",
                    "available": False,
                    "lines": [],
                }
            )
            continue
        raw_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-tail_lines:]
        excerpts.append(
            {
                "source": log_path.name,
                "kind": "file",
                "available": True,
                "line_count": len(raw_lines),
                "lines": [redact_evidence_text(line, extra_secrets) for line in raw_lines],
            }
        )

    for container in container_info.get("containers", []):
        cid = container.get("container_id")
        if not cid:
            continue
        rc, stdout, stderr = cmd_runner(
            ["docker", "logs", "--tail", str(tail_lines), cid],
            timeout,
        )
        combined = (stdout + "\n" + stderr).strip()
        lines = combined.splitlines()[-tail_lines:] if combined else []
        excerpts.append(
            {
                "source": f"docker:{container.get('name', cid)}",
                "kind": "docker_logs",
                "available": rc == 0,
                "line_count": len(lines),
                "lines": [redact_evidence_text(line, extra_secrets) for line in lines],
            }
        )

    return {
        "captured_at": _utc_iso(),
        "infriqa_logs_access": (
            "UNKNOWN / BLOCKED (see docs/evidence/infriqa_preflight.md: "
            "no live Infriqa container logs available yet)"
        ),
        "excerpts": excerpts,
    }


def _allocate_evidence_dir(out_root: Path, captured_at: datetime) -> Path:
    """Create a unique evidence_<timestamp> directory without overwriting earlier ones."""
    out_root.mkdir(parents=True, exist_ok=True)
    base_name = f"evidence_{captured_at.strftime('%Y%m%dT%H%M%SZ')}"
    candidate = out_root / base_name
    suffix = 1
    while candidate.exists():
        candidate = out_root / f"{base_name}_{suffix:02d}"
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def capture_evidence_bundle(
    *,
    sentinel_url: str = "",
    target_url: str = "",
    dashboard_url: str = "",
    app_id: str = "",
    app_token: str = "",
    admin_token: str = "",
    operator_token: str = "",
    extra_secrets: Iterable[str] = (),
    out_root: Path = DEFAULT_OUT_ROOT,
    log_files: list[Path] | None = None,
    include_docker: bool = True,
    timeout_seconds: float = 5.0,
    http_fn: HttpRequestFn | None = None,
    cmd_runner: CommandRunnerFn | None = None,
) -> Path:
    """Collect operational evidence into a new timestamped folder with MANIFEST.json."""
    captured_dt = _utc_now()
    captured_iso = _utc_iso(captured_dt)
    req = http_fn or _default_http_request
    runner = cmd_runner or _default_cmd_runner

    s_url = sentinel_url.strip().rstrip("/")
    t_url = target_url.strip().rstrip("/")
    d_url = dashboard_url.strip().rstrip("/")
    a_id = app_id.strip()

    secrets_tuple = tuple(
        s
        for s in (
            app_token.strip(),
            admin_token.strip(),
            operator_token.strip(),
            os.getenv("DASHBOARD_AUTH_SECRET", "").strip(),
            os.getenv("FAULT_CONTROL_SECRET", "").strip(),
            *(str(x).strip() for x in extra_secrets),
        )
        if s
    )

    bundle_dir = _allocate_evidence_dir(out_root, captured_dt)

    # 1. Deploy check JSON
    deploy_checks = run_deploy_checks(
        sentinel_url=s_url,
        target_url=t_url,
        dashboard_url=d_url,
        app_id=a_id,
        app_token=app_token,
        timeout_seconds=timeout_seconds,
        http_fn=req,
    )
    deploy_payload = sanitize_evidence_value(
        {
            "captured_at": captured_iso,
            "checks": [asdict(c) for c in deploy_checks],
        },
        secrets_tuple,
    )
    _write_json(bundle_dir / "deploy_check.json", deploy_payload)

    # 2. Backend self-monitoring & usage JSON
    admin_headers = (
        {"Authorization": f"Bearer {admin_token.strip()}"}
        if admin_token.strip()
        else (
            {"Authorization": f"Bearer {operator_token.strip()}"}
            if operator_token.strip()
            else {}
        )
    )
    app_headers = {"Authorization": f"Bearer {app_token.strip()}"} if app_token.strip() else {}

    if s_url:
        self_monitoring = _fetch_json_first_available(
            req,
            [f"{s_url}/api/v1/admin/self", f"{s_url}/v1/admin/self"],
            admin_headers,
            timeout_seconds,
            secrets_tuple,
        )
        usage = _fetch_json_first_available(
            req,
            [f"{s_url}/api/v1/admin/usage", f"{s_url}/v1/admin/usage"],
            admin_headers,
            timeout_seconds,
            secrets_tuple,
        )
        usage = _normalize_usage_unknown_costs(usage)
    else:
        self_monitoring = {
            "available": False,
            "status": "not available yet",
            "detail": "SENTINEL_BASE_URL not configured",
        }
        usage = {
            "available": False,
            "status": "not available yet",
            "detail": "SENTINEL_BASE_URL not configured",
        }
    self_monitoring["captured_at"] = captured_iso
    usage["captured_at"] = captured_iso
    _write_json(bundle_dir / "self_monitoring.json", self_monitoring)
    _write_json(bundle_dir / "usage.json", usage)

    # 3. Active config + config history snapshot
    if s_url and a_id and app_token.strip():
        active_cfg = _fetch_json_first_available(
            req,
            [f"{s_url}/api/v1/apps/{a_id}/config"],
            app_headers,
            timeout_seconds,
            secrets_tuple,
        )
        cfg_history = _fetch_json_first_available(
            req,
            [f"{s_url}/api/v1/apps/{a_id}/config/history"],
            app_headers,
            timeout_seconds,
            secrets_tuple,
        )
    else:
        active_cfg = {"available": False, "status": "skipped", "detail": "missing sentinel URL/app_id/app_token"}
        cfg_history = {"available": False, "status": "skipped", "detail": "missing sentinel URL/app_id/app_token"}
    _write_json(
        bundle_dir / "config_snapshot.json",
        {
            "captured_at": captured_iso,
            "app_id": a_id or "unknown",
            "active": active_cfg,
            "history": cfg_history,
        },
    )

    # 4. Incident list + per-incident audit/timeline trails
    incidents_with_audits: list[dict[str, Any]] = []
    incidents_status = "skipped"
    if s_url and a_id and app_token.strip():
        inc_resp = _fetch_json_first_available(
            req,
            [f"{s_url}/api/v1/apps/{a_id}/incidents?limit=50"],
            app_headers,
            timeout_seconds,
            secrets_tuple,
        )
        incidents_status = str(inc_resp.get("status", "unknown"))
        raw_inc_data = inc_resp.get("data")
        inc_items: list[dict[str, Any]] = []
        if isinstance(raw_inc_data, dict):
            for key in ("incidents", "items", "data"):
                if isinstance(raw_inc_data.get(key), list):
                    inc_items = raw_inc_data[key]
                    break
        elif isinstance(raw_inc_data, list):
            inc_items = raw_inc_data

        for inc in inc_items:
            if not isinstance(inc, dict):
                continue
            inc_id = inc.get("incident_id") or inc.get("id")
            timeline_items: list[dict[str, Any]] = []
            if inc_id:
                tl_resp = _fetch_json_first_available(
                    req,
                    [f"{s_url}/api/v1/apps/{a_id}/incidents/{inc_id}/timeline?limit=100"],
                    app_headers,
                    timeout_seconds,
                    secrets_tuple,
                )
                tl_data = tl_resp.get("data")
                if isinstance(tl_data, dict):
                    for key in ("timeline", "items", "events", "transitions"):
                        if isinstance(tl_data.get(key), list):
                            timeline_items = tl_data[key]
                            break
                elif isinstance(tl_data, list):
                    timeline_items = tl_data
            incidents_with_audits.append(
                sanitize_evidence_value(
                    {"incident": inc, "timeline": timeline_items},
                    secrets_tuple,
                )
            )

    _write_json(
        bundle_dir / "incidents_and_audits.json",
        {
            "captured_at": captured_iso,
            "app_id": a_id or "unknown",
            "status": incidents_status,
            "count": len(incidents_with_audits),
            "incidents": incidents_with_audits,
        },
    )

    # 5. Recovery-time table (JSON + Markdown)
    recovery_rows = build_recovery_time_rows(incidents_with_audits)
    _write_json(
        bundle_dir / "recovery_times.json",
        {
            "captured_at": captured_iso,
            "rows": recovery_rows,
        },
    )
    (bundle_dir / "recovery_times.md").write_text(
        render_recovery_times_markdown(recovery_rows, captured_iso),
        encoding="utf-8",
    )

    # 6. Adoption delay measurements from bench/out/*.json
    adoption_delays = collect_adoption_delays(out_root, secrets_tuple)
    adoption_delays["captured_at"] = captured_iso
    _write_json(bundle_dir / "adoption_delays.json", adoption_delays)

    # 7. Container info (image tags, uptime, non-root check)
    if include_docker:
        container_info = collect_container_info(runner, secrets_tuple, timeout=timeout_seconds)
    else:
        container_info = {"available": False, "status": "skipped", "containers": []}
    container_info["captured_at"] = captured_iso
    _write_json(bundle_dir / "container_info.json", container_info)

    # 8. Redacted log excerpts
    log_excerpts = collect_log_excerpts(
        container_info=container_info,
        log_files=log_files or [],
        cmd_runner=runner,
        extra_secrets=secrets_tuple,
        timeout=timeout_seconds,
    )
    _write_json(bundle_dir / "log_excerpts.json", log_excerpts)

    # 9. MANIFEST.json with SHA-256 and timestamps for every file
    manifest_files: list[dict[str, Any]] = []
    for artifact in sorted(bundle_dir.iterdir()):
        if not artifact.is_file() or artifact.name == "MANIFEST.json":
            continue
        manifest_files.append(
            {
                "file": artifact.name,
                "sha256": _sha256_file(artifact),
                "size_bytes": artifact.stat().st_size,
                "captured_at": captured_iso,
            }
        )
    _write_json(
        bundle_dir / "MANIFEST.json",
        {
            "bundle": bundle_dir.name,
            "captured_at": captured_iso,
            "file_count": len(manifest_files),
            "files": manifest_files,
        },
    )
    return bundle_dir


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Capture redacted operational diagnostics and evidence into bench/out/evidence_<timestamp>/."
    )
    parser.add_argument("--sentinel-url", default=os.getenv("SENTINEL_BASE_URL", ""))
    parser.add_argument("--target-url", default=os.getenv("TARGET_BASE_URL", ""))
    parser.add_argument("--dashboard-url", default=os.getenv("DASHBOARD_BASE_URL", ""))
    parser.add_argument("--app-id", default=os.getenv("SENTINEL_APP_ID", ""))
    parser.add_argument("--out-root", type=Path, default=DEFAULT_OUT_ROOT)
    parser.add_argument(
        "--log-file",
        action="append",
        default=[],
        help="Optional local log file path to include redacted tail excerpts from (repeatable).",
    )
    parser.add_argument(
        "--no-docker",
        action="store_true",
        help="Skip docker ps/exec/logs inspection.",
    )
    parser.add_argument("--timeout", type=float, default=5.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    bundle_dir = capture_evidence_bundle(
        sentinel_url=args.sentinel_url,
        target_url=args.target_url,
        dashboard_url=args.dashboard_url,
        app_id=args.app_id,
        app_token=os.getenv("SENTINEL_APP_TOKEN", ""),
        admin_token=os.getenv("SENTINEL_ADMIN_TOKEN", ""),
        operator_token=os.getenv("SENTINEL_OPERATOR_TOKEN", ""),
        out_root=args.out_root,
        log_files=[Path(p) for p in args.log_file],
        include_docker=not args.no_docker,
        timeout_seconds=args.timeout,
    )
    print(f"Evidence bundle written to: {bundle_dir}")
    print(f"Manifest: {bundle_dir / 'MANIFEST.json'}")
    print("")
    print("Files were NOT copied into docs/evidence/ automatically.")
    print("Review the bundle for redaction, then copy selected files manually:")
    print(f"  mkdir -p docs/evidence/{bundle_dir.name}")
    print(f"  cp {bundle_dir}/MANIFEST.json {bundle_dir}/deploy_check.json {bundle_dir}/recovery_times.md docs/evidence/{bundle_dir.name}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
