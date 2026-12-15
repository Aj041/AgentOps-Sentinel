"""Bounded application telemetry evaluation."""
import logging
from datetime import UTC, datetime, timedelta
from time import perf_counter
from uuid import uuid4

from sentinel.incidents import record
from sentinel.models import Config, Event
from sentinel.store import Store
from .engine import DetectorSettings, latency, rate_limits, runaway
from .metrics import aggregate

logger = logging.getLogger("sentinel")


def windows(store: Store, app_id: str, now: datetime, settings: DetectorSettings):
    if now.tzinfo is None or now.utcoffset() != timedelta(0):
        raise ValueError("UTC clock required")
    end = now.isoformat(timespec="microseconds")
    middle = (now - timedelta(seconds=settings.observation_seconds)).isoformat(timespec="microseconds")
    start = (now - timedelta(seconds=settings.observation_seconds + settings.baseline_seconds)).isoformat(timespec="microseconds")
    with store.connect() as db:
        rows = db.execute("""SELECT timestamp,payload FROM telemetry WHERE app_id=?
                             AND timestamp>=? AND timestamp<=?
                             ORDER BY timestamp DESC,event_id DESC LIMIT ?""",
                          (app_id, start, end, settings.max_events + 1)).fetchall()
        if len(rows) > settings.max_events:
            raise ValueError("telemetry_window_limit")
        versions = {row[0]: Config.model_validate_json(row[1]) for row in db.execute(
            "SELECT version,payload FROM config_versions WHERE app_id=?", (app_id,))}
    recent = [Event.model_validate_json(payload) for timestamp, payload in rows if timestamp >= middle]
    baseline = [Event.model_validate_json(payload) for timestamp, payload in rows if timestamp < middle]
    return baseline, recent, versions


def execute(store: Store, app_id: str, now: datetime | None = None,
            settings: DetectorSettings | None = None) -> dict:
    now = now or datetime.now(UTC)
    settings = settings or DetectorSettings()
    execution_id = str(uuid4())
    started = perf_counter()
    try:
        baseline, recent, configs = windows(store, app_id, now, settings)
        findings = []
        by_version = sorted({e.config_version for e in recent})
        if not by_version:
            findings.append({"category": "latency", "decision": "insufficient_data", "samples": 0})
        for version in by_version:
            result = latency([e for e in baseline if e.config_version == version],
                             [e for e in recent if e.config_version == version], settings)
            findings.append({"category": "latency", "config_version": version, **result})
        loops = runaway(recent, configs, settings)
        findings.extend({"category": "runaway", "decision": "detected",
                         "samples": sum(e.config_version == x["config_version"] for e in recent),
                         **x} for x in loops)
        if not loops:
            findings.append({"category": "runaway", "decision": "healthy" if recent else "insufficient_data",
                             "samples": len(recent)})
        rates = rate_limits(recent, settings)
        findings.extend({"category": "rate_limit", **x} for x in rates)
        if not rates:
            findings.append({"category": "rate_limit", "decision": "insufficient_data", "samples": 0})
        timestamp = now.isoformat().replace("+00:00", "Z")
        for item in findings:
            if item["decision"] == "detected":
                ids = item["event_ids"]
                affected = [e for e in recent if e.event_id in ids]
                version = item.get("config_version", max(e.config_version for e in affected))
                context = item.get("provider", str(version))
                incident_id, action = record(store, app_id, item["category"], context, version,
                    timestamp, ids, {k: v for k, v in item.items() if k.startswith("baseline_")},
                    {k: v for k, v in item.items() if k != "event_ids"},
                    settings.model_dump(), f"{item['category']} detected")
                item.update(incident_id=incident_id, incident_action=action)
            logger.info("detector_result", extra={"fields": {
                "execution_id": execution_id, "app_id": app_id, "category": item["category"],
                "samples": item.get("samples", 0), "decision": item["decision"],
                "incident_action": item.get("incident_action"),
                "duration_ms": round((perf_counter() - started) * 1000, 2)}})
        return {"execution_id": execution_id, "evaluated_at": timestamp, "findings": findings}
    except Exception:
        logger.error("detector_failed", extra={"fields": {"execution_id": execution_id,
            "app_id": app_id, "duration_ms": round((perf_counter() - started) * 1000, 2)}})
        raise
