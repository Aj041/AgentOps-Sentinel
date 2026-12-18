"""Non-destructive deployment health & readiness checker for AgentOps Sentinel.

Checks only the URLs explicitly provided via environment variables:
  SENTINEL_BASE_URL, TARGET_BASE_URL, DASHBOARD_BASE_URL,
  SENTINEL_APP_ID, SENTINEL_APP_TOKEN

Any unset URL or credential produces SKIPPED (never PASS). Never prints tokens
or writes secrets to --json output. Exits non-zero on any FAIL.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

from client.telemetry import hash_prompt, redact_text

HttpRequestFn = Callable[
    [str, str, dict[str, str], str | None, float], tuple[int, str]
]


@dataclass(frozen=True)
class CheckResult:
    """Single deployment check outcome."""

    check: str
    status: str  # "PASS" | "FAIL" | "SKIPPED"
    latency_ms: float | None
    evidence: str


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


def _call_with_single_retry(
    http_fn: HttpRequestFn,
    method: str,
    url: str,
    headers: dict[str, str],
    body: str | None,
    timeout: float,
) -> tuple[int, str, float]:
    t0 = perf_counter()
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            code, text = http_fn(method, url, headers, body, timeout)
            return code, text, round((perf_counter() - t0) * 1000.0, 2)
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                continue
    raise last_exc if last_exc is not None else RuntimeError("request failed")


def run_deploy_checks(
    *,
    sentinel_url: str = "",
    target_url: str = "",
    dashboard_url: str = "",
    app_id: str = "",
    app_token: str = "",
    timeout_seconds: float = 5.0,
    http_fn: HttpRequestFn | None = None,
) -> list[CheckResult]:
    """Execute all configured deployment checks without running load."""
    req = http_fn or _default_http_request
    s_url = sentinel_url.strip().rstrip("/")
    t_url = target_url.strip().rstrip("/")
    d_url = dashboard_url.strip().rstrip("/")
    a_id = app_id.strip()
    a_tok = app_token.strip()
    secrets_tuple = (a_tok,) if a_tok else ()

    results: list[CheckResult] = []

    def _simple_get(name: str, base: str, path: str, label: str) -> None:
        if not base:
            results.append(
                CheckResult(name, "SKIPPED", None, f"{label} not set")
            )
            return
        try:
            code, text, ms = _call_with_single_retry(
                req, "GET", f"{base}{path}", {"Accept": "application/json"}, None, timeout_seconds
            )
            snippet = redact_text(text.strip()[:120], secrets_tuple)
            if code == 200:
                results.append(CheckResult(name, "PASS", ms, f"HTTP 200 {snippet}"))
            else:
                results.append(CheckResult(name, "FAIL", ms, f"HTTP {code} {snippet}"))
        except Exception as exc:
            safe = redact_text(f"{type(exc).__name__}: {exc}", secrets_tuple)
            results.append(CheckResult(name, "FAIL", None, safe))

    # 1-2. Backend /health and /api/v1/ready
    _simple_get("backend_health", s_url, "/health", "SENTINEL_BASE_URL")
    _simple_get("backend_ready", s_url, "/api/v1/ready", "SENTINEL_BASE_URL")

    # 3-4. Target app /health and /state
    _simple_get("target_health", t_url, "/health", "TARGET_BASE_URL")
    _simple_get("target_state", t_url, "/state", "TARGET_BASE_URL")

    # 5. Dashboard GET /
    _simple_get("dashboard_root", d_url, "/", "DASHBOARD_BASE_URL")

    # 6. Config poll with demo app token
    active_version: int | None = None
    if not (s_url and a_id and a_tok):
        results.append(
            CheckResult(
                "config_poll",
                "SKIPPED",
                None,
                "SENTINEL_BASE_URL, SENTINEL_APP_ID, or SENTINEL_APP_TOKEN not set",
            )
        )
    else:
        try:
            code, text, ms = _call_with_single_retry(
                req,
                "GET",
                f"{s_url}/api/v1/apps/{a_id}/config",
                {"Authorization": f"Bearer {a_tok}", "Accept": "application/json"},
                None,
                timeout_seconds,
            )
            if code == 200:
                parsed = json.loads(text)
                ver = parsed.get("version")
                if isinstance(ver, int) and not isinstance(ver, bool) and ver >= 1:
                    active_version = ver
                    results.append(
                        CheckResult("config_poll", "PASS", ms, f"HTTP 200 version={ver}")
                    )
                else:
                    results.append(
                        CheckResult("config_poll", "FAIL", ms, "invalid version in config")
                    )
            else:
                results.append(
                    CheckResult(
                        "config_poll",
                        "FAIL",
                        ms,
                        redact_text(f"HTTP {code} {text[:120]}", secrets_tuple),
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    "config_poll",
                    "FAIL",
                    None,
                    redact_text(f"{type(exc).__name__}: {exc}", secrets_tuple),
                )
            )

    # 7. Telemetry round-trip (1 diagnostic event + readback)
    if not (s_url and a_id and a_tok and active_version is not None):
        results.append(
            CheckResult(
                "telemetry_round_trip",
                "SKIPPED",
                None,
                "requires SENTINEL_BASE_URL, app credentials, and passing config_poll",
            )
        )
    else:
        diag_event_id = str(uuid.uuid4())
        diag_payload = json.dumps(
            {
                "event_id": diag_event_id,
                "app_id": a_id,
                "request_id": str(uuid.uuid4()),
                "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                "config_version": active_version,
                "latency_ms": 1.0,
                "tokens_in": 1,
                "tokens_out": 1,
                "iterations": 1,
                "cache_hit": False,
                "provider": "mock",
                "model": "mock-v1",
                "status": "ok",
                "error_category": None,
                "prompt_hash": hash_prompt("deploy_check_diagnostic"),
                "task_completed": True,
                "estimated_cost": None,
                "pricing_assumptions": None,
                "replay_case_id": None,
            }
        )
        try:
            p_code, p_text, p_ms = _call_with_single_retry(
                req,
                "POST",
                f"{s_url}/api/v1/apps/{a_id}/telemetry",
                {
                    "Authorization": f"Bearer {a_tok}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                diag_payload,
                timeout_seconds,
            )
            if p_code not in (200, 201):
                results.append(
                    CheckResult(
                        "telemetry_round_trip",
                        "FAIL",
                        p_ms,
                        redact_text(f"POST HTTP {p_code} {p_text[:120]}", secrets_tuple),
                    )
                )
            else:
                g_code, g_text, g_ms = _call_with_single_retry(
                    req,
                    "GET",
                    f"{s_url}/api/v1/apps/{a_id}/telemetry?limit=50",
                    {"Authorization": f"Bearer {a_tok}", "Accept": "application/json"},
                    None,
                    timeout_seconds,
                )
                events = json.loads(g_text) if g_code == 200 else []
                found = any(
                    isinstance(e, dict) and e.get("event_id") == diag_event_id
                    for e in events
                )
                total_ms = round(p_ms + g_ms, 2)
                if g_code == 200 and found:
                    results.append(
                        CheckResult(
                            "telemetry_round_trip",
                            "PASS",
                            total_ms,
                            f"event_id={diag_event_id} stored and read back",
                        )
                    )
                else:
                    results.append(
                        CheckResult(
                            "telemetry_round_trip",
                            "FAIL",
                            total_ms,
                            f"GET HTTP {g_code}, event_found={found}",
                        )
                    )
        except Exception as exc:
            results.append(
                CheckResult(
                    "telemetry_round_trip",
                    "FAIL",
                    None,
                    redact_text(f"{type(exc).__name__}: {exc}", secrets_tuple),
                )
            )

    # 8. Proxy allow-list check (disallowed admin route must be refused)
    if not d_url:
        results.append(
            CheckResult(
                "proxy_allowlist", "SKIPPED", None, "DASHBOARD_BASE_URL not set"
            )
        )
    else:
        try:
            code, text, ms = _call_with_single_retry(
                req,
                "POST",
                f"{d_url}/api/v1/apps",
                {"Content-Type": "application/json", "Accept": "application/json"},
                json.dumps({"name": "disallowed-probe"}),
                timeout_seconds,
            )
            if code in (401, 403, 404, 405):
                results.append(
                    CheckResult(
                        "proxy_allowlist",
                        "PASS",
                        ms,
                        f"disallowed POST /api/v1/apps refused with HTTP {code}",
                    )
                )
            else:
                results.append(
                    CheckResult(
                        "proxy_allowlist",
                        "FAIL",
                        ms,
                        redact_text(
                            f"expected refusal, got HTTP {code} {text[:120]}",
                            secrets_tuple,
                        ),
                    )
                )
        except Exception as exc:
            results.append(
                CheckResult(
                    "proxy_allowlist",
                    "FAIL",
                    None,
                    redact_text(f"{type(exc).__name__}: {exc}", secrets_tuple),
                )
            )

    return results


def _print_table(results: list[CheckResult]) -> None:
    print(f"{'CHECK':<24} {'STATUS':<8} {'LATENCY_MS':<12} EVIDENCE")
    print("-" * 80)
    for r in results:
        lat = f"{r.latency_ms:.2f}" if r.latency_ms is not None else "-"
        print(f"{r.check:<24} {r.status:<8} {lat:<12} {r.evidence}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run non-destructive deployment health checks."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Write sanitized JSON report to bench/out/deploy_check_<timestamp>.json",
    )
    parser.add_argument("--out-dir", default="bench/out")
    args = parser.parse_args(argv)

    checked_at = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    results = run_deploy_checks(
        sentinel_url=os.getenv("SENTINEL_BASE_URL", ""),
        target_url=os.getenv("TARGET_BASE_URL", ""),
        dashboard_url=os.getenv("DASHBOARD_BASE_URL", ""),
        app_id=os.getenv("SENTINEL_APP_ID", ""),
        app_token=os.getenv("SENTINEL_APP_TOKEN", ""),
    )
    _print_table(results)

    if args.json:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"deploy_check_{checked_at}.json"
        payload: dict[str, Any] = {
            "checked_at_utc": checked_at,
            "checks": [asdict(r) for r in results],
            "any_failed": any(r.status == "FAIL" for r in results),
        }
        out_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"\nWrote sanitized JSON report: {out_file}")

    return 1 if any(r.status == "FAIL" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
