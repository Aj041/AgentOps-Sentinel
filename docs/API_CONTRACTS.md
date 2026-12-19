# AgentOps Sentinel HTTP API v1

[Machine-readable examples](api_examples.json) give complete JSON bodies keyed by the names below. Replace example UUIDs and the token placeholder with actual values. Use JSON with Content-Type application/json for POST. All object fields are required unless marked optional. Unknown body fields and string coercion of numbers or booleans are rejected. Use canonical lowercase UUIDv4 strings for all IDs. Generate fresh IDs locally except app_id, which the server assigns.

Use HTTPS outside local development. Send exactly one Authorization header with Bearer followed by a space and the token. Only the operator holds SENTINEL_ADMIN_TOKEN (generate at least 32 random bytes, encode as URL-safe base64 without padding, 43-128 URL-safe characters). Register once and securely transfer the returned app_token to that app only. The token grants read and ingest access only for its app. It cannot register applications. Admin credentials do not grant data access. Do not put credentials in URLs, telemetry or Git.

## Routes

For app routes substitute `A = /api/v1/apps/{app_id}`. GET takes no body.

| Method and path | Bearer | Request fixture | Success status and response fixture |
| --- | --- | --- | --- |
| GET / | public | - | 200 `{"service":"AgentOps Sentinel"}` |
| GET /health or /api/v1/health | public | - | 200 health |
| GET /api/v1/ready | public | - | 200 ready if SQLite schema is readable and auth configured |
| POST /api/v1/apps | admin | register | 201 registered |
| GET A/config | app | - | 200 active |
| GET A/config/history | app | - | 200 history, all versions oldest first |
| POST A/replay-inputs | app | replay | 201 replay_created |
| POST A/telemetry | app | event | 201 event_created |
| GET A/telemetry | app | - | 200 events, newest timestamp first, descending event_id on ties |

Telemetry GET accepts integer limit (1-200, default 100) and offset (0-1000000, default 0). Empty collections return []. Registration names match `^[a-z][a-z0-9-]{0,47}$` and are unique. The token is returned only at creation. Registration retries with the same name never issue another token. GET is safe to retry. POST writes are deduplicated per app by event_id or replay_case_id. Valid retries return 409 even for identical bodies and never overwrite existing data. Telemetry references are checked before duplicate detection. The error fixture shows duplicate_event. A request_id may span multiple events.

## Configuration

The active fixture is the default. Versions are integers from 1 through 9223372036854775807 scoped to an app, starting at 1 with null parent_version. Each update creates version N+1 with parent_version N and atomically switches the active pointer only if N is still active. Restoring older settings creates another version. There is no public write route.

- cache.enabled is boolean, mode is exact, ttl_s is 1-86400 seconds.
- agent.max_iterations is 1-10, token_budget is 1-32768.
- retry.max_attempts is 1-3 including the initial attempt, backoff_ms is 0-5000.
- provider.primary is mock, openai or anthropic. fallback is null or a different member of that set.
- applied_by is bootstrap, operator or rollback. All limits above are integers.

## Events and replay inputs

- app_id must match the path. config_version references any existing version for that app. timestamp is a real UTC instant in YYYY-MM-DDTHH:MM:SS[.ffffff]Z format (1-6 fractional digits). GET normalizes fractions to six digits when nonzero.
- latency_ms is a finite number in [0,86400000]. tokens_in and tokens_out are integers in [0,10000000], iterations in [0,10000]. cache_hit and task_completed are booleans.
- Allowed provider/model pairs are mock/mock-v1, openai/gpt-4o-mini and anthropic/claude-3-5-haiku. status is ok with null error_category or error with timeout, rate_limit, provider_error, invalid_output or internal. Errors require task_completed false.
- prompt_hash is 64 lowercase hexadecimal SHA-256 digest characters. Hash before sending. Never send raw prompts, credentials, headers or free-form errors.
- estimated_cost is a finite USD amount in [0,1000000]. Use null for unknown. pricing_assumptions must also be null for unknown cost. For known cost including zero supply both, for example `{"estimated_cost":0.00009,"pricing_assumptions":{"input_usd_per_million":0.5,"output_usd_per_million":2}}`. Rates are finite numbers in [0,1000000]. The client supplies the estimate and rates.
- replay_case_id is optional and nullable. If set, store the replay fixture first. Synthetic arithmetic tasks add or subtract with integer left and right in [-1000,1000] remain supported. The additive RAG input accepts only a trusted corpus version and fixture UUID. Raw text and arbitrary metadata are rejected. Omitted replay_case_id reads back as null.

