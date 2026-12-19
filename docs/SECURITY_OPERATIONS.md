# Security and operational safeguards

## Trust boundaries and data handling

| Control | Implemented behavior |
| --- | --- |
| Admin credential | Registers applications; readiness checks bootstrap auth configuration. |
| Application credential | Reads and ingests data for one registered app; can run its deterministic detectors. Application-token digests are stored server-side. |
| Operator credential | Separate privileged cross-application credential starts investigations, replays and remediation decisions. The shared token does not independently identify individual humans; `actor` is a caller claim. |
| Secret handling | Process environment / provider-specific secret injection. HTTPS outside local development. Ignored `.env`, SQLite and local execution logs. Never expose provider keys, tokens or Authorization headers in evidence. |
| Strict schemas | Reject extra fields, invalid IDs, unsupported provider/model pairs, unsafe proposals and cross-application references. Provider adapters use fixed HTTPS destinations; telemetry/config cannot specify arbitrary endpoints. |
| Privacy | Telemetry stores prompt hashes and structured fields. Replay inputs are separate typed arithmetic or pinned synthetic RAG references. No arbitrary prompt, tool code, credential or URL storage. |
| Evidence | Incident-local aliases are translated server-side to original scoped evidence IDs. Proposal validation checks evidence and configuration binding. Target adapter verifies manifest checksums, recorded tool output and answer hashes. |
| Logging | Structured HTTP route templates, detector execution events and sanitized provider failures. Investigation usage/events, incident timelines, replay and remediation results persist in SQLite. Deploy-time durable collection of stdout remains required. |

## Deterministic detection defaults

| Detector | Initial policy |
| --- | --- |
| Latency | Compare separate 3,600-second baseline and 300-second observation windows; at least 20 samples per latency window; p95 at least 50% above baseline and at least two elevated events. |
| Runaway | Historical configuration violations and repeated incomplete tasks. Three incomplete/failed events consuming at least 80% of their token budget or three incomplete events reaching their iteration limit can trigger a finding. Completed high-budget requests alone do not. |
| Rate limiting | Per-provider grouping; at least 10 provider events and at least 20% rate-limit errors. |

These are configured detection thresholds. Insufficient data is treated explicitly. At most 10,000 telemetry events are admitted to a combined detector window. Incident grouping and evidence deduplication use application-scoped transactional persistence.

## Investigation limits

| Limit | Enforcement |
| --- | --- |
| Inference requests | Maximum 3 per investigation, including failed requests; zero automatic retries or model switching. |
| Tool calls | Maximum 6 validated executions; bounded serialized tool results and conversation history. |
| Token target | Groq 6,000 combined reported input/output; general backend investigation cap 12,000. Pre-request estimates and output caps consume the remaining allowance. |
| Groq output | Up to 768 output tokens first request and 512 on following requests, further constrained by budget; reserves final-summary capacity where applicable. |
| Time | 90-second best-effort monotonic deadline, bounded HTTP and SQLite lock waits; short independent cleanup attempt to persist failure. |
| Provider failure | Stop on HTTP 429, authentication errors and invalid responses, without automatic retries. Persist sanitized status/code/type, request ID (if approved format), model and duration. |
| Missing usage | Fail closed; total provider consumption reported unknown if any attempted inference lacks reported usage. Known individual events remain available. |

Input estimates are heuristic serialization-based approximations and may differ from provider tokenizers. A provider can report usage above estimates after a call. The implementation stops when over budget; synchronous operations and cleanup can overrun the deadline, so the limit is best effort. Expired investigations have persisted ownership/expiry, recover atomically on relevant operations and prevent stale owners from overwriting recovered state.

## Replay and live gates

| Policy v1 criterion | Required |
| --- | --- |
| Replay workload | 50–200 cases; default deadline 30 seconds. |
| All categories | Every candidate output correct, completion drop at most 2 percentage points, configuration runtime limits respected. |
| Latency | At least 30% p95 improvement; cache intervention also requires at least 40% hit rate. |
| Runaway | At least 25% reduction in tokens per completed task, with a defined baseline and candidate denominator. |
| Rate-limit | At least 98% candidate success and improvement over baseline. |
| Live verification | Minimum 50 labelled samples within 120 seconds of approval; check category gates, quality, completion and limits. |

Live evidence must relate to the applied version and post-approval time. Mock remediations accept `demo` traffic only and explicitly allowlisted demo application IDs. Real remediations consider `production` evidence. Replay-labelled and unlabelled traffic cannot satisfy live verification. Quality and origin are authenticated application assertions; deployment must protect their provenance. Failed replay cannot advance to deployment, and failed safety checks or inadequate live evidence at expiry trigger automatic rollback when possible.

## Configuration versioning

- Each app starts at version 1 (bootstrap). Config includes cache, agent iteration/token budget, retry/backoff and an allowlisted primary/fallback provider.
- Investigations and replay are bound to immutable settings snapshots. Stale proposals and concurrent changes are rejected or moved to review.
- Human approval validates the completed investigation, passing replay gates, app identity and current active version in one transaction. A new version N+1 is inserted with parent N and the active pointer changes atomically.
- Live verification failure restores the previous settings as version N+2 with parent N+1 and `applied_by=rollback`. If another configuration is active, mark review required instead of overwriting it.
- Last-known-good client fallback protects against invalid or unavailable config updates. Actual adoption is evidenced by version-labelled target telemetry. Rollback adoption is tracked separately from the restored pointer.

## Deployment responsibilities pending

Securely inject secrets; verify TLS, outbound provider access where authorized, persistent SQLite storage and restoration, protected dashboard proxy, log collection and retention, health/readiness checks and monitor behavior after restart. The monitor cannot recover incidents while Sentinel is offline. Local mock evidence establishes specific behaviors under controlled conditions; production operational acceptance requires deployed verification.

See [API contracts](API_CONTRACTS.md) for exact endpoint, validation and error semantics.
