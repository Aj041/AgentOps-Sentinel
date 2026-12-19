"""Backend bridge to Person 2's versioned, offline target adapter."""
import hashlib
import json
from pathlib import Path

from sentinel.models import RagInput, Settings
from sentinel.store import Conflict
from .models import TargetResult


FILES = ("repeated_questions", "unique_questions", "loop_cases", "ratelimit_cases")


def answer_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.strip().lower().split()).encode()).hexdigest()


class TargetAdapterBridge:
    mode, name, version = "mock", "target-rag-agent", "1"

    def __init__(self):
        from target_app import replay_adapter, mock_provider
        from client.config_schema import validate_config_payload
        self.target = replay_adapter
        self.providers = mock_provider
        self.validate_config = validate_config_payload
        if (replay_adapter.TargetReplayAdapter.mode, replay_adapter.TargetReplayAdapter.version) != ("mock", "1"):
            raise ValueError("unsupported target adapter")
        root = Path(replay_adapter.__file__).resolve().parent.parent / "bench" / "fixtures"
        manifest = json.loads((root / "MANIFEST.json").read_text(encoding="utf-8"))
        if manifest["corpus_version"] != "sentinel-synthetic-v1" or manifest["data_source"] != "mock":
            raise ValueError("invalid catalog")
        self.catalog = {}
        for kind in FILES:
            for suffix in ("", "_HELD_OUT"):
                filename = kind + suffix + ".json"
                raw = (root / filename).read_bytes().replace(b"\r\n", b"\n")
                if hashlib.sha256(raw).hexdigest() != manifest["files"][filename]["sha256"]:
                    raise ValueError("catalog checksum mismatch")
                for item in json.loads(raw)["cases"]:
                    if item["case_id"] in self.catalog or item["kind"] != kind:
                        raise ValueError("invalid catalog identity")
                    self.catalog[item["case_id"]] = item

    def fixture(self, case: RagInput) -> dict:
        item = self.catalog.get(case.fixture_id)
        if not item:
            raise Conflict("unknown_replay_fixture")
        captured = item["sanitized_input"]
        records = item["recorded_tool_outputs"]
        if (captured["corpus_version"] != case.corpus_version or
                not 1 <= len(captured["question"]) <= 512 or len(records) != 1):
            raise Conflict("invalid_replay_fixture")
        record = records[0]
        if (record["tool"] != "search_docs" or not 1 <= len(record["output"].encode()) <= 512
                or record["arguments"] != {"query": captured["question"][:120]}):
            raise Conflict("invalid_replay_fixture")
        outcome = item["original_outcome"]
        if (not outcome["expected_doc_id"] or f'[{outcome["expected_doc_id"]}]' not in record["output"]
                or answer_hash("Answer based on retrieved evidence: " + record["output"]) != outcome["expected_answer_hash"]):
            raise Conflict("invalid_replay_fixture")
        return item

    def new_context(self):
        providers = {}
        def factory(context, fault_state):
            key = (fault_state.loop_mode, fault_state.rate_limit_mode)
            if key not in providers:
                providers[key] = self.providers.MockProvider(fault_state=fault_state, clock=context.clock,
                                                              sleep_enabled=False)
            return providers[key]
        adapter = self.target.TargetReplayAdapter(use_virtual_clock=True, provider_factory=factory)
        return adapter, adapter.new_context()

    async def execute(self, case: RagInput, config: Settings, fixtures: dict, context) -> TargetResult:
        item = self.fixture(case)
        captured, outcome = item["sanitized_input"], item["original_outcome"]
        records = item["recorded_tool_outputs"]
        # Both executions use identical faults, fixture data and independent clocks.
        fault = self.providers.FaultState(loop_mode=item["kind"] == "loop_cases",
                                          rate_limit_mode=item["kind"] == "ratelimit_cases")
        runtime = self.validate_config({"version": 1, "parent_version": None, "applied_by": "bootstrap",
                                        **config.model_dump()})
        target_case = self.target.ReplayCase(case_id=case.fixture_id, question=captured["question"],
                                            recorded_tool_outputs=tuple(records),
                                            expected_substring=f'[{outcome["expected_doc_id"]}]')
        adapter, state = context
        result = await adapter.execute(target_case, runtime, {"fault_state": fault}, state)
        if not result.usage_known or result.tokens_in is None or result.tokens_out is None:
            raise ValueError("target usage unavailable")
        expected = (answer_hash("Fallback retrieval answer: " + records[0]["output"])
                    if result.fallback_used else outcome["expected_answer_hash"])
        signals = result.quality_signals
        correct = (result.quality_passed and result.answer_hash == expected and
                   signals["tool_miss_count"] == 0)
        ok = result.status == "ok" and result.task_completed
        error = None if ok else {"rate_limited": "rate_limit", "timeout": "timeout",
                                 "truncated": "invalid_output"}.get(result.status, "provider_error")
        return TargetResult(output=None, task_completed=bool(ok), latency_ms=result.latency_ms,
                            tokens_in=result.tokens_in, tokens_out=result.tokens_out,
                            iterations=result.iterations, cache_hit=result.cache_hit,
                            provider=result.provider, model=result.model,
                            status="ok" if ok else "error", error_category=error,
                            estimated_cost=result.estimated_cost,
                            # Total retries bounds the maximum within any one iteration.
                            attempts=1 + signals["retries_used"], total_attempts=result.attempts,
                            fallback_used=result.fallback_used, answer_hash=result.answer_hash,
                            quality_passed=bool(correct), usage_source=signals["usage_source"],
                            clock_type=signals["clock_type"])