## Failures

Errors use `{"detail":"code"}`. Validation errors omit input values. For application/json with valid authentication, JSON syntax errors, invalid bodies, malformed path IDs or out-of-range pagination return 422 invalid_request. Undecodable request bytes can produce HTTP 400 before validation. Body parsing may fail before authentication. Missing, malformed or incorrect credentials (including a token used against another app or unknown app) return 401 unauthorized. Mismatched body app_id returns 403 app_mismatch. Conflicts return 409 with duplicate_app, duplicate_event, duplicate_replay, unknown_config or unknown_replay. Unavailable SQLite returns 503 database_unavailable. Missing or invalid bootstrap configuration returns 503 auth_unavailable on protected routes and readiness. Liveness stays public.

## Backend setup and coordination

Set SENTINEL_DB_PATH to a writable SQLite file (default sentinel.sqlite3 in the working directory). Provision a writable persistent directory for the container user. The schema initializes on first database use. Set SENTINEL_ADMIN_TOKEN in the process environment from a secret manager. Local PowerShell example for an ephemeral development session:

```powershell
$env:SENTINEL_ADMIN_TOKEN = .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
.\.venv\Scripts\python.exe -m uvicorn sentinel.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Coordinate any incompatible change before implementation. Review fixture and contract updates with both owners.

## Phase 2A incident API

These routes use the same application bearer token and A prefix. Examples named incident, incident_list, incident_timeline, detector_execution and metrics in api_examples.json are synthetic, illustrative payloads.

| Method and path | Result |
| --- | --- |
| GET A/incidents | 200 incident list |
| GET A/incidents/{incident_id} | 200 incident, or 404 incident_not_found |
| GET A/incidents/{incident_id}/timeline | 200 timeline, or 404 incident_not_found |
| GET A/metrics | 200 metrics for the most recent observation window |
| POST A/detectors/run | 200 execution summary, no body |

Incident listing accepts category (latency, runaway, rate_limit), severity (warning), state and limit and offset. Timeline accepts limit and offset. Pagination limits match telemetry. Invalid filters return 422. A missing or cross-app incident returns 404. Runs and metrics return 409 telemetry_window_limit if the combined window exceeds the bound. A trusted periodic caller may invoke the run endpoint with its application token.

Defaults use a 3600-second healthy baseline preceding a 300-second observation window, at most 10000 events, 20 samples per latency window, p95 at least 50% above baseline and two elevated events. Percentiles use nearest rank. Rate limiting requires 10 provider events and at least 20% rate_limit errors. Direct iteration and token violations use each event's historical configuration. Three incomplete or failed events consuming at least 80% of their token budget or three incomplete events reaching the iteration limit also trigger runaway detection. Successfully completed high-token requests alone do not trigger that rule. Settings are injectable in the backend. These starting values are not measured results. Unknown aggregate cost remains null if any request has unknown cost.

Incidents group by app, category and configuration version, except rate-limit incidents group by app and provider. Occurrence count counts distinct supporting telemetry events. Repeated runs with unchanged evidence do not increase it. The current phase exposes no state mutation route.

Person 2 must configure durable collection and retention of structured application stdout for detector execution evidence in deployment. The application itself does not persist detector execution logs.

## Phase 3A investigations

Groq context compaction uses incident-local evidence aliases such as e1, translated server-side to immutable event UUIDs before the existing proposal and hypothesis validation. The initial context carries the incident category, affected and active versions, active settings and evidence aliases. The query_metrics tool supplies aggregate evidence. The get_traces tool exposes up to three distinct representative traces from its bounded sample. Previously completed parameterless reads are removed from subsequent tool definitions. After a proposal passes validation the final request receives the actual proposal and compact tool evidence as a fresh summary context with no tools. Groq output caps are 768 tokens on the first request and 512 on subsequent requests, further reduced by remaining allowance. If the middle request still needs a proposal, 1200 tokens are reserved for a final summary. The final estimate is checked again before that request. Blocked requests record estimated input, remaining allowance, minimum required tokens and the final reserve in inference_budget_blocked events. The 6000-token target and original argument validators remain in force. Estimates and simulated regression usage are not provider measurements.

Groq requests use `max_completion_tokens` for the existing bounded output allowance. HTTP failures include structured diagnostics in the inference_failed event: http_status, provider_error_code, provider_error_type, error_description, request_id, model and duration_ms. Error codes and types are retained only when recognized. The description is a controlled summary and opaque request IDs must match an accepted format. Raw provider messages, failed generations, headers and request payloads are discarded. An inference attempt without a corresponding reported usage event makes the investigation input_tokens and output_tokens totals null, including in the live smoke evidence. Known usage from earlier completed attempts remains in the individual events. This also applies when reading earlier investigation records that contain an unmatched inference_started event.

The investigator also supports Groq through `SENTINEL_INVESTIGATOR_PROVIDER=groq` and `GROQ_API_KEY` in the server process environment. It uses the fixed model `qwen/qwen3.8-27b` and HTTPS endpoint `https://api.groq.com/openai/v1/chat/completions`. Native parallel function calls are handled sequentially within the existing validated tool loop. Groq investigations cap the token target at 6000, with compact JSON and a heuristic input estimate of half the serialized UTF-8 bytes (rounded up) plus 256 framing tokens. Actual reported usage is checked after every response. The estimate may differ from actual provider tokenization, and failed requests may have unknown usage. An over-budget response stops the investigation. Groq keeps the three-request, six-tool and 90-second best-effort limits. HTTP 429, authentication errors and invalid responses terminate without retries or model switching.

