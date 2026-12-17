# Infriqa Minimal FastAPI Preflight Evidence

- **Project:** AgentOps Sentinel (`https://github.com/aj041/AgentOps-Sentinel`)
- **Infriqa Session ID:** `011c2970-146d-472f-9980-ef82a174efca` (Architecture Revision 1, `Infriqa Managed`)
- **Last Updated:** `2026-12-17 22:57 IST`
- **Current Decision:** **BLOCKED** — Revision 1 failed preparation/validation; the reported preview URL returns an empty `HTTP/2 200` (`content-length: 0`) rather than FastAPI `/health`; simplified Revision 2 (`{{SIMPLIFIED_DESIGN}}`) has not yet been executed in Studio.

---

## 1. Step-by-Step Studio Checklist (Minimal Single-Container Revision 2)

> Only confirmed Studio UI controls from screenshots (`image_01.png`, `image_02.webp`) are named below. Any unconfirmed UI path is marked **`ASK / VERIFY`**.

1. **Preserve Revision 1 (do not delete):**
   - In Infriqa Studio, confirm Architecture Revision 1 stays saved as Design evidence.
   - **ASK / VERIFY:** Check the Studio canvas / revision switcher to see how to create a new revision (Revision 2) without overwriting Revision 1.
2. **Create simplified single-container FastAPI design (Revision 2):**
   - In the **Orchestrator** chat, request a Revision 2 containing **only** the `FastAPI` container built from the repo's root `Dockerfile` on port `8000` (remove `API Gateway`, `Auth Service`, `Observability`, and `React` for this preflight; free plan only).
   - **STOP** immediately and ask before proceeding if Studio prompts for any paid plan, credit card, or paid cloud resource.
3. **Configure environment variables (no secrets in Git):**
   - Open **Ship / Deploy** → **Ship Console** → **Config & Integrations** (`Pending env for this ship`).
   - **ASK / VERIFY:** Check whether `Config & Integrations` provides a secret/env key-value form for `SENTINEL_LOG_LEVEL=INFO` (and later `SENTINEL_DB_PATH`, `SENTINEL_ADMIN_TOKEN`, `SENTINEL_OPERATOR_TOKEN`, `SENTINEL_DEMO_APP_IDS`). Confirm whether values are masked/encrypted at rest.
4. **Trigger Preview & Readiness:**
   - Click **Prepare preview** / **Retry / open Preview** in the **Ship Console**, then **Continue Readiness**.
   - **ASK / VERIFY:** Check if `1. Preview` transitions from `PENDING` to a ready state and unlocks the **Deploy** button (currently `Deploy locked`).
5. **Inspect logs in Studio:**
   - Open **Session logs** → **Logs console** and run `logs tail` and `logs errors`.
   - Save redacted outputs to `docs/evidence/infriqa/rev2_deploy_logs.txt`.
   - **ASK / VERIFY:** Check if live runtime logs appear via `logs tail --app <id>` (hint shown in `image_01.png`) once a container starts.
6. **Verify live FastAPI `/health` from your terminal:**
   - Only after Studio reports a running container URL, test:
     ```bash
     curl -sS -i --max-time 10 <PREVIEW_OR_DEPLOY_URL>/health
     curl -sS -i --max-time 10 <PREVIEW_OR_DEPLOY_URL>/
     ```
   - Pass criteria: `/health` returns `200` with `{"status":"ok"}` and `/` returns `200` with `{"service":"AgentOps Sentinel"}`.
7. **Verify persistence & outbound LLM access (only if step 6 passes):**
   - **ASK / VERIFY:** Check Studio storage/volume settings for attaching a persistent directory at `/app/data` (`SENTINEL_DB_PATH=/app/data/sentinel.sqlite3`), then restart the service and verify an existing SQLite record survives.

---

## 2. Preflight Checks Table

