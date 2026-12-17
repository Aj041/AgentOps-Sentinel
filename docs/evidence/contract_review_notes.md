# API Contract Review Notes (Person 2 — Client, Target App, Replay & Dashboard)

- **Reviewed source:** `origin/backend` commit `35752ac` (`docs/API_CONTRACTS.md`, `docs/api_examples.json`)
- **Scope:** Client (`client/`), target app (`target_app/`), replay adapter (`docs/REPLAY_INTERFACE.md`), dashboard (`dashboard/`), and local integration mocking (`tests/integration/mock_backend.py`).
- **Rule:** No assumptions beyond what is explicitly documented in `docs/API_CONTRACTS.md` and `docs/api_examples.json`.

---

## 1. Extracted Endpoint Summary

Prefix shorthand: `A = /api/v1/apps/{app_id}` (`app_id` is canonical lowercase UUIDv4).
Common error contract: `{"detail": "<code>"}`.
Common errors across protected routes: `401 unauthorized` (missing/bad/wrong-app token), `422 invalid_request` (bad JSON, unknown fields, type coercion, invalid UUID/query bounds), `400` (undecodable bytes), `503 database_unavailable`, `503 auth_unavailable` (or `503 operator_auth_unavailable` on operator route).

| Method | Path | Auth (Bearer) | Request Schema | Response Schema (Success) | Endpoint-Specific Error Codes |
| --- | --- | --- | --- | --- | --- |
| `GET` | `/` | public | none | `200` `{"service": "AgentOps Sentinel"}` | — |
| `GET` | `/health` or `/api/v1/health` | public | none | `200` `{"status": "ok"}` | — |
| `GET` | `/api/v1/ready` | public | none | `200` `{"status": "ready"}` | `503 database_unavailable`, `503 auth_unavailable` |
| `POST` | `/api/v1/apps` | **admin** (`SENTINEL_ADMIN_TOKEN`) | `{"name": "^[a-z][a-z0-9-]{0,47}$"}` | `201` `{"app_id": uuid, "app_token": str}` *(returned once)* | `401`, `409 duplicate_app`, `422`, `503` |
| `GET` | `A/config` | **app** (`app_token`) | none | `200` active config (`version`, `parent_version`, `cache`, `agent`, `retry`, `provider`, `applied_by`) | `401`, `422`, `503` |
| `GET` | `A/config/history` | **app** | none | `200` `list[Config]` (oldest first; `[]` if empty) | `401`, `422`, `503` |
| `POST` | `A/replay-inputs` | **app** | `{"app_id", "replay_case_id", "input": {"task": "add"\|"subtract", "left": int[-1000..1000], "right": int[-1000..1000]}}` | `201` `{"replay_case_id": uuid}` | `401`, `403 app_mismatch`, `409 duplicate_replay`, `422`, `503` |
| `POST` | `A/telemetry` | **app** | Single `event` object (19 fields; `replay_case_id` optional/nullable; strict types, no extra fields) | `201` `{"event_id": uuid}` | `401`, `403 app_mismatch`, `409 unknown_config`, `409 unknown_replay`, `409 duplicate_event`, `422`, `503` |
| `GET` | `A/telemetry` | **app** | query: `limit` (`1..200`, default `100`), `offset` (`0..1000000`, default `0`) | `200` `list[Event]` (newest `timestamp` first, desc `event_id` on ties) | `401`, `422`, `503` |
| `GET` | `A/incidents` | **app** | query: optional `category` (`latency`\|`runaway`\|`rate_limit`), `severity` (`warning`), `state`, `limit`, `offset` | `200` `list[Incident]` | `401`, `422`, `503` |
| `GET` | `A/incidents/{incident_id}` | **app** | none | `200` `Incident` (`incident_id`, `category`, `context`, `severity`, `state`, `detected_at`, `last_occurrence_at`, `config_version`, `baseline`, `observed`, `thresholds`, `summary`, `occurrence_count`, `event_ids`) | `401`, `404 incident_not_found`, `422`, `503` |
| `GET` | `A/incidents/{incident_id}/timeline` | **app** | query: `limit`, `offset` | `200` `list[{"id": int, "timestamp": str, "event_type": str, "details": dict}]` | `401`, `404 incident_not_found`, `422`, `503` |
| `GET` | `A/metrics` | **app** | none | `200` `{"request_count", "completed_tasks", "tokens_in", "tokens_out", "total_tokens", "tokens_per_completed_task", "estimated_aggregate_cost", "cost_per_completed_task", "known_cost_percentage"}` | `401`, `409 telemetry_window_limit`, `422`, `503` |
| `POST` | `A/detectors/run` | **app** | no body | `200` `{"execution_id", "evaluated_at", "findings": list[Finding]}` | `401`, `409 telemetry_window_limit`, `422`, `503` |
| `POST` | `A/incidents/{incident_id}/investigations` | **operator** (`SENTINEL_OPERATOR_TOKEN`) | none documented *(confirm if empty body)* | `201` `InvestigationReport` (even when `status == "FAILED"`) | `401`, `404 incident_not_found`, `409 investigation_not_available`, `422`, `503 operator_auth_unavailable`, `503 database_unavailable` |
| `GET` | `A/investigations/{investigation_id}` | **app** | none | `200` `InvestigationStatus` (`investigation_id`, `incident_id`, `app_id`, `status`, `started_at`, `completed_at`, `error`) | `401`, `404 investigation_not_found`, `422`, `503` |
| `GET` | `A/investigations/{investigation_id}/report` | **app** | none | `200` `InvestigationReport` (status + `evidence`, `hypotheses`, `tool_history`, `proposal`, `provider`, `model`, `input_tokens`, `output_tokens`, `duration_ms`, `events`) | `401`, `404 investigation_not_found`, `422`, `503` |
| `GET` | `A/investigations/{investigation_id}/proposal` | **app** | none | `200` `InvestigationProposal` (`config_version`, `hypothesis`, `evidence_ids`, `changes`, `expected_improvement`, `risks`, `assumptions`, `replay_criteria`) | `401`, `404 investigation_not_found`, `404 proposal_not_found`, `422`, `503` |

