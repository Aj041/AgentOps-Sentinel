# AgentOps Sentinel

**An evidence-driven reliability platform for agentic AI applications.** AgentOps Sentinel is a two-person entry for the Infriqa Design. Build. Operate. Challenge (submission deadline December 20, 2026).

## Problem and solution

Agent applications can degrade through slower responses, runaway tool loops, excessive token use and provider rate limits. Telemetry reveals symptoms, but operators still need to investigate, test a fix and manage the risk of changing a running service.

Sentinel closes that operational loop. It detects anomalies using deterministic metrics, investigates incidents with a bounded tool-calling agent, replay-tests an evidence-backed runtime configuration proposal, requires human approval, then verifies the changed version against live telemetry. Failed verification triggers an automatic versioned rollback. A configuration client retains its last-known-good settings when updates are unavailable or invalid.

## Core features

- **Observe and detect** — application-scoped latency, token, iteration, cache and error telemetry; historical configuration awareness; deduplicated incidents and timelines.
- **Investigate** — genuine Groq/OpenAI provider adapters and an explicitly simulated scenario-aware mock; four validated tools for metrics, traces, runbook retrieval and configuration proposals.
- **Replay and evaluate** — isolated baseline and candidate contexts, synthetic arithmetic and pinned RAG/recorded-tool fixtures, correctness gates and category-specific recovery thresholds.
- **Approve and apply** — authenticated operator approval binds the proposed configuration to its investigation, replay and active version.
- **Verify and recover** — post-approval labelled telemetry, automatic rollback, immutable configuration history and separate adoption evidence.
- **Review** — React dashboard for operational views, with final backend integration and deployment acceptance pending.

## Submission status

| Evidence | Recorded outcome |
| --- | --- |
| Backend validation | 141 tests passed in a fresh complete offline suite (81.33 s); dependency and diff checks passed. |
| Genuine Groq | Native tool selection and execution verified over synthetic telemetry; latest run used 3 requests and 5,012 reported tokens, then stopped at the call limit without a validated proposal. |
| Controlled target replay | Mock-provider development fixtures; unique-workload rejection behaved correctly, rate-limit replay passed, other scenarios failed or were blocked. |
| Controlled live verification | Local mock target, 60 requests; quality reached 33/60, causing automatic rollback from version 2 to 3. Adoption of the rollback remains unverified in this run. |
| Infriqa | Architecture design and deployment preflight attempted; latest available preflight evidence records blocked validation and an empty preview response. Final deployment remains pending. |

See [verified results and limitations](docs/SUBMISSION_RESULTS.md) for the exact measurements, provenance and evidence files. The complete five-scenario benchmark and deployed end-to-end demonstration remain pending.

## Technology stack

| Layer | Technology |
| --- | --- |
| Backend and storage | Python 3.13, FastAPI, SQLite, HTTPX |
| Investigation | Custom native function-calling orchestrator, TF-IDF runbook retrieval, Groq `qwen/qwen3.8-27b`, OpenAI and deterministic mock adapters |
| Target and client | Synthetic RAG/tool-using sample agent, versioned configuration client with last-known-good fallback |
| Dashboard | React, Vite, Tailwind CSS, Recharts |
| Validation and delivery | Pytest, GitHub Actions, Docker packaging, Infriqa design/deployment workflow |

[Architecture diagrams](docs/ARCHITECTURE.md) explain the system, agent workflow, incident lifecycle, replay and rollback. [Security and operational safeguards](docs/SECURITY_OPERATIONS.md) document the trust boundaries, versioning and limits.

## Repository layout

| Path | Responsibility |
| --- | --- |
| `sentinel/` | API, persistence, detectors, orchestration, runbooks, replay and remediation |
| `client/`, `target_app/` | Configuration/telemetry client and synthetic target application (Person 2) |
| `dashboard/` | Operator dashboard (Person 2) |
| `faults/`, `bench/` | Controlled scenarios and fixtures (Person 2) |
| `tests/` | Backend and integration validation |
| `docs/`, `docs/evidence/` | Contracts, submission references and recorded evidence |
| `.github/workflows/`, `Dockerfile`, `docker-compose.yml` | CI and packaging (Person 2) |