| # | Check | Result | Evidence | Date & Time (IST) |
| --- | --- | --- | --- | --- |
| 1 | Reachable URL serving FastAPI (`/health` & `/`) | **FAIL** | Tested `https://p-011c2970-146d-472f-9980-ef82a174efca.infriqa.ai/health` and `/` via `curl`: both returned `HTTP/2 200` with `content-length: 0` (empty body, `server: cloudflare`), NOT `{"status":"ok"}` or `{"service":"AgentOps Sentinel"}`. | `2026-12-17 22:57 IST` |
| 2 | Remote container build succeeds | **FAIL** | Revision 1 diagnostics: `"Infrastructure files prepared: Failed"`, `"Terraform init and validate: Failed"`, `"deploy:no_deploy_runs"`, `"Preview worker has not written progress for this session yet"`. Revision 2 (`{{SIMPLIFIED_DESIGN}}`) not yet run. | `2026-12-17 22:57 IST` |
| 3 | Storage persistent across a restart | **UNKNOWN** | No live Infriqa FastAPI container exists yet to test restart persistence. *(Verified locally only via Docker Compose named volume `sentinel_data:/app/data`.)* | `2026-12-17 22:57 IST` |
| 4 | How secrets are provided | **UNKNOWN** | `rev1_ship_console_preview_blocked.webp` shows `Config & Integrations` and `"Pending env for this ship"`; diagnostics showed `"log_analytics:la_credentials_missing"`. Exact secret injection/encryption mechanism on Infriqa Managed is unverified. | `2026-12-17 22:57 IST` |
| 5 | Outbound access to an LLM provider possible | **UNKNOWN** | No live Infriqa container running yet to test outbound HTTPS to an LLM provider. | `2026-12-17 22:57 IST` |
| 6 | Where logs and metrics are visible | **UNKNOWN** | `rev1_logs_panel.png` shows `Logs` (`Session Validate and task output — not app runtime logs`) and `Logs console` (`logs tail`, `logs errors`, `logs search`, `--app <id>`), but `"project_files:no_project_log_files"` and `"log_analytics:la_credentials_missing"` blocked runtime log/metric verification. | `2026-12-17 22:57 IST` |
| 7 | Service topology | **FAIL** | Revision 1 bound 5 components (`React`, `FastAPI`, `API Gateway`, `Auth Service`, `Observability`) to `Infriqa Managed`, which does not match the minimal single-container FastAPI target. Revision 2 topology not yet created/verified. | `2026-12-17 22:57 IST` |
| 8 | Are any resources paid? | **PASS** *(no paid resources launched)* | `rev1_ship_console_preview_blocked.webp` shows `"Free plan by default · Managed or Own only"`, `"deploy:no_deploy_runs"`, and zero paid resources provisioned. *(Stop immediately and ask user if any step requests paid resources.)* | `2026-12-17 22:57 IST` |

---

## 3. Raw `curl` Evidence Collected (`2026-12-17 22:57 IST`)

```text
$ curl -sS -i --max-time 10 https://p-011c2970-146d-472f-9980-ef82a174efca.infriqa.ai/health
HTTP/2 200
date: Thu, 17 Dec 2026 17:27:00 GMT
content-length: 0
cf-ray: a6b7a2d0ca59aecd-SIN
cf-cache-status: DYNAMIC
server: cloudflare

$ curl -sS -i --max-time 10 https://p-011c2970-146d-472f-9980-ef82a174efca.infriqa.ai/
HTTP/2 200
date: Thu, 17 Dec 2026 17:27:17 GMT
content-length: 0
cf-ray: a6b7a3375bae2925-SIN
cf-cache-status: DYNAMIC
server: cloudflare
```

Both endpoints returned an empty body (`content-length: 0`), confirming the Phase 0 FastAPI app is **not** responding at that preview URL.

---

## 4. Evidence File References (`docs/evidence/infriqa/` — Filenames Only; User Adds Files)

- `docs/evidence/infriqa/rev1_logs_panel.png` *(sanitized copy of `frontend-infra/Infriqua_01/image_01.png`)*
- `docs/evidence/infriqa/rev1_ship_console_preview_blocked.webp` *(sanitized copy of `frontend-infra/Infriqua_01/image_02.webp`)*
- `docs/evidence/infriqa/rev1_iac_outline.json` *(if downloaded from Studio)*
- `docs/evidence/infriqa/rev1_terraform_files.txt` *(redacted `main.tf` / `variables.tf` / `outputs.tf` / `terraform.tfvars` if downloaded)*
- `docs/evidence/infriqa/rev2_simplified_design.png` *(Studio canvas screenshot for single-container FastAPI Revision 2)*
- `docs/evidence/infriqa/rev2_deploy_logs.txt` *(redacted `logs tail` / `logs errors` output from Revision 2 attempt)*

---

## 5. Decision Rule & Fallback Trigger

- **Recorded Status (`2026-12-17 22:57 IST`):** **BLOCKED** on Infriqa Managed Preview & Terraform preparation.
- **Block Deadline:** `{{BLOCK_DEADLINE}}` *(recommended cutoff: `2026-12-18 12:00 IST`, ahead of the end-of-Dec-18 feature freeze)*.
- **Rule:**
  1. If simplified Revision 2 is still blocked at `{{BLOCK_DEADLINE}}` (or if `Preview worker has not written progress` / empty `200` persists):
     - Send the `<200`-word support email drafted in Prompt 0.2 to `support@infriqa.ai` (citing Session ID `011c2970-146d-472f-9980-ef82a174efca` and adding the empty-body `HTTP/2 200` curl result).
     - Activate the **free-tier fallback host plan** (e.g., Render / Fly.io / Railway free tier or Vercel for dashboard + free Python container host, using our verified `Dockerfile` with zero paid resources).
  2. **Compliance Note (mandatory):** Verify the official Infriqa Challenge participant rules before relying on any non-Infriqa deployment. Although Studio displayed *"Preview blocked — you can still progress... host externally (e.g. Vercel)"*, a recorded deploy demo or external host is **not** automatic proof that external hosting satisfies every competition rule. Document clearly what was completed in Infriqa (Design + Revision 1 + troubleshooting) vs. VS Code + Codex (Build) vs. external host (Operate).
