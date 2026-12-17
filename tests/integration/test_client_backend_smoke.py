"""End-to-end integration smoke tests: real client against real or mock backend.

Set SENTINEL_BACKEND_DIR to a checkout/worktree of Person 1's `backend` branch
to exercise the REAL Sentinel FastAPI + SQLite backend. If unset, falls back to
tests/integration/mock_backend.py and explicitly marks the run as MOCK BACKEND.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request

import pytest

from client import ConfigManager, ConfigState, TelemetryClient

POLL_INTERVAL_SECONDS = 0.25


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_json(
    method: str,
    url: str,
    *,
    token: str | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 5.0,
) -> tuple[int, Any]:
    headers = {"Accept": "application/json"}
    data: bytes | None = None
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib_request.Request(url=url, data=data, headers=headers, method=method)
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), json.loads(raw) if raw else None
    except urllib_error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            parsed = raw
        return int(exc.code), parsed


@dataclass
class BackendHandle:
    """Manages a live uvicorn subprocess for either REAL BACKEND or MOCK BACKEND."""

    mode: str  # "REAL BACKEND" or "MOCK BACKEND"
    base_url: str
    port: int
    db_path: Path
    admin_token: str
    operator_token: str
    backend_dir: Path | None
    log_path: Path
    _proc: subprocess.Popen[str] | None = None

    def start(self) -> None:
        env = os.environ.copy()
        env["SENTINEL_DB_PATH"] = str(self.db_path)
        env["SENTINEL_ADMIN_TOKEN"] = self.admin_token
        env["SENTINEL_OPERATOR_TOKEN"] = self.operator_token
        env["SENTINEL_INVESTIGATOR_PROVIDER"] = "mock"
        env["SENTINEL_LOG_LEVEL"] = "INFO"

        if self.mode == "REAL BACKEND":
            assert self.backend_dir is not None
            env["PYTHONPATH"] = str(self.backend_dir)
            target_app = "sentinel.main:app"
            proc_cwd: str | None = str(self.backend_dir)
        else:
            repo_root = Path(__file__).resolve().parents[2]
            env["PYTHONPATH"] = str(repo_root)
            target_app = "tests.integration.mock_backend:app"
            proc_cwd = str(repo_root)

        log_file = self.log_path.open("a", encoding="utf-8")
        self._proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                target_app,
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--no-access-log",
            ],
            cwd=proc_cwd,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self._wait_ready()

    def _wait_ready(self, timeout: float = 15.0) -> None:
        deadline = time.monotonic() + timeout
        last_err = "never contacted"
        while time.monotonic() < deadline:
            if self._proc is not None and self._proc.poll() is not None:
                logs = self.read_logs()
                raise RuntimeError(
                    f"{self.mode} exited prematurely with code {self._proc.returncode}.\n{logs}"
                )
            try:
                h_code, _ = _http_json("GET", f"{self.base_url}/health", timeout=1.0)
                r_code, _ = _http_json("GET", f"{self.base_url}/api/v1/ready", timeout=1.0)
                if h_code == 200 and r_code == 200:
                    return
                last_err = f"/health={h_code}, /api/v1/ready={r_code}"
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
            time.sleep(0.15)
        raise RuntimeError(
            f"{self.mode} failed to become healthy/ready at {self.base_url} "
            f"within {timeout}s ({last_err}).\nLogs:\n{self.read_logs()}"
        )

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=5.0)
        self._proc = None

    def restart(self) -> None:
        self.stop()
        self.start()

    def read_logs(self) -> str:
        if self.log_path.exists():
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        return ""

    def advance_config(
        self,
        app_id: str,
        *,
        expected_version: int,
        cache_enabled: bool = True,
        rollback_to: int | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Advance config version using real Store.update/restore or mock endpoint."""
        if self.mode == "REAL BACKEND":
            assert self.backend_dir is not None
            code = """
import json, sys
from pathlib import Path
from sentinel.models import Settings
from sentinel.store import Conflict, Store

store = Store(Path(sys.argv[1]))
app_id = sys.argv[2]
expected = int(sys.argv[3])
rollback_to = sys.argv[4]
cache_enabled = sys.argv[5] == "true"

try:
    if rollback_to != "none":
        cfg = store.restore(app_id, expected, int(rollback_to))
    else:
        cur = store.active(app_id)
        data = cur.model_dump(include={"cache", "agent", "retry", "provider"})
        data["cache"] = {"enabled": cache_enabled, "mode": "exact", "ttl_s": 120}
        cfg = store.update(app_id, expected, Settings.model_validate(data))
    print(json.dumps({"status": 201, "body": cfg.model_dump()}))
except Conflict as exc:
    print(json.dumps({"status": 409, "body": {"detail": getattr(exc, "code", str(exc))}}))
"""
            env = os.environ.copy()
            env["PYTHONPATH"] = str(self.backend_dir)
            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    code,
                    str(self.db_path),
                    app_id,
                    str(expected_version),
                    str(rollback_to) if rollback_to is not None else "none",
                    "true" if cache_enabled else "false",
                ],
                cwd=str(self.backend_dir),
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
            parsed = json.loads(proc.stdout.strip())
            return int(parsed["status"]), parsed["body"]

        # MOCK BACKEND path
        payload: dict[str, Any] = {
            "expected_version": expected_version,
            "cache": {
                "enabled": False if rollback_to is not None else cache_enabled,
                "mode": "exact",
                "ttl_s": 60 if rollback_to is not None else 120,
            },
            "applied_by": "rollback" if rollback_to is not None else "operator",
        }
        return _http_json(
            "POST",
            f"{self.base_url}/_mock/apps/{app_id}/config",
            token=self.admin_token,
            payload=payload,
        )