---

## 2. Specific Contract Checks

1. **Can the client tell a stale config from a malformed one?**
   - **Yes.** Validate the strict config schema first (`version` int `>=1`, `parent_version` int or `null`, `cache`, `agent`, `retry`, `provider` with `primary != fallback`, `applied_by` in `bootstrap|operator|rollback`, no unknown fields, no string coercion). Any failure here is **malformed** → reject and keep last-known-good.
   - If schema validation passes, compare `incoming.version` vs `active.version`: `< active.version` is **stale** (reject and keep active), `== active.version` is unchanged (no-op), `> active.version` is adopted and persisted.
   - *Missing:* No `ETag`, `X-Config-Version` header, or `poll_interval_s` hint is returned.

2. **How does a rollback appear and does monotonic adoption still work?**
   - **Yes, monotonic adoption works.** Per `API_CONTRACTS.md`: *"Each update creates version N+1 with parent_version N... Restoring older settings creates another version."* `applied_by` is `"rollback"`. Because `version` strictly increases (`N+1 > N`), the client adopts the restored settings normally without violating monotonicity.

3. **Which status or error field marks a rate-limit failure?**
   - Telemetry event fields: `"status": "error"`, `"error_category": "rate_limit"`, and `"task_completed": false` (required for all `"status": "error"` events).
   - Note the field name is `error_category` (not `error_code`). Allowed values when `status == "error"`: `timeout`, `rate_limit`, `provider_error`, `invalid_output`, `internal`.
   - Incident field: `"category": "rate_limit"` (detector threshold: `>= 10` provider events and `>= 20%` `rate_limit` errors, grouped by app + provider).

4. **Is `data_source` required on events?**
   - **No — `data_source` does not exist in the v1 event schema.**
   - Because unknown fields are strictly rejected (`422 invalid_request`), sending `data_source` will fail ingestion. Currently, mock vs. real is only distinguishable via `provider` (`"mock"` vs `"openai"` / `"anthropic"`) and `model` (`"mock-v1"` vs `"gpt-4o-mini"` / `"claude-3-5-haiku"`). This must be clarified with Person 1 before sending `data_source`.

5. **What are the batch size and payload caps?**
   - **No batch telemetry endpoint exists.** `POST /api/v1/apps/{app_id}/telemetry` accepts a **single** event JSON object.
   - **No HTTP payload byte cap is documented.** Documented bounds are per-field (`latency_ms` `[0, 86400000]`, `tokens_in`/`tokens_out` `[0, 10000000]`, `iterations` `[0, 10000]`, `prompt_hash` 64 hex chars, `estimated_cost`/rates `[0, 1000000]`), `GET` pagination (`limit` `1..200`, `offset` `0..1000000`), and detector window (`max_events = 10000`, else `409 telemetry_window_limit`).
   - Client implication: maintain a bounded in-memory queue/batch locally, flush as individual `POST A/telemetry` requests, and treat both `201` and `409 duplicate_event` as successfully delivered.

