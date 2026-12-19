# Submission results and evidence

Status recorded December 19, 2026. Backend revision `5890d7f` contains Phase 6A integration. The controlled target execution used the locally available `frontend-infra` revision `d40646f`. Person 2 is resolving outstanding integration and deployment issues.

## 1. Backend verification

The recorded Phase 6A runs and a fresh offline submission verification on December 19 produced the following results.

| Command | Recorded result |
| --- | --- |
| `.venv\Scripts\python.exe -m pytest -q` (submission verification) | 141 passed in 81.33 seconds |
| `.venv\Scripts\python.exe -m pytest -q` (Phase 6A initial regression) | 139 passed in 668.93 seconds |
| `.venv\Scripts\python.exe -m pytest -q tests/backend/test_target_replay_contract.py` | 2 passed in 3.65 seconds |
| `.venv\Scripts\python.exe -m pip check` | No broken requirements found |
| `git diff --check` | Exit 0; normal Windows line-ending warnings |

The latest complete backend suite contains 141 passing tests. The two earlier Phase 6A runs independently covered the same combined count. Tests cover scoped credentials, strict schema validation, historical configuration, incident migration and deduplication, detector boundaries, investigation deadlines/ownership/budgets, proposal evidence, replay gates, approval, automatic rollback and catalog validation. The captured timings reflect that local test environment. Frontend, CI and remote deployment test status require separate final verification.

## 2. Genuine Groq investigator evidence

All four archived live investigations used the actual Groq API, `qwen/qwen3.8-27b`, and synthetic latency telemetry (20 observed requests, synthetic p95 100 to 250 ms). No active configuration was changed.

| Evidence | Requests | Reported input + output | Result |
| --- | ---: | ---: | --- |
| [Initial HTTP failure](evidence/groq-investigation-a13fb0a5-6801-41e0-9f6a-1a1a8227757b.json) | 1 | Unknown | HTTPStatusError; original status unavailable. Historic zero fields do not establish consumption. |
| [Model-directed parallel selection](evidence/groq-investigation-0047b527-531c-4115-89e8-b6e6141e0a6a.json) | 1 | 2,416 + 29 = 2,445 | `query_metrics` and `get_traces` both completed, then `token_budget` stopped execution. Duration 1,461.72 ms. |
| [Sanitized diagnostic record](evidence/groq-investigation-b5fe6a32-6b2e-40f3-9166-e7d5b27ccd67.json) | 1 | Unknown | HTTP 400 `tool_use_failed`; no validated proposal. |
| [Latest bounded native tool execution](evidence/groq-investigation-f5ef6e63-7ad3-458a-8f39-47847f7aece4.json) | 3 | 4,898 + 114 = 5,012 | `query_metrics`, `get_traces`, `search_runbooks` twice; all completed. `call_budget` stopped execution. Duration 2,476.85 ms. |

The latest run stayed below 6,000 provider-reported tokens and the three-request limit. It demonstrates genuine model-selected tool execution and the stop condition, with four successful tool executions. None of the archived live investigations produced a validated proposal. The real-provider end-to-end proposal path remains unverified; the mock path demonstrates downstream replay and remediation behavior separately. No claim of real-provider benchmark speed, cost or production reliability follows from these runs.

## 3. Controlled target replay results (mock provider)

Evidence: [five-scenario replay API integration](evidence/phase6-target-d40646f.json). Each row used 60 development cases in each of the isolated baseline and candidate contexts, the real target adapter with simulated providers, mock token estimates and a virtual clock. These are executed synthetic workloads with pinned fixtures, distinct from the official benchmark harness and real production traffic. The incident setup in this smoke test is a controlled seed. The script does not measure detector accuracy across all five workloads.

| Scenario | Expected result | Recorded measurements | Acceptance |
| --- | --- | --- | --- |
| `latency_cache` | Pass replay, approve and verify | p95 176.469 → 97.448 ms (44.8% reduction); cache hit rate 0 → 93.33%; correctness 43/60 both | Failed quality gate; blocked deployment |
| `rejection_unique` | Reject ineffective cache | p95 193.668 → 193.668 ms; cache hits 0%; correctness 60/60 both | Expected rejection achieved (replay verdict false) |
| `rollback_shift` | Pass replay, apply, then roll back on shifted traffic | Same repeated-query replay, correctness 43/60 | Blocked before approval; planned shift unverified |
| `runaway_loop` | Reduce tokens/completed while retaining correctness | Total mock tokens 14,987 → 8,549; zero completions both; tokens/completed undefined | Failed correctness and token-reduction gates |
| `ratelimit_retry` | Raise success to ≥98% and improve baseline | 1/60 → 60/60 successes (1.67% → 100%); candidate correctness 60/60 | Replay passed; subsequent live verification failed (below) |

