"""Explicit one-incident Groq smoke test. Run only when live inference is authorized."""
import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sentinel.detectors.service import execute
from sentinel.models import Event, Registration
from sentinel.store import Store
from .engine import Limits, investigate
from .provider import GroqProvider


def load_key(path: Path) -> None:
    if os.environ.get("GROQ_API_KEY"):
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, sep, value = line.partition("=")
        if sep and name.strip() == "GROQ_API_KEY":
            os.environ["GROQ_API_KEY"] = value.strip().strip('"').strip("'")
            return
    raise RuntimeError("GROQ_API_KEY missing")


async def run(store: Store, provider) -> dict:
    account = store.register(Registration(name="groq-smoke"))
    now = datetime.now(UTC)
    for age, latency in ((600, 100), (60, 250)):
        for _ in range(20):
            store.ingest(Event(event_id=str(uuid4()), app_id=account.app_id,
                request_id=str(uuid4()), timestamp=(now-timedelta(seconds=age)).isoformat().replace("+00:00", "Z"),
                config_version=1, latency_ms=latency, tokens_in=100, tokens_out=20,
                iterations=1, cache_hit=False, provider="mock", model="mock-v1",
                status="ok", error_category=None, prompt_hash="a"*64, task_completed=True,
                estimated_cost=None, pricing_assumptions=None))
    findings = execute(store, account.app_id, now)["findings"]
    detected = [item for item in findings if item["decision"] == "detected"]
    if len(detected) != 1 or detected[0]["category"] != "latency":
        raise RuntimeError("expected exactly one latency incident")
    before = store.active(account.app_id)
    report = await investigate(store, account.app_id, detected[0]["incident_id"], provider,
                               Limits(max_tokens=6000, max_output=768))
    after = store.active(account.app_id)
    if after != before:
        raise RuntimeError("active configuration changed")
    return {"workload": "synthetic latency telemetry", "provider": report["provider"],
            "model": report["model"], "status": report["status"], "error": report["error"],
            "incident_id": report["incident_id"], "investigation_id": report["investigation_id"],
            "inference_requests": sum(e["event_type"] == "inference_started" for e in report["events"]),
            "reported_input_tokens": report["input_tokens"], "reported_output_tokens": report["output_tokens"],
            "duration_ms": report["duration_ms"], "events": report["events"],
            "evidence": report["evidence"], "proposal": report["proposal"],
            "hypotheses": report["hypotheses"], "detector_finding": detected[0],
            "proposal_validated": report["status"] == "COMPLETED" and report["proposal"] is not None,
            "active_version_before": before.version, "active_version_after": after.version}


def main() -> int:
    load_key(Path(".env"))
    with TemporaryDirectory(prefix="sentinel-groq-") as directory:
        report = asyncio.run(run(Store(Path(directory) / "isolated.sqlite3"), GroqProvider()))
    path = Path("docs/evidence") / f"groq-investigation-{uuid4()}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(report, indent=2)
    key = os.environ["GROQ_API_KEY"]
    if key:
        serialized = serialized.replace(key, "[REDACTED]")
    path.write_text(serialized + "\n", encoding="utf-8")
    print(f"Saved {path} ({report['status']})")
    return 0 if report["status"] == "COMPLETED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
