# Pinned Python 3.13 slim Debian Bookworm base image (runtime-only, no dev tools).
FROM python:3.13-slim-bookworm

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SENTINEL_DB_PATH=/app/data/sentinel.sqlite3

# Install runtime dependencies first for optimal layer caching.
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

# Copy backend package (nested detectors, orchestrator, runbooks, replay, remediation)
# plus client/, target_app/, and bench/fixtures/ required by TargetAdapterBridge.
COPY sentinel/ ./sentinel/
COPY client/ ./client/
COPY target_app/ ./target_app/
COPY bench/fixtures/ ./bench/fixtures/

# Create a persistent data directory owned by non-root UID/GID 10001 for SQLite + WAL/SHM.
RUN mkdir -p /app/data && chown -R 10001:10001 /app/data

USER 10001:10001

EXPOSE 8000
STOPSIGNAL SIGTERM

# Liveness check against /health (switch to /api/v1/ready after backend PR merges).
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health', timeout=2).close()"]

CMD ["python", "-m", "uvicorn", "sentinel.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