To run exactly one controlled live investigation from the repository root, use `.\.venv\Scripts\python.exe -m sentinel.orchestrator.live_smoke`. This explicitly makes real inference requests using a process environment key or GROQ_API_KEY from the ignored local .env file. It creates an isolated temporary SQLite database, seeds synthetic latency telemetry, runs the detector and investigator, and saves a sanitized JSON report in docs/evidence/. No proposal is applied. The script exits nonzero if investigation fails. Results are live investigator usage over synthetic telemetry, and do not establish target application performance.

POST A/incidents/{incident_id}/investigations starts a synchronous investigation and returns 201 with an investigation report, including FAILED status if the investigation fails. Only a distinct operator bearer credential can trigger it. Set SENTINEL_OPERATOR_TOKEN to a separately generated 43-128 character URL-safe token from a secret manager. This operator credential authorizes investigation initiation across registered applications. Application telemetry tokens and the admin bootstrap token cannot trigger investigations. A missing or invalid operator setting returns 503 operator_auth_unavailable. An incident outside DETECTED returns 409 investigation_not_available.

The application bearer token can read GET A/investigations/{investigation_id}, GET A/investigations/{investigation_id}/report and GET A/investigations/{investigation_id}/proposal. Unknown or cross-app IDs return 404 investigation_not_found. A missing proposal returns 404 proposal_not_found. Synthetic examples are investigation_status, investigation_report and investigation_proposal in api_examples.json.