6. **Which endpoints need privileged keys and how will the dashboard call them without a browser key?**
   - **`SENTINEL_ADMIN_TOKEN`:** `POST /api/v1/apps` only. Admin token cannot read app data or trigger investigations.
   - **`SENTINEL_OPERATOR_TOKEN`:** `POST A/incidents/{incident_id}/investigations` (and expected future Phase 4/5 replay/approval/rollback routes).
   - **`app_token`:** All app-scoped read, telemetry ingest, replay-input, and `POST A/detectors/run` routes.
   - **Dashboard architecture:** The browser must hold **none** of these tokens (no `VITE_*` secrets). All dashboard API calls go to a same-origin **server-side proxy** (Vite dev proxy locally; lightweight Node/Python BFF or reverse proxy in deployment) that injects the appropriate `Authorization: Bearer <token>` header from server-side environment variables based on route:
     - `/proxy/api/v1/apps` (`POST`) → `SENTINEL_ADMIN_TOKEN`
     - `/proxy/api/v1/apps/{app_id}/incidents/{id}/investigations` (`POST`) → `SENTINEL_OPERATOR_TOKEN`
     - All read-only dashboard routes (`GET ...`) and operator-initiated `POST .../detectors/run` → server-held `app_token` for the configured `app_id`.

---

## 3. Ambiguities & Missing Items Needed by Person 2

1. **Path mismatch vs. earlier plan:** Contract uses `/api/v1/apps/{app_id}/config` and single-event `/api/v1/apps/{app_id}/telemetry` (not `/v1/config/active` or batched telemetry). We will follow `docs/API_CONTRACTS.md`.
2. **`data_source` field missing:** Locked decision says every telemetry event carries `data_source (mock | real)`, but v1 rejects unknown fields. Need decision: rely on `provider == "mock"` vs. add `data_source` to schema.
3. **No `GET /api/v1/apps` endpoint:** Dashboard cannot discover registered applications dynamically unless `app_id` is configured statically in the proxy or a list endpoint is added.
4. **No way to list investigations for an incident:** Only `GET A/investigations/{investigation_id}` exists. Dashboard needs to know how to discover `investigation_id`s for an incident (either a `GET A/incidents/{incident_id}/investigations` route, or a guarantee that `incident_timeline` entries include `investigation_id` in `details`).
5. **No polling / caching hints:** No `ETag`, `X-Config-Version`, or `poll_interval_s` header/field on `GET A/config`. (Non-blocking: client can use a configurable default poll interval, e.g. 5–10s.)
6. **No CORS configuration documented:** Non-blocking if dashboard uses a same-origin server-side proxy (which we need anyway for token isolation), but worth confirming.
7. **HTTP `429` / rate-limiting behavior on Sentinel itself:** Not documented in `Failures`. Client will still implement bounded exponential backoff + jitter on `429` / `5xx` / timeouts.
8. **Replay input allowlist limited to arithmetic (`add`/`subtract`):** Blocks Phase 2B/4B synthetic RAG and tool-calling replay fixtures until we jointly lock the proposed replay extensions in `docs/API_CONTRACTS.md` and `docs/REPLAY_INTERFACE.md`.
9. **`POST A/incidents/{incident_id}/investigations` request body:** Contract doesn't explicitly state "no body" (unlike `POST A/detectors/run`). Confirm empty body is expected.
10. **Incident `state` enum values:** Only `DETECTED`, `INVESTIGATING`, `REVIEW_REQUIRED` appear in Phase 2A/3A docs; confirm the full set of valid `state` strings so dashboard filters and status badges don't send invalid values (`422`).

---

## 4. Tiny Local Mock Server Plan (`tests/integration/mock_backend.py`)

To run `client/`, `target_app/`, and `dashboard/` end-to-end locally before `backend` merges into `main`, we will build a single-file FastAPI mock server under `tests/integration/mock_backend.py` (no external DB, in-memory state seeded from `docs/api_examples.json`):

