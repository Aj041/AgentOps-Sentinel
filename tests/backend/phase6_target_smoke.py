"""Controlled API integration against the fetched target adapter and dev fixtures.

Run with the pinned frontend-infra export on PYTHONPATH. No live LLM requests.
The official benchmark harness is independent of this check.
"""
import asyncio
import json
import os
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from sentinel.incidents import record
from sentinel.main import app
from sentinel.models import Event
from sentinel.replay.target import TargetAdapterBridge
from sentinel.remediation.verification import tick
from sentinel.store import Store


async def verify_target(client, base, headers, op, store, app_id, incident, investigation, replay, fixtures):
    from target_app.agent import TargetAgent
    from target_app.app import _StaticBaselineConfigManager
    from target_app.mock_provider import FaultState, MockProvider, VirtualClock
    from client.config_schema import validate_config_payload
    from sentinel.replay.target import answer_hash

    approval = await client.post(base + f"/incidents/{incident}/remediations", headers=op, json={
        "investigation_id": investigation["investigation_id"], "replay_id": replay["replay_id"],
        "decision": "approve", "actor": "controlled-integration-test"})
    approval.raise_for_status()
    remediation = approval.json()
    config = validate_config_payload(store.active(app_id).model_dump())
    clock = VirtualClock()
    agent = TargetAgent(config_manager=_StaticBaselineConfigManager(config), clock=clock,
                        provider=MockProvider(clock=clock, fault_state=FaultState(rate_limit_mode=True), sleep_enabled=False))
    correct = 0
    for fixture in fixtures:
        question = fixture["sanitized_input"]["question"]
        result = agent.ask(question)
        expected = fixture["original_outcome"]
        recorded = fixture["recorded_tool_outputs"][0]["output"]
        if result.fallback_used:
            quality = (expected["expected_doc_id"] in result.sources and
                       answer_hash(result.answer) == answer_hash("Fallback retrieval answer: " + recorded.split("] ", 1)[1]))
        else:
            quality = answer_hash(result.answer) == expected["expected_answer_hash"]
        correct += quality
        provider = config.provider.fallback if result.fallback_used else config.provider.primary
        ok = result.status == "ok"
        event = Event(event_id=str(uuid4()), app_id=app_id, request_id=result.request_id,
                      timestamp=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                      config_version=result.config_version, latency_ms=result.latency_ms,
                      tokens_in=result.tokens_in, tokens_out=result.tokens_out, iterations=result.iterations,
                      cache_hit=result.cache_hit, provider=provider,
                      model={"mock": "mock-v1", "anthropic": "claude-3-5-haiku", "openai": "gpt-4o-mini"}[provider],
                      status="ok" if ok else "error", error_category=None if ok else "rate_limit" if result.status == "rate_limited" else "invalid_output",
                      prompt_hash=answer_hash(question), task_completed=ok, estimated_cost=None, pricing_assumptions=None)
        response = await client.post(base + "/telemetry", headers=headers, json=event.model_dump())
        response.raise_for_status()
        response = await client.post(base + f"/telemetry/{event.event_id}/verification-evidence", headers=headers,
                                     json={"traffic_origin": "demo", "quality_passed": bool(quality)})
        response.raise_for_status()
    remediation_id = remediation["remediation_id"]
    state = tick(store, app_id, remediation_id)
    report = await client.get(base + f"/remediations/{remediation_id}/report", headers=headers)
    report.raise_for_status()
    return {"state": state, "quality_correct": correct, "samples": len(fixtures),
            "active_version": store.active(app_id).version, "report": report.json()}