SENTINEL_INVESTIGATOR_PROVIDER defaults to mock, a deterministic demo provider whose results are simulated. Setting it to openai selects gpt-4o-mini at a fixed HTTPS endpoint and requires OPENAI_API_KEY from a secret manager. The operator-triggered request can then transmit sanitized incident evidence and tool output to that provider. No provider fallback or retries are performed. Person 2 must package the nested sentinel/orchestrator and sentinel/runbooks directories when updating deployment infrastructure. Mock results are never real-provider results.

Investigations allow at most three inference requests, including failures, six tool calls, 12000 total reported input and output tokens and a 90-second execution deadline. Before each call the serialized UTF-8 byte count estimates input tokens, and the output limit is reduced to the remaining budget. The byte count is not a provider tokenizer or a guarantee of actual usage. Provider framing and tokenization can differ. Missing usage causes the investigation to fail closed, with a usage_unavailable event. Reported totals are null when any started inference lacks reported usage; per-attempt events retain known counts. Mock usage is simulated, not actual provider usage. Tool results and serialized conversation size are bounded.

The execution deadline uses a monotonic clock. Provider timeouts and SQLite lock waits are limited by the remaining budget. Synchronous filesystem operations, SQLite calls and cleanup can still overrun it, so this is not a guaranteed hard real-time deadline. Cleanup has a separate short bounded attempt. A SQLite v4 migration stores an execution owner and wall-clock expiry. Before investigation starts or reports are read, expired RUNNING investigations are atomically marked FAILED, a recovery event is stored, and an INVESTIGATING incident is moved to REVIEW_REQUIRED. Expired or recovered owners cannot append events or finish. Recovery depends on a later relevant operation and a reasonably synchronized system wall clock. A process crash may leave a RUNNING record until its expiry and the next recovery check.

Investigation reports contain hypotheses and proposed settings only. No configuration is applied. A proposal requires isolated replay and human approval in later phases.

## Phase 4A replay verification

POST A/incidents/{incident_id}/replays uses the privileged operator bearer token. The JSON body contains investigation_id and an ordered input_ids array of 1-200 app-scoped replay case UUIDs. Repeated case IDs intentionally repeat a workload. A completed investigation with a proposal, a PROPOSED incident, and an unchanged active configuration version are required. Successful execution returns 201 with a replay record, including FAILED status for an execution failure or insufficient evidence. Concurrent execution for an incident returns 409 replay_running. Stale proposals return 409 stale_proposal and require review.

The application bearer token reads GET A/replays/{replay_id}, /report, /metrics and /decision. Missing or cross-app IDs return 404 replay_not_found. Metrics and decision return 404 replay_report_unavailable before a report exists. Complete synthetic examples are replay_request, replay_status_example and replay_report_example in api_examples.json.

Policy version 1 uses a minimum 50-case workload and maximum 200 cases. Smaller minimums are available only through the injected Python policy for labelled tests. Latency needs p95 improvement of at least 30% and, for a cache intervention, 40% cache hits. Runaway needs a 25% reduction in tokens per completed task. Rate-limit replay needs 98% success and improvement over baseline. Candidate outputs must all be correct, completion may drop by no more than two percentage points, and configured token and iteration limits must be respected. Missing denominators cannot pass. These are starting targets, not benchmark results.

The default adapter performs local synthetic arithmetic and measures local execution time. All results are labelled mock and simulated workload. It cannot demonstrate target-application performance, provider behavior or production readiness. The baseline and candidate use distinct in-memory contexts. Repeated inputs can accumulate cache state within each run. There are no automatic retries or live tool calls. A successful replay leads to AWAITING_APPROVAL. A failed policy leads to REJECTED. Insufficient evidence, stale proposals and execution failures require review. No configuration is applied.