The latency reduction and cache hits are virtual-clock measurements; they do not establish production latency. The raw runaway token decrease is a failed candidate outcome, since neither workload completed tasks. Mock provider labels, including `anthropic` fallback, represent simulated behavior.

The available frontend revision includes synthetic fixtures and integrity manifest, but lacks the final `bench/thresholds.yaml` and full five-scenario runner. Person 2's earlier benchmark reports are not substituted for the captured integrated results. The final official harness, thresholds and held-out verification are pending. Development cases are used during tuning; reserve held-out cases for final independent verification and report the sample-size policy explicitly.

## 4. Post-approval controlled target verification

Evidence: [rate-limit live verification and rollback](evidence/phase6-target-rate-live-d40646f.json). The standalone smoke test used an isolated demo database, actual local `TargetAgent`, a simulated rate-limit provider, explicit configuration snapshot adoption and virtual-clock execution. An authorized test operator approved the passing replay. The target executed 60 requests and submitted demo-labelled evidence.

| Measurement | Result |
| --- | --- |
| Success | 60/60 (100%) |
| Exact pinned output quality | 33/60 (55%) |
| Remediation state | `FAILED` |
| Applied version | 2, from version 1 |
| Restored version | 3 |
| Rollback reason | `safety_violation` |
| Rollback adoption | Unobserved (`null`) |

A follow-up diagnostic established that all 27 mismatched fallback outputs retrieved the expected top document but returned a different snippet from the pinned recorded output. Replay and live fallback construction must agree. The failed gate restored the prior configuration as a new version, demonstrating the rollback safeguard under controlled conditions. Configuration-client polling and subsequent rollback adoption require separate integrated evidence.

## 5. Development and delivery toolchain

| Tool | Project use and evidence |
| --- | --- |
| **Infriqa** | Architecture planning and managed deployment preflight. Person 2's recorded preflight on `frontend-infra` at `d40646f` (`docs/evidence/infriqa_preflight.md`) documents Architecture Revision 1, preview and infrastructure validation failures, and a proposed simplified FastAPI Revision 2. Local reference command `git show d40646f:docs/evidence/infriqa_preflight.md`. |
| **VS Code** | Local Python/React development workspace, terminal and environment configuration. `.vscode/settings.json` configures Python terminal env-file support. Use sanitized editor footage to demonstrate the implementation; no editor activity time metric is recorded. |
| **Codex** | Assisted incremental implementation, repository and contract inspection, targeted debugging, regression verification, evidence interpretation and submission documentation. Human operators control remediation and repository integration; no claim of autonomous deployment. |
| **GitHub** | Source history, reviewed backend/frontend-infra branch integration workflow and configured backend CI. `.github/workflows/ci.yml` installs dependencies, runs pip check and pytest on pushes and pull requests. Last recorded backend commit `5890d7f`; fetched frontend commit `d40646f`. Final CI run status and merged release revision remain pending. |

### Infriqa preflight status

The existing evidence is dated December 17, 2026, 22:57 IST. Revision 1 reported failed infrastructure preparation and Terraform validation, no deploy run, and a preview HTTP 200 with content-length 0. Correct FastAPI `/` and `/health` payloads were absent. The record reports local Docker Compose persistence verification by Person 2; no fresh container run or cloud persistence verification was performed for this documentation.

| Deployment acceptance | Status |
| --- | --- |
| Design and preflight evidence | Recorded, Revision 1 |
| Simplified revision/build and reachable app URL | Pending / last preflight blocked |
| Readiness, secrets, persistent storage, restart recovery | Unverified on Infriqa |
| Dashboard access and integrated target | Pending |
| Runtime logs/metrics and outbound LLM access | Unverified on Infriqa |
| Complete hosted operator workflow | Pending |

Person 2 must attach updated sanitized Infriqa evidence, including successful health/ready responses and deployment details if achieved. If an alternate deployment is used, verify event eligibility and document precisely which platform performed each stage. No new network or provider requests were made to prepare this documentation.

## 6. Remaining limitations and release gates

- Genuine Groq proposal generation remains incomplete within the bounded calls; a new standalone live request is outside this documentation task.
- Target retrieval, runaway completion and fallback answer equivalence require Person 2 fixes. Re-run all five scenarios without weakening gates and record actual verdicts.
- Dashboard must consume nested replay reports and timeline discovery references, use atomic approval, distinguish fixture data, and avoid unsupported manual rollback or separate apply actions.
- Complete official benchmark harness/thresholds, held-out verification and integrated frontend test/build evidence are pending.
- Operational limits include best-effort deadlines, single SQLite deployment, shared cross-app operator credential, app-reported quality/origin, and monitor dependence on available backend/database.
- Deployment, secure secret injection, persistent storage, observed version adoption and retained runtime logs require verification.

See [handoff checklist](SUBMISSION_CHECKLIST.md) for completion items.
