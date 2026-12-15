import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from sentinel.incidents import detail, record, transition
from sentinel.models import Event, Registration
from sentinel.store import Conflict, SCHEMA, Store

NOW = "2026-12-16T00:00:00Z"


def test_migration_preserves_v1(tmp_path):
    path = tmp_path / "old.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO applications VALUES ('old','old',x'0102')")
    store = Store(path)
    with store.connect() as conn:
        assert conn.execute("PRAGMA user_version").fetchone() == (4,)
        assert conn.execute("SELECT name FROM applications").fetchone() == ("old",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_persistence_deduplication_concurrency_and_transitions(db, account, examples):
    event = Event.model_validate({**examples["event"], "app_id": account.app_id, "replay_case_id": None})
    db.ingest(event)
    args = (db, account.app_id, "latency", "1", 1, NOW, [event.event_id], {}, {}, {}, "Latency")
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: record(*args), range(2)))
    assert len({x[0] for x in outcomes}) == 1
    incident_id = outcomes[0][0]
    assert sorted(x[1] for x in outcomes) == ["created", "unchanged"]
    assert detail(Store(db.path), account.app_id, incident_id)["occurrence_count"] == 1
    other = db.register(Registration(name="other"))
    assert detail(db, other.app_id, incident_id) is None
    with pytest.raises(Conflict):
        transition(db, account.app_id, incident_id, "APPLIED", NOW)
    transition(db, account.app_id, incident_id, "INVESTIGATING", NOW)
    assert record(*args)[1] == "unchanged"
    assert detail(db, account.app_id, incident_id)["state"] == "INVESTIGATING"
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM incident_timeline").fetchone()[0] == 2