The Adapter protocol dispatches arithmetic inputs to ArithmeticAdapter and trusted RAG references to TargetAdapterBridge. A RAG input is {"task":"rag","corpus_version":"sentinel-synthetic-v1","fixture_id":"<catalog UUIDv5>"}. A replay case ID remains a separate UUIDv4. The bridge requires the packaged target_app, client and bench/fixtures catalog with manifest, verifies catalog checksums, permits only the approved synthetic corpus and recorded search_docs output, and independently verifies answer hashes. Missing, unknown or invalid fixtures fail closed. Mixed arithmetic and RAG workloads return 409; an unavailable target adapter cannot silently select ArithmeticAdapter. RAG results carry mock execution provenance, answer hash, quality, usage source, clock type and total attempts. Baseline and candidate have separate cache, provider and virtual clock contexts. No production writes or live inference occur. Deployment packaging requires coordination with Person 2.

The existing arithmetic request contract is unchanged. For future synthetic RAG or tools, agree on a versioned allowlisted question ID, pinned corpus version, approved tool ID and recorded output fixture ID with Person 2. Map IDs to reviewed offline expected-answer fixtures. Reject unknown references, arbitrary text, URLs, code and credentials. These proposed input types are not accepted by this phase.

Replay execution uses a monotonic deadline and bounded SQLite lock waits. Async adapters must cooperate with cancellation. Synchronous filesystem or adapter operations and bounded cleanup may exceed the deadline. Expired executions are recovered when a replay is next started or read. Recovery depends on wall-clock accuracy and preserves production configuration.

## Phase 5A remediation

POST A/incidents/{incident_id}/remediations requires the operator bearer token and a JSON body with investigation_id, replay_id, decision (approve or reject), and actor. The actor is a caller-supplied claim; the shared operator token does not independently authenticate individual identity. Repeated identical decisions for a replay are idempotent. Conflicting decisions, stale proposals and ineligible replay return 409.

Approval atomically validates the linked investigation, replay, required gates and current configuration, creates a new version, and transitions the incident to APPLIED. Only the exact version-1 replay policy defaults are accepted. A mock replay is eligible only for an explicitly controlled demo app ID in the comma-separated SENTINEL_DEMO_APP_IDS environment variable. Never list production apps there. The variable must be provisioned by the operator through deployment configuration. Mock measurements do not establish real production performance.

GET A/remediations/{remediation_id}, /report, /metrics and /rollback require the app bearer token. A missing or cross-app remediation returns 404 remediation_not_found. The full report includes the linked incident, investigation and replay, approval, frozen baseline, live results, timeline and rollback information.

POST A/telemetry/{event_id}/verification-evidence requires the same app token as telemetry ingestion. Its body is {"traffic_origin":"production","quality_passed":true}; traffic_origin may be production, demo or replay. The event must already belong to that app. Identical retries are idempotent and conflicting evidence returns 409 evidence_conflict. Origin and quality are assertions from the authenticated application, not independent quality verification. Producers must classify replay traffic as replay. Unlabelled telemetry is excluded. Mock remediation uses only demo-labelled evidence. Real remediation uses only production-labelled evidence. Coordinate client integration and evidence trust with Person 2.

The backend checks pending remediations approximately every five seconds while running. It uses only post-approval, applied-version evidence for adoption and verification. The default window requires 50 labelled samples and expires 120 seconds after approval. Quality failure or runtime limit violation causes early rollback. Latency, cache, token and success thresholds come from the frozen replay policy. Incomplete evidence at expiry triggers rollback. Rollback creates a new immutable version containing previous settings only if the active pointer still belongs to that remediation. A newer version causes REVIEW_REQUIRED instead. Rollback adoption is recorded separately when matching labelled telemetry arrives. The pointer change alone does not establish service recovery.

Automatic verification and rollback require the Sentinel backend and its SQLite database to be available. Pending work is revisited on restart, but no recovery can occur while Sentinel is offline. Synchronous SQLite work and a busy or unavailable database can delay processing; errors are logged and retried on subsequent monitor iterations if they cannot be persisted. Reported cost remains null when any relevant request has unknown cost.

## Provider and model approvals

Phase 1A validates identifiers only. It makes no provider requests. The configuration selects primary and optional fallback provider IDs. Each currently maps to one approved telemetry model ID. For example, the internal provider settings accept `{"primary":"openai","fallback":"mock"}`. Report the actual serving pair on each event, including a fallback. Identifiers in the contract do not guarantee live model availability.