@pytest.fixture(scope="module")
def running_backend(tmp_path_factory: pytest.TempPathFactory) -> BackendHandle:
    tmp_dir = tmp_path_factory.mktemp("sentinel_smoke")
    raw_dir = os.getenv("SENTINEL_BACKEND_DIR", "").strip()
    backend_dir = Path(raw_dir) if raw_dir else None
    use_real = backend_dir is not None and (backend_dir / "sentinel" / "api.py").exists()

    mode = "REAL BACKEND" if use_real else "MOCK BACKEND"
    port = _free_port()
    handle = BackendHandle(
        mode=mode,
        base_url=f"http://127.0.0.1:{port}",
        port=port,
        db_path=tmp_dir / ("sentinel.sqlite3" if use_real else "mock_state.json"),
        admin_token=secrets.token_urlsafe(32),
        operator_token=secrets.token_urlsafe(32),
        backend_dir=backend_dir if use_real else None,
        log_path=tmp_dir / "backend.log",
    )
    print(f"\n[integration-smoke] Running against {mode} at {handle.base_url}")
    handle.start()
    try:
        yield handle
    finally:
        handle.stop()


@pytest.mark.integration
def test_client_backend_end_to_end_smoke(
    running_backend: BackendHandle,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Exercise the Phase 1B integration gate end-to-end against live HTTP."""
    caplog.set_level(logging.INFO, logger="sentinel.client")

    # (0) Contract: Routes — GET /health and GET /api/v1/ready return HTTP 200.
    h_status, h_body = _http_json("GET", f"{running_backend.base_url}/health")
    assert h_status == 200 and h_body == {"status": "ok"}
    r_status, r_body = _http_json("GET", f"{running_backend.base_url}/api/v1/ready")
    assert r_status == 200 and r_body == {"status": "ready"}

    # (1) Contract: Routes — POST /api/v1/apps with admin Bearer registers app once.
    reg_status, reg_body = _http_json(
        "POST",
        f"{running_backend.base_url}/api/v1/apps",
        token=running_backend.admin_token,
        payload={"name": "smoke-demo-app"},
    )
    assert reg_status == 201
    app_id = reg_body["app_id"]
    app_token = reg_body["app_token"]
    assert app_id and app_token

    # Register a second app to verify cross-application isolation later.
    reg2_status, reg2_body = _http_json(
        "POST",
        f"{running_backend.base_url}/api/v1/apps",
        token=running_backend.admin_token,
        payload={"name": "other-isolated-app"},
    )
    assert reg2_status == 201
    other_app_id = reg2_body["app_id"]
    other_app_token = reg2_body["app_token"]

    # (2) Contract: Configuration — client polls GET A/config and adopts version 1.
    lkg_path = tmp_path / "lkg.json"
    cfg_mgr = ConfigManager(
        sentinel_url=running_backend.base_url,
        app_id=app_id,
        app_token=app_token,
        poll_interval_seconds=POLL_INTERVAL_SECONDS,
        lkg_path=lkg_path,
        http_timeout_seconds=2.0,
        jitter_fn=lambda _lo, _hi: 0.0,
    )
    cfg_mgr.start()
    try:
        deadline = time.monotonic() + (POLL_INTERVAL_SECONDS * 4)
        while cfg_mgr.current().version != 1 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert cfg_mgr.current().version == 1
        assert cfg_mgr.current().applied_by == "bootstrap"
        assert cfg_mgr.status().state == ConfigState.OK

        # (3) Contract: Configuration — version 2 created with expected_version=1;
        # client adopts v2 within 2x poll interval (small slack for OS scheduling).
        upd_status, upd_body = running_backend.advance_config(
            app_id, expected_version=1, cache_enabled=True
        )
        assert upd_status == 201
        assert upd_body["version"] == 2
        assert upd_body["parent_version"] == 1

        deadline = time.monotonic() + (POLL_INTERVAL_SECONDS * 2.5)
        while cfg_mgr.current().version != 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert cfg_mgr.current().version == 2
        assert cfg_mgr.current().cache.enabled is True

        # (4) Contract: Configuration optimistic concurrency — stale expected_version=1 -> 409.
        stale_status, stale_body = running_backend.advance_config(
            app_id, expected_version=1, cache_enabled=False
        )
        assert stale_status == 409
        assert stale_body["detail"] == "stale_version"

        # Rollback creates version 3 (applied_by="rollback"); monotonic adoption adopts it.
        rb_status, rb_body = running_backend.advance_config(
            app_id, expected_version=2, rollback_to=1
        )
        assert rb_status == 201
        assert rb_body["version"] == 3
        assert rb_body["applied_by"] == "rollback"
        deadline = time.monotonic() + (POLL_INTERVAL_SECONDS * 2.5)
        while cfg_mgr.current().version != 3 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert cfg_mgr.current().version == 3
        assert cfg_mgr.current().applied_by == "rollback"
        assert cfg_mgr.current().cache.enabled is False

        # (5) Contract: Events & Dedupe — send 25 events, GET returns 25;
        # re-sending exact same 25 events (same event_id) leaves 25 (409 duplicate_event).
        telemetry = TelemetryClient(
            sentinel_url=running_backend.base_url,
            app_id=app_id,
            app_token=app_token,
            config_manager=cfg_mgr,
            max_batch_size=10,
            queue_max_events=50,
            flush_interval_seconds=0.1,
            max_retries=1,
        )
        events = [
            telemetry.build_event_from_span(
                latency_ms=50.0 + idx,
                tokens_in=80,
                tokens_out=20,
                iterations=1,
                cache_hit=False,
                provider="mock",
                model="mock-v1",
                status="ok",
                prompt_text=f"smoke prompt {idx}",
            )
            for idx in range(25)
        ]
        for ev in events:
            telemetry.emit(ev)
        while telemetry.status().queue_depth > 0:
            telemetry.flush_once()
        assert telemetry.status().sent == 25
        assert telemetry.status().rejected == 0

        list_status, list_body = _http_json(
            "GET",
            f"{running_backend.base_url}/api/v1/apps/{app_id}/telemetry?limit=100",
            token=app_token,
        )
        assert list_status == 200
        assert len(list_body) == 25

        # Re-send the exact same 25 events (same event_id) — backend dedupes with 409 duplicate_event.
        for ev in events:
            telemetry.emit(ev)
        while telemetry.status().queue_depth > 0:
            telemetry.flush_once()
        assert telemetry.status().sent == 50
        assert telemetry.status().rejected == 0

        list_status2, list_body2 = _http_json(
            "GET",
            f"{running_backend.base_url}/api/v1/apps/{app_id}/telemetry?limit=100",
            token=app_token,
        )
        assert list_status2 == 200
        assert len(list_body2) == 25

        # Phase 5A Contract: Verification evidence attached to a delivered event.
        ev_status, _ev_body = telemetry.submit_verification_evidence(
            events[0].event_id,
            traffic_origin="demo",
            quality_passed=True,
        )
        assert ev_status in (200, 201)

        # (6) Contract: Failures / Auth — wrong token -> 401; cross-app token -> 401;
        # mismatched body app_id -> 403 app_mismatch.
        bad_tok_status, _ = _http_json(
            "GET",
            f"{running_backend.base_url}/api/v1/apps/{app_id}/config",
            token="invalid-token-value",
        )
        assert bad_tok_status == 401

        cross_app_status, _ = _http_json(
            "GET",
            f"{running_backend.base_url}/api/v1/apps/{app_id}/config",
            token=other_app_token,
        )
        assert cross_app_status == 401

        mismatch_payload = events[0].to_wire_dict()
        mismatch_payload["app_id"] = other_app_id
        mismatch_status, mismatch_body = _http_json(
            "POST",
            f"{running_backend.base_url}/api/v1/apps/{app_id}/telemetry",
            token=app_token,
            payload=mismatch_payload,
        )
        assert mismatch_status == 403
        assert mismatch_body["detail"] == "app_mismatch"

        # (7) Contract: Client outage resilience — stop backend mid-test;
        # client keeps version 3 from memory/LKG and recovers after restart.
        running_backend.stop()
        deadline = time.monotonic() + (POLL_INTERVAL_SECONDS * 6)
        while cfg_mgr.status().consecutive_failures == 0 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert cfg_mgr.current().version == 3
        assert cfg_mgr.status().state == ConfigState.DEGRADED

        running_backend.restart()
        assert cfg_mgr.poll_once() is False  # same version 3, backend healthy again
        assert cfg_mgr.current().version == 3
        assert cfg_mgr.status().state == ConfigState.OK
    finally:
        cfg_mgr.stop(timeout=2.0)

    # (8) Contract: Secret hygiene — neither admin_token nor app_token in any logs.
    combined_logs = caplog.text + "\n" + running_backend.read_logs()
    assert running_backend.admin_token not in combined_logs
    assert app_token not in combined_logs
    assert other_app_token not in combined_logs