- **Auth enforcement:** Checks `Authorization: Bearer <token>` against env-configurable `MOCK_ADMIN_TOKEN`, `MOCK_OPERATOR_TOKEN`, and per-app `app_token` map (returning `401 unauthorized`, `403 app_mismatch`, `503 auth_unavailable` matching `API_CONTRACTS.md`).
- **Routes served:**
  - `GET /`, `GET /health`, `GET /api/v1/health`, `GET /api/v1/ready`
  - `POST /api/v1/apps` (returns seeded or newly created `app_id` + `app_token`; `409 duplicate_app` on retry)
  - `GET A/config` & `GET A/config/history` (in-memory versioned list starting at v1; supports a mock-only test control route e.g. `POST /_mock/apps/{app_id}/config` to bump version N+1 or simulate a rollback with `applied_by: "rollback"` or inject a malformed/stale response for client resilience tests)
  - `POST A/replay-inputs` (validates arithmetic schema + dedupe `409 duplicate_replay`)
  - `POST A/telemetry` & `GET A/telemetry` (validates strict schema, checks `config_version`/`replay_case_id` refs → `409 unknown_config`/`unknown_replay`, dedupes by `event_id` → `409 duplicate_event`, supports `limit`/`offset`)
  - `GET A/incidents`, `GET A/incidents/{id}`, `GET A/incidents/{id}/timeline`, `GET A/metrics`, `POST A/detectors/run` (returns contract-shaped fixtures)
  - `POST A/incidents/{id}/investigations` (operator auth) + `GET A/investigations/{id}`, `/report`, `/proposal`
- **Fault injection hooks (test-only):** Query/header or `/_mock/fault` toggle to simulate `503 database_unavailable`, `429`, slow responses, or malformed JSON so `client/` outage/LKG-fallback tests run deterministically.
- **Boundary:** Strictly a test/dev stub under `tests/integration/` — never imported by `sentinel/` and clearly labeled as mock fixtures.

---

## 5. Go / No-Go for Starting Phase 1B

**Decision: GO for Phase 1B (with contract-aligned adjustments).**

- **Why GO:** The Phase 1A–3A HTTP contract in `origin/backend:docs/API_CONTRACTS.md` is thorough, strict, and unambiguous for config polling, monotonic adoption, LKG fallback, single-event telemetry with `event_id` dedupe, readiness checks, and dashboard read views.
- **Adjustments we will apply immediately:**
  1. Build `client/` against `GET /api/v1/apps/{app_id}/config` and single-event `POST /api/v1/apps/{app_id}/telemetry` (treating `409 duplicate_event` as idempotent delivery).
  2. Do **not** send `data_source` on telemetry events unless Person 1 adds it; derive mock vs. real from `provider == "mock"` in client/dashboard until confirmed.
  3. Use a server-side proxy for the dashboard so no token ever enters the browser.
- **What waits on Person 1 (non-blocking for Phase 1B start):**
  - Merging `backend` → `main` for live backend integration.
  - Clarifying the questions below (especially `data_source`, investigation listing per incident, and Phase 4 replay input extensions).

---

## 6. Message to Send Person 1

> Hey! I finished reviewing `docs/API_CONTRACTS.md` and `docs/api_examples.json` from `origin/backend` (`35752ac`) from the client, target app, and dashboard side. The contract is very clear—I'm **GO** to start Phase 1B against it using local fixtures and a mock server until `backend` merges.
>
> A few quick questions / small requests so we stay 100% aligned:
> 1. **`data_source` on telemetry events:** Our locked plan mentioned `data_source (mock | real)` on events, but v1 rejects unknown fields and uses `provider` (`mock` vs `openai`/`anthropic`). Should we treat `provider == "mock"` as the mock/real indicator and skip adding `data_source`, or do you want to add an explicit `data_source` field?
> 2. **Single-event vs. batch telemetry:** Confirmed `POST A/telemetry` takes one event at a time and returns `409 duplicate_event` on retry. I'll buffer in bounded batches client-side and flush per event (treating `409 duplicate_event` as already delivered). Let me know if you plan a batch endpoint or have a max HTTP body size limit.
> 3. **Discovering investigations for an incident (Dashboard):** Right now there is `GET A/investigations/{investigation_id}`, but no `GET A/incidents/{incident_id}/investigations` list route. Does `GET A/incidents/{incident_id}/timeline` always include `investigation_id` in `details`, or could you add a list endpoint (or an `investigation_ids` field on `Incident`)?
> 4. **Listing apps & incident states (Dashboard):** Should the dashboard get `app_id` from server-side proxy env config (since there's no `GET /api/v1/apps`), and can you confirm the exact allowed `state` values for `GET A/incidents?state=...`?
> 5. **Minor contract checks:** Does `POST A/incidents/{incident_id}/investigations` take an empty body? And any preferred default client config poll interval (e.g., 5s) since there's no `ETag` / `poll_interval_s` header?
> 6. **Merge timing:** When do you plan to merge `backend` into `main`? (Once merged, I'll update `.dockerignore`, `Dockerfile`, and `docker-compose.yml` for SQLite persistence, tokens, and `/api/v1/ready`.)