async def main(path: Path, rate_only: bool = False) -> list[dict]:
    os.environ["SENTINEL_DB_PATH"] = str(path)
    admin = os.environ["SENTINEL_ADMIN_TOKEN"] = secrets.token_urlsafe(32)
    operator = os.environ["SENTINEL_OPERATOR_TOKEN"] = secrets.token_urlsafe(32)
    os.environ["SENTINEL_INVESTIGATOR_PROVIDER"] = "mock"
    store = Store(path)
    catalog = TargetAdapterBridge().catalog
    outcomes = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for name, kind, category in (
            ("latency_cache", "repeated_questions", "latency"),
            ("rejection_unique", "unique_questions", "latency"),
            ("rollback_shift", "repeated_questions", "latency"),
            ("runaway_loop", "loop_cases", "runaway"),
            ("ratelimit_retry", "ratelimit_cases", "rate_limit"),
        ):
            if rate_only and category != "rate_limit":
                continue
            reg = await client.post("/api/v1/apps", headers={"Authorization": "Bearer " + admin}, json={"name": name.replace("_", "-")})
            reg.raise_for_status()
            account = reg.json()
            app_id = account["app_id"]
            base = "/api/v1/apps/" + app_id
            headers = {"Authorization": "Bearer " + account["app_token"]}
            op = {"Authorization": "Bearer " + operator}
            os.environ["SENTINEL_DEMO_APP_IDS"] = app_id
            fixture_ids = [key for key, value in catalog.items() if value["kind"] == kind and value["split"] == "dev"]
            ids = []
            for fixture_id in fixture_ids:
                case_id = str(uuid4())
                response = await client.post(base + "/replay-inputs", headers=headers,
                    json={"app_id": app_id, "replay_case_id": case_id,
                          "input": {"task": "rag", "corpus_version": "sentinel-synthetic-v1", "fixture_id": fixture_id}})
                response.raise_for_status()
                ids.append(case_id)
            # Explicit controlled incident seed. Replay measurements come from the
            # actual target adapter executing every fixture in both contexts.
            event = Event(event_id=str(uuid4()), app_id=app_id, request_id=str(uuid4()),
                          timestamp=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                          config_version=1, latency_ms=250, tokens_in=100, tokens_out=20,
                          iterations=1, cache_hit=False, provider="mock", model="mock-v1",
                          status="ok", error_category=None, prompt_hash="a" * 64,
                          task_completed=True, estimated_cost=None, pricing_assumptions=None)
            store.ingest(event)
            incident, _ = record(store, app_id, category, "1", 1, event.timestamp,
                                 [event.event_id], {}, {}, {}, category)
            inv = await client.post(base + f"/incidents/{incident}/investigations", headers=op)
            inv.raise_for_status()
            investigation = inv.json()
            assert investigation["status"] == "COMPLETED"
            replay = await client.post(base + f"/incidents/{incident}/replays", headers=op,
                json={"investigation_id": investigation["investigation_id"], "input_ids": ids})
            replay.raise_for_status()
            result = replay.json()
            report = result["report"]
            timeline = (await client.get(base + f"/incidents/{incident}/timeline", headers=headers)).json()
            assert any(e["details"].get("investigation_id") == investigation["investigation_id"] for e in timeline)
            outcome = {"scenario": name, "replay_status": result["status"], "error": result["error"],
                       "proposal": investigation["proposal"]["changes"], "active_version": store.active(app_id).version}
            if report:
                assert any(e["details"].get("replay_id") == result["replay_id"] for e in timeline)
                outcome.update(passed=report["passed"], adapter=report["adapter"],
                               baseline=report["baseline_metrics"], candidate=report["candidate_metrics"],
                               quality=report["quality"], gates=report["gates"])
            if rate_only and report and report["passed"]:
                outcome["live_verification"] = await verify_target(client, base, headers, op, store, app_id,
                    incident, investigation, result, [catalog[key] for key in fixture_ids])
            outcomes.append(outcome)
            print(json.dumps(outcome), flush=True)
    return outcomes


if __name__ == "__main__":
    rate_only = "--rate-live" in sys.argv
    with TemporaryDirectory(prefix="sentinel-phase6-") as directory:
        results = asyncio.run(main(Path(directory) / "isolated.sqlite3", rate_only))
    evidence = Path("docs/evidence/phase6-target-rate-live-d40646f.json" if rate_only else "docs/evidence/phase6-target-d40646f.json")
    evidence.write_text(json.dumps({"source_revision": "d40646f", "mode": "mock",
        "scope": "controlled replay API with actual target adapter and dev fixtures; not official benchmark",
        "scenarios": results}, indent=2) + "\n", encoding="utf-8")
