import json
import logging
import os
import sys
from datetime import UTC, datetime
from time import perf_counter

from fastapi import FastAPI, Request


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps({
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
            **getattr(record, "fields", {}),
        })


logger = logging.getLogger("sentinel")
handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
logger.handlers = [handler]
logger.setLevel(os.getenv("SENTINEL_LOG_LEVEL", "INFO").upper())
logger.propagate = False

app = FastAPI(title="AgentOps Sentinel")


@app.middleware("http")
async def log_request(request: Request, call_next):
    started = perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        # Log the route template only. Raw URLs can contain sensitive data.
        fields = {
            "method": request.method,
            "route": getattr(request.scope.get("route"), "path", "unmatched"),
            "status": status,
            "duration_ms": round((perf_counter() - started) * 1000, 2),
        }
        logger.log(logging.ERROR if status >= 500 else logging.INFO,
                   "http_request", extra={"fields": fields})


@app.get("/")
async def root() -> dict[str, str]:
    return {"service": "AgentOps Sentinel"}


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
