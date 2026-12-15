import asyncio
import json

import httpx
import pytest

from sentinel.main import app, handler


async def get(path, **kwargs):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, **kwargs)


@pytest.mark.parametrize(("path", "expected"), [
    ("/", {"service": "AgentOps Sentinel"}),
    ("/health", {"status": "ok"}),
])
def test_endpoints(path, expected):
    response = asyncio.run(get(path))
    assert response.status_code == 200
    assert response.json() == expected


def test_request_log_excludes_query_and_headers(monkeypatch):
    from io import StringIO
    from logging import INFO

    from sentinel.main import logger

    output = StringIO()
    monkeypatch.setattr(handler, "stream", output)
    previous_level = logger.level
    logger.setLevel(INFO)
    try:
        asyncio.run(get("/health?key=private-value", headers={"Authorization": "secret"}))
    finally:
        logger.setLevel(previous_level)
    line = output.getvalue()
    assert "private-value" not in line
    assert "secret" not in line
    event = json.loads(line)
    assert event["event"] == "http_request"
    assert event["route"] == "/health"
    assert event["status"] == 200
    assert event["duration_ms"] >= 0
