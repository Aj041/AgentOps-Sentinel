"""Execute an isolated replay and persist a verification decision."""
import asyncio
import hashlib
import json
import platform
from time import monotonic

from sentinel.store import Conflict, Store, investigation_deadline
from . import repository
from .models import Adapter, Policy, Result, TargetResult
from sentinel.models import RagInput
from .verification import verify


async def execute(store: Store, app_id: str, incident_id: str, investigation_id: str,
                  input_ids: list[str], adapter: Adapter, policy: Policy | None = None) -> dict:
    policy = policy or Policy()
    if adapter.mode not in ("mock", "real"):
        raise ValueError("invalid_adapter_mode")
    started = monotonic()
    deadline = started + policy.deadline_s
    token = investigation_deadline.set(deadline)
    try:
        try:
            replay_id, owner, baseline, candidate, cases = repository.start(
                store, app_id, incident_id, investigation_id, input_ids, policy, adapter.mode,
                {"adapter": adapter.name, "adapter_version": adapter.version, "mode": adapter.mode})
        except Conflict as exc:
            if str(exc) == "stale_proposal":
                from sentinel.incidents import transition
                from .repository import now
                transition(store, app_id, incident_id, "REVIEW_REQUIRED", now())
            raise
        error = None
        report = None
        try:
            def digest(value):
                encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
                return hashlib.sha256(encoded).hexdigest()
            reproducibility = {
                "workload_sha256": digest([case.model_dump() for case in cases]),
                "baseline_settings_sha256": digest(baseline.model_dump()),
                "candidate_settings_sha256": digest(candidate.model_dump()),
                "policy_sha256": digest(policy.model_dump()),
                "python_version": platform.python_version(),
            }
            repository.event(store, app_id, replay_id, owner, "reproducibility", reproducibility)
            with store.connect() as db:
                category = db.execute("SELECT category FROM incidents WHERE app_id=? AND incident_id=?",
                                      (app_id, incident_id)).fetchone()[0]
            contexts = (adapter.new_context(), adapter.new_context())
            if contexts[0] is contexts[1]:
                raise ValueError("shared_execution_context")
            runs = []
            for label, config, context in zip(("baseline", "candidate"), (baseline, candidate), contexts):
                results = []
                for case in cases:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError("replay_deadline")
                    result = await asyncio.wait_for(adapter.execute(case, config, {}, context), timeout=remaining)
                    result_type = TargetResult if isinstance(case, RagInput) else Result
                    results.append(result_type.model_validate(result.model_dump()))
                    if monotonic() >= deadline:
                        raise TimeoutError("replay_deadline")
                runs.append(results)
                repository.event(store, app_id, replay_id, owner, label + "_completed", {"samples": len(results)})
            report = verify(category, runs[0], runs[1], cases, baseline, candidate, policy)
            report["execution_mode"] = adapter.mode
            report["adapter"] = {"name": adapter.name, "version": adapter.version}
            report["reproducibility"] = reproducibility
            report["label"] = "simulated workload" if adapter.mode == "mock" else "adapter execution"
            report["results"] = [{"replay_case_id": case_id, "baseline": a.model_dump(),
                                  "candidate": b.model_dump()}
                                 for case_id, a, b in zip(input_ids, runs[0], runs[1])]
            repository.event(store, app_id, replay_id, owner, "quality_evaluated", report["quality"])
            repository.event(store, app_id, replay_id, owner, "policy_evaluated", {"gates": report["gates"]})
            if len(cases) < policy.min_samples:
                error = "insufficient_evidence"
            if monotonic() >= deadline:
                raise TimeoutError("replay_deadline")
        except Exception as exc:
            error = "timeout" if isinstance(exc, TimeoutError) else "execution_failed"
            report = None
        cleanup = investigation_deadline.set(monotonic() + 3.0)
        try:
            try:
                repository.finish(store, app_id, replay_id, owner, report,
                                  round((monotonic() - started) * 1000, 2), error)
            except Conflict as exc:
                if str(exc) != "replay_not_available":
                    raise
                repository.recover(store, app_id)
        finally:
            investigation_deadline.reset(cleanup)
        # Report retrieval follows cleanup and uses the store's normal bounded lock timeout.
        read_token = investigation_deadline.set(None)
        try:
            return repository.get(store, app_id, replay_id)
        finally:
            investigation_deadline.reset(read_token)
    finally:
        investigation_deadline.reset(token)
