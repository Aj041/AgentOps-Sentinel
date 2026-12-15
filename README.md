# AgentOps Sentinel

Phase 1A provides a FastAPI backend for application registration, versioned configuration, telemetry and sanitized demo inputs. See the [v1 contract](docs/API_CONTRACTS.md) and [JSON fixtures](docs/api_examples.json) for integration. Replay execution and incident workflows are outside this phase.

## Local development

Use Python 3.13 from the repository root. On a fresh checkout, create the environment with `py -3.13 -m venv .venv`. Tests use isolated databases and temporary credentials.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pytest -q
```

## Configure and start

Python reads process environment variables directly. [The example file](.env.example) is a template. Local startup does not load .env automatically.

| Variable | Use |
| --- | --- |
| `SENTINEL_ADMIN_TOKEN` | Required for readiness and protected routes. Generate at least 32 random bytes and encode as unpadded URL-safe base64 (43-128 characters). Inject from a secret manager for deployment. Only the operator uses this token to register apps. |
| `SENTINEL_DB_PATH` | Optional SQLite file path. Defaults to `sentinel.sqlite3` in the working directory. Use an existing writable parent directory with room for SQLite sidecars. Keep persistent data outside the checkout in deployment. |
| `SENTINEL_LOG_LEVEL` | Optional, defaults to INFO. Structured request events go to stdout. Keep local captures under `logs/`. |
| `SENTINEL_OPERATOR_TOKEN` | Separate operator secret required to initiate investigations. Generate independently using the same format as the admin token. |
| `SENTINEL_INVESTIGATOR_PROVIDER` | Optional. Defaults to `mock`, which returns simulated findings. `openai` selects the real adapter. |
| `OPENAI_API_KEY` | Required only for the real adapter. Supply through a secret manager. |

For a local session, generate an ephemeral admin token without displaying it. Omit the first line if a secret manager already supplied the token. The database initializes on first use.

```powershell
$env:SENTINEL_ADMIN_TOKEN = .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
$env:SENTINEL_DB_PATH = Join-Path $PWD "sentinel.sqlite3"
.\.venv\Scripts\python.exe -m uvicorn sentinel.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Store each app token securely when registration returns it. Never put credentials in source, URLs, logs, fixtures or browser code. Use HTTPS outside local development.

## Verify the service

In a second PowerShell window, check liveness and readiness.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/api/v1/ready
```

| GET path | Expected HTTP 200 body |
| --- | --- |
| `/` | `{"service":"AgentOps Sentinel"}` |
| `/health` or `/api/v1/health` | `{"status":"ok"}` |
| `/api/v1/ready` | `{"status":"ready"}` |

Liveness remains available if readiness returns HTTP 503. Check the admin token format for `auth_unavailable` and the database path and permissions for `database_unavailable`. Stop the server with Ctrl+C.

## Automation and packaging

GitHub Actions runs dependency checks and pytest on pushes and pull requests. The Dockerfile installs runtime dependencies only. The current Compose service forwards only the log level and checks liveness. Person 2 still needs to inject the admin secret and configure a writable persistent database mount and path for deployment. A local .env file alone does not supply those settings to this container.