The backend branch and `frontend-infra` are separate until reviewed integration. Target and dashboard commands require Person 2's integrated implementation. The recorded integration used the fetched frontend revision `d40646f`.

## Local setup (PowerShell)

From the repository root, use Python 3.13. Create `.venv` only for a fresh checkout.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pytest -q
```

Configure secrets in the process environment. [`.env.example`](.env.example) contains placeholders; ordinary backend startup reads the process environment and does not automatically load `.env`. Use a writable local DB directory and never commit actual secrets, databases or logs.

| Variable | Purpose |
| --- | --- |
| `SENTINEL_ADMIN_TOKEN` | Required for readiness and registration; URL-safe base64, 43–128 characters generated from at least 32 random bytes. |
| `SENTINEL_OPERATOR_TOKEN` | Separate privileged cross-application token for investigations, replays and approvals. Same format as admin. |
| `SENTINEL_DB_PATH` | SQLite file path, default `sentinel.sqlite3` in working directory. |
| `SENTINEL_LOG_LEVEL` | Structured stdout logging level, default `INFO`. |
| `SENTINEL_INVESTIGATOR_PROVIDER` | `mock` (default), `groq` or `openai`. |
| `GROQ_API_KEY`, `OPENAI_API_KEY` | Server-side secrets only, required for the respective real provider. |
| `SENTINEL_DEMO_APP_IDS` | Optional comma-separated app UUIDs approved for controlled mock remediation only. |

Start the backend in an offline/mock development session. These assignments generate ephemeral local credentials without printing them; retain the PowerShell session for the API example. To use the API quickstart from the same terminal, substitute the background-job command after the foreground startup block.

```powershell
$env:SENTINEL_ADMIN_TOKEN = .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
$env:SENTINEL_OPERATOR_TOKEN = .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
$env:SENTINEL_DB_PATH = Join-Path $PWD "sentinel.sqlite3"
$env:SENTINEL_INVESTIGATOR_PROVIDER = 'mock'
.\.venv\Scripts\python.exe -m uvicorn sentinel.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

For the API quickstart, substitute this command for the final Uvicorn line above. After completing your checks, stop and remove the job with `Stop-Job $sentinelJob; Remove-Job $sentinelJob`.

```powershell
$sentinelJob = Start-Job -ArgumentList (Get-Location).Path -ScriptBlock {
    param($repo)
    Set-Location -LiteralPath $repo
    .\.venv\Scripts\python.exe -m uvicorn sentinel.main:app --host 127.0.0.1 --port 8000 --no-access-log
}
```

