# AgentOps Sentinel — Target Replay Adapter Interface (`v1`)

Owner: **Person 2** (`target_app/replay_adapter.py`), coordinated with **Person 1** (`sentinel/replay/models.py`).

## 1. Compatibility with `sentinel/replay/models.py`

`TargetReplayAdapter` implements Person 1's existing `Adapter` protocol without redesigning it:

- `mode: Literal["mock", "real"] = "mock"`
- `name: str = "target-rag-agent"`
- `version: str = "1"`
- `new_context(self) -> ReplayContext` — creates an isolated, independently reset in-memory context containing a fresh empty `ExactMatchCache` and fresh `VirtualClock` / rate-limit window. Baseline and candidate runs **never** share a context.
- `async def execute(self, case, config, fixtures, context) -> ReplayResult` — executes a single sanitized case in memory using only the supplied `config`, `fixtures`, and `context`.

## 2. Isolation Invariants

During replay execution (`run_case` / `execute` / `run_batch`):
1. **Zero network I/O:** No sockets, HTTP calls, or live LLM provider requests.
2. **Zero filesystem writes:** No SQLite writes, no LKG disk writes, no log file writes.
3. **Zero production state access:** Never reads or mutates the live `TargetAgent` cache, `ConfigManager`, or `TelemetryClient`.
4. **Recorded tool outputs only:** Every tool call is served strictly from `recorded_tool_outputs` for that case. Any unrecorded tool call returns a structured miss (`__tool_miss__:<tool_name>`) and increments `quality_signals.tool_miss_count`.
5. **Honest usage & cost:** `usage_known=True` only when the provider returned explicit token counts (labelled `usage_source="mock_estimate"` for `MockProvider`); otherwise `tokens_in=None`, `tokens_out=None`, `usage_known=False`. `estimated_cost` stays `None` when unknown.

## 3. Proposed Synthetic RAG & Tool Fixture Catalog (for Person 1 Phase 4/6 Review)

Preserves existing arithmetic fixtures (`add`/`subtract`) unchanged. Proposed additive allowlist for `POST /api/v1/apps/{app_id}/replay-inputs`:

- **Pinned synthetic corpus version:** `sentinel-synthetic-v1` (6 documents: `doc_01`–`doc_06` in `target_app/corpus.py`).
- **Allowlisted RAG question IDs & deterministic expected outcomes:**

| `question_id` | `corpus_version` | Question (resolved offline from catalog, never sent raw) | Expected Doc ID | Deterministic `expected_substring` |
| --- | --- | --- | --- | --- |
| `rag_q_01` | `sentinel-synthetic-v1` | Exact-match caching policy | `doc_01` | `Exact-match caching` |
| `rag_q_02` | `sentinel-synthetic-v1` | Runaway agent loop guardrails | `doc_02` | `max_iterations` |
| `rag_q_03` | `sentinel-synthetic-v1` | Provider rate-limit retry & fallback | `doc_03` | `rate_limit` |
| `rag_q_04` | `sentinel-synthetic-v1` | Replay verification sandbox | `doc_04` | `isolated in-memory` |
| `rag_q_05` | `sentinel-synthetic-v1` | Monotonic configuration rollback | `doc_05` | `strictly higher version` |
| `rag_q_06` | `sentinel-synthetic-v1` | Telemetry privacy & redaction | `doc_06` | `SHA-256` |

- **Allowlisted tool IDs & recorded output fixtures:**
  - `search_docs@v1` (fixture IDs `tool_search_doc_01`..`tool_search_doc_06`, bounded `<= 512` bytes each)
  - `lookup_fact@v1` (fixture IDs `tool_fact_corpus_version`, `tool_fact_replay_min_samples`, `<= 128` bytes each)
  - `word_count@v1` (deterministic integer string, `<= 32` bytes)

## 4. `ReplayResult` Contract Fields

| Field | Type | Notes |
| --- | --- | --- |
| `case_id` | `str` | Preserves input case order/identity |
| `status` | `"ok" \| "truncated" \| "rate_limited" \| "timeout" \| "error"` | Never raises on timeout |
| `task_completed` | `bool` | `True` iff `status == "ok"` |
| `latency_ms` | `float` | Measured via injected clock (`clock_type` labelled in `quality_signals`) |
| `tokens_in` / `tokens_out` | `int \| None` | `None` when `usage_known=False` |
| `usage_known` | `bool` | Never fabricated |
| `iterations` | `int` | Rounds executed |
| `cache_hit` | `bool` | Hit against isolated `ReplayContext` cache only |
| `answer_hash` | `str \| None` | SHA-256 hex of normalized answer (or `None` on failure) |
| `quality_passed` | `bool` | Deterministic check against expected outcome + `tool_miss_count == 0` |
| `error_code` | `str \| None` | `"rate_limit"`, `"timeout"`, etc. or `None` |
| `provider` / `model` | `str` | Actual serving pair (`mock` / `mock-v1`, etc.) |
| `estimated_cost` | `float \| None` | `None` when unknown |
| `quality_signals` | `dict[str, Any]` | `tool_miss_count`, `truncated`, `retries_used`, `fallback_used`, `clock_type`, `usage_source` |
