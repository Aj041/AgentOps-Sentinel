import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from sentinel.models import Cache, Config, Settings
from sentinel.store import Conflict, Store, digest


def test_schema_persistence_and_token_storage(db, account):
    reopened = Store(db.path)
    assert reopened.authorized(account.app_id, account.app_token)
    assert reopened.active(account.app_id).version == 1
    with reopened.connect() as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert conn.execute("SELECT token_hash FROM applications").fetchone() == (digest(account.app_token),)
        assert "telemetry_time" in {r[1] for r in conn.execute("PRAGMA index_list(telemetry)")}
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO replay_inputs VALUES ('missing', 'id', '{}')")
    assert account.app_token.encode() not in db.path.read_bytes()


@pytest.mark.parametrize("overrides", [
    {"cache": {"enabled": 1}}, {"cache": {"ttl_s": 0}}, {"cache": {"mode": "raw"}},
    {"retry": {"max_attempts": 4}}, {"retry": {"backoff_ms": -1}},
    {"agent": {"max_iterations": 11}}, {"agent": {"token_budget": "5"}},
    {"agent": {"token_budget": 32769}}, {"provider": {"primary": "unknown"}},
    {"provider": {"fallback": "mock"}}, {"agent": {"extra": True}}, {"raw": "data"},
])
def test_settings_limits(overrides):
    with pytest.raises(ValidationError):
        Settings.model_validate(overrides)


def test_immutable_history_and_restore(db, account):
    key = account.app_id
    first = db.active(key)
    second = db.update(key, 1, Settings(cache=Cache(enabled=True)))
    third = db.restore(key, 2, 1)
    assert second.cache.enabled and second.parent_version == 1
    assert third.cache == first.cache
    assert (third.version, third.parent_version, third.applied_by) == (3, 2, "rollback")
    assert db.history(key) == [first, second, third]
    assert db.active(key) == third
    with pytest.raises(Conflict):
        db.restore(key, 3, 3)
    with pytest.raises(ValidationError):
        Config(version=3, parent_version=1, applied_by="operator")
    with db.connect(write=True) as conn:
        for sql in ["DELETE FROM config_versions", "UPDATE config_versions SET payload = '{}'",
                    "UPDATE active_configs SET version = 1"]:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(sql)


def test_failure_between_insert_and_pointer_update_rolls_back(db, account):
    with db.connect(write=True) as conn:
        conn.execute("""CREATE TRIGGER simulated_failure BEFORE UPDATE ON active_configs
                        BEGIN SELECT RAISE(ABORT, 'simulated'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="simulated"):
        db.update(account.app_id, 1, Settings())
    assert db.active(account.app_id).version == 1
    assert len(db.history(account.app_id)) == 1


def test_concurrent_writers(db, account):
    def write(ttl):
        try:
            return db.update(account.app_id, 1, Settings(cache=Cache(ttl_s=ttl))).version
        except Conflict as exc:
            assert str(exc) == "stale_version"
            return -1

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write, [5, 10])) == [-1, 2]
    assert [c.version for c in db.history(account.app_id)] == [1, 2]
