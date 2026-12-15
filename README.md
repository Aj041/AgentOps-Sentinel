# AgentOps Sentinel

AgentOps Sentinel aims to detect failures in agentic AI applications and verify runtime fixes through replay and human approval. Phase 0 provides the FastAPI service, JSON request logging, tests and deployment scaffolding. Incident workflows and the dashboard are planned for later phases.

## Local development

Use Python 3.13. Run these PowerShell commands from the repository root. If this is a fresh checkout without a virtual environment, first run `py -3.13 -m venv .venv`.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m uvicorn sentinel.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

The development requirements include the runtime packages in `requirements.txt`. No credentials are needed. The app writes one JSON request event to stdout at the default INFO level. The startup command disables duplicate Uvicorn access logs. To change the level locally, set `$env:SENTINEL_LOG_LEVEL = "WARNING"` before startup. Local Python reads the process environment directly.

## Verify the service

In another PowerShell window, run the following commands.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/
Invoke-RestMethod http://127.0.0.1:8000/health
```

| GET path | Expected HTTP 200 body |
| --- | --- |
| `/` | `{"service":"AgentOps Sentinel"}` |
| `/health` | `{"status":"ok"}` |

Health checks process liveness only. Stop the server with Ctrl+C.

## Automation and packaging

GitHub Actions runs dependency checks and pytest on pushes and pull requests. The Dockerfile installs runtime dependencies only. Once Docker with Compose is available, run `docker compose up --build` to serve the same endpoints on localhost port 8000. Compose accepts an optional local `.env` based on `.env.example`. Keep secrets out of version control.
