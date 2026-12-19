import json
import asyncio
from contextlib import asynccontextmanager
import logging
import os
import sqlite3
import sys
from datetime import UTC, datetime
from time import perf_counter

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError

from . import api
from .remediation.verification import sweep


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

@asynccontextmanager
async def lifespan(app: FastAPI):
    async def monitor():
        while True:
            try:
                await asyncio.to_thread(sweep, api.store())
            except Exception:
                logger.error("remediation_monitor_failed")
            await asyncio.sleep(5)

    task = asyncio.create_task(monitor())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="AgentOps Sentinel", version="1.0.0", lifespan=lifespan)
app.include_router(api.router)
app.add_exception_handler(RequestValidationError, api.invalid_request)
app.add_exception_handler(api.Conflict, api.conflict)
app.add_exception_handler(sqlite3.Error, api.unavailable)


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