Open `http://127.0.0.1:8000/docs` for FastAPI's generated schema, or check the service from a second terminal.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/api/v1/ready
```

Expected responses are `{"service":"AgentOps Sentinel"}`, `{"status":"ok"}` and `{"status":"ready"}`. Readiness can return 503 if auth configuration or SQLite is unavailable. Stop foreground Uvicorn with Ctrl+C, or stop the background job as described above.

### Use the backend API

In a terminal supplied with the same admin/operator credentials as the running service, register a unique local app and retain its returned token in memory. The app token is scoped to that app; it cannot approve or initiate investigations.

```powershell
$api = 'http://127.0.0.1:8000/api/v1'
$adminHeaders = @{ Authorization = "Bearer $env:SENTINEL_ADMIN_TOKEN" }
$operatorHeaders = @{ Authorization = "Bearer $env:SENTINEL_OPERATOR_TOKEN" }
$appName = 'demo-' + [Guid]::NewGuid().ToString('N').Substring(0, 8)
$registration = Invoke-RestMethod -Method Post -Uri "$api/apps" -Headers $adminHeaders -ContentType 'application/json' -Body (@{name=$appName} | ConvertTo-Json)
$appBase = "$api/apps/$($registration.app_id)"
$appHeaders = @{ Authorization = "Bearer $($registration.app_token)" }
Invoke-RestMethod "$appBase/config" -Headers $appHeaders
Invoke-RestMethod "$appBase/incidents" -Headers $appHeaders
```

Use the [HTTP contract](docs/API_CONTRACTS.md) and [JSON examples](docs/api_examples.json) for ingestion and subsequent operations. Replace example IDs and timestamps with actual values; store a fixture before referencing it in telemetry. In sequence:

1. Ingest telemetry via `POST /telemetry` and register replay inputs via `POST /replay-inputs` under the app prefix.
2. Run `POST /detectors/run` with the app token after collecting enough baseline and observation samples. Read `/incidents`, `/metrics` and the incident timeline.
3. Start `POST /incidents/{incident_id}/investigations` with the operator token. Inspect its status and proposal, including evidence and configuration binding.
4. Submit `POST /incidents/{incident_id}/replays` with the operator token, valid investigation ID and ordered app-scoped replay input IDs. Inspect the report and gates.
5. For a passing replay, a human operator may submit `POST /incidents/{incident_id}/remediations` with the decision and actor. Approval applies the next configuration version atomically. Mock replay approval requires the controlled app ID in the running server's `SENTINEL_DEMO_APP_IDS`.
6. The target adopts the active version and sends actual post-approval telemetry and `/telemetry/{event_id}/verification-evidence`. Inspect remediation report, metrics, configuration history and rollback status. The monitor evaluates every approximately five seconds.

All paths above are relative to `$appBase`. The app token reads reports; the operator token initiates protected changes. There is no generic configuration write or manual rollback route.

### Reproduce the controlled replay demonstration

The standalone `tests/backend/phase6_target_smoke.py` uses an isolated temporary database, controlled incident seeds and the actual target adapter with 60 development fixtures per scenario. It makes no external inference requests. Run from a scratch directory with both the backend root and the reviewed Person 2 package root on `PYTHONPATH` (the package must include `target_app/`, `client/`, and `bench/fixtures/` with its manifest). The pinned revision can be inspected with `git show d40646f:docs/REPLAY_INTERFACE.md` when available locally.

```powershell
$backendRoot = (Get-Location).Path
$targetRoot = '<path-to-reviewed-frontend-infra-export>'
$env:PYTHONPATH = "$backendRoot;$targetRoot"
$demoDir = Join-Path $env:TEMP ('sentinel-demo-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path (Join-Path $demoDir 'docs/evidence') -Force | Out-Null
Push-Location $demoDir
try {
    & "$backendRoot/.venv/Scripts/python.exe" "$backendRoot/tests/backend/phase6_target_smoke.py"
    & "$backendRoot/.venv/Scripts/python.exe" "$backendRoot/tests/backend/phase6_target_smoke.py" --rate-live
} finally { Pop-Location }
```

The second run approves a passing candidate only in its isolated controlled demo database and measures actual mock-target traffic using an explicit configuration snapshot. The recorded run failed live quality and rolled back. The scratch directory preserves new reports without replacing the checked-in evidence. This is a controlled integration test; Person 2's official benchmark runner and deployment verification are pending.

A separate genuine Groq smoke command is documented in the API contract. Running it consumes real provider credits. Recorded evidence is sufficient for the current walkthrough.

### Dashboard and deployment

In the integrated frontend checkout with Node.js available, `cd dashboard`, `npm ci`, `npm run dev`; `npm test` and `npm run build` validate that package. Follow the dashboard environment template and server proxy instructions supplied by Person 2. Fixture-mode screens must be labelled in the demo. Actual API wiring, operator controls and deployed UI require final integration validation.

GitHub Actions is configured to check dependencies and run pytest on pushes and pull requests. Docker / Compose packaging is owned by Person 2. The Infriqa deployment must supply secure environment configuration, writable persistent SQLite storage, approved networking and structured log collection. A public health/ready response, restart persistence and live operations evidence are still required. See the [submission checklist](docs/SUBMISSION_CHECKLIST.md).

## Submission materials

- [System and workflow architecture](docs/ARCHITECTURE.md)
- [Security and operations](docs/SECURITY_OPERATIONS.md)
- [Verified results, toolchain use and limitations](docs/SUBMISSION_RESULTS.md)
- [Five-minute Design → Build → Operate walkthrough](docs/WALKTHROUGH_SCRIPT.md)
- [Judging and submission checklist](docs/SUBMISSION_CHECKLIST.md)
