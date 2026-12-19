import asyncio
import json
import secrets
from pathlib import Path

import httpx
import pytest

from sentinel.main import app
from sentinel.models import Registration
from sentinel.store import Store


@pytest.fixture
def examples():
    return json.loads((Path(__file__).parents[2] / "docs/api_examples.json").read_text())


@pytest.fixture
def admin(monkeypatch):
    token = secrets.token_urlsafe(32)
    monkeypatch.setenv("SENTINEL_ADMIN_TOKEN", token)
    return token


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "isolated.sqlite3"
    monkeypatch.setenv("SENTINEL_DB_PATH", str(path))
    return Store(path)


@pytest.fixture
def account(db):
    return db.register(Registration(name="test"))


@pytest.fixture
def call(db, admin):
    async def send(method, path, token=None, **kwargs):
        headers = kwargs.pop("headers", {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://test") as client:
            return await client.request(method, "/api/v1" + path, headers=headers, **kwargs)

    return lambda *args, **kwargs: asyncio.run(send(*args, **kwargs))