The reviewed allowlist lives in `sentinel/models.py`. To extend it, update the Provider literal if needed, the Event.model literal and the provider/model check in Event.consistent together in a reviewed PR. Retain historical pairs so persisted events still load. Agree with Person 2 on the exact IDs and deployment mapping, then update the contract, fixtures and positive and negative tests together. Supporting multiple selectable models per provider needs a separate contract decision.

Only a trusted server-side adapter should resolve approved IDs to fixed HTTPS destinations and deployment-specific model IDs. Inject each provider's credentials through that service's secret manager. Keep provider credentials separate from Sentinel tokens. Never accept URLs, endpoint overrides, API keys or headers through runtime settings, telemetry or replay inputs. Reject unknown pairs. Keep synthetic and real-provider evidence separate.

## Future replay extensions for joint review

The current v1 allowlist accepts arithmetic and the pinned synthetic RAG reference described above. Further extensions require both owners to agree on task names, fixture IDs, size limits, catalog versions and compatibility tests. Preserve arithmetic fixtures and version the contract before any incompatible change.

- For synthetic RAG, use a task-specific object with an allowlisted question ID and a pinned synthetic corpus version. Resolve the pair against a reviewed, app-scoped catalog. Keep the question text and retrieved chunks out of the request. Reject missing or mismatched catalog entries.
- For tool tasks, use an approved tool ID and version plus a recorded output fixture ID. Build fixtures offline from sanitized synthetic outputs. Enforce a bounded typed schema per tool, including field, count and byte limits. Reuse the frozen output without live tool calls. Reject arbitrary arguments, free-form output blobs, paths, URLs and credentials.
- Use strict task-specific validation and reject extra fields at every level. Apply authorization and catalog checks before persistence. Store only approved references in replay storage. Telemetry links by replay_case_id only. Include rejection tests for raw prompts, headers, unknown IDs and cross-app references.


## Phase 6A integration notes

Timeline details include investigation_id when an investigation starts, replay_id when replay completes, and remediation_id when a decision is recorded. Existing historic timeline entries may lack these references. Replay report responses retain their nested report object, including passed, gates, baseline_metrics, candidate_metrics, execution_mode and adapter. Dashboard clients must map this contract. Approval applies configuration atomically; rollback is automatic and its GET endpoint is read-only. No separate apply or manual rollback endpoint is provided.

For Person 2 integration, package the target_app and client Python packages and the complete bench/fixtures catalog alongside the backend. The pinned frontend-infra revision d40646f uses the fallback labels mock, openai and anthropic with simulated execution. The scenario-aware mock proposes anthropic when the primary differs, and mock otherwise. All execution evidence remains explicitly simulated.

Benchmark acceptance should retain the version-1 gates above and the 50-sample live verification minimum with a 120-second window. latency_cache must pass latency, cache, correctness and runtime gates before approval; rejection_unique must reject ineffective caching; runaway_loop must reduce tokens per completed task with a defined denominator and correct output; ratelimit_retry must improve provider success to at least 98% with correct outputs; rollback_shift must first pass replay and then demonstrate failed live verification, restoration as a new configuration version and observed rollback adoption. The fetched revision does not contain bench/thresholds.yaml or the complete benchmark harness, so the owners must reconcile the final benchmark configuration against these policies.

Controlled integration evidence for d40646f is recorded under docs/evidence/phase6-target-d40646f.json and docs/evidence/phase6-target-rate-live-d40646f.json. The rate-limit replay passed but the post-approval target workload matched exact expected outputs for 33 of 60 cases. All 27 mismatched fallback outputs retrieved the expected top document but had a different snippet from the pinned recorded output. Align fallback answer construction and fixture expectations across replay and live execution before release. The verification gate rolled configuration version 2 back to version 3 with safety_violation; rollback adoption requires additional observed traffic.
