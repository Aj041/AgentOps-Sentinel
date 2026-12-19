"""SQLite persistence. Each operation owns a connection and transaction."""

import secrets
import sqlite3
from contextvars import ContextVar
from time import monotonic
from contextlib import closing, contextmanager
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from .models import Config, Event, Registered, Registration, Replay, Settings

SCHEMA = """
CREATE TABLE applications (
    app_id TEXT PRIMARY KEY NOT NULL,
    name TEXT UNIQUE NOT NULL,
    token_hash BLOB UNIQUE NOT NULL
);
CREATE TABLE config_versions (
    app_id TEXT NOT NULL REFERENCES applications,
    version INTEGER NOT NULL CHECK(version >= 1),
    parent_version INTEGER,
    payload TEXT NOT NULL,
    PRIMARY KEY(app_id, version),
    FOREIGN KEY(app_id, parent_version) REFERENCES config_versions(app_id, version),
    CHECK((version = 1 AND parent_version IS NULL) OR
          (parent_version IS NOT NULL AND parent_version = version - 1))
);
CREATE TRIGGER no_config_update BEFORE UPDATE ON config_versions
BEGIN SELECT RAISE(ABORT, 'immutable config'); END;
CREATE TRIGGER no_config_delete BEFORE DELETE ON config_versions
BEGIN SELECT RAISE(ABORT, 'immutable config'); END;
CREATE TABLE active_configs (
    app_id TEXT PRIMARY KEY NOT NULL REFERENCES applications,
    version INTEGER NOT NULL,
    FOREIGN KEY(app_id, version) REFERENCES config_versions(app_id, version)
);
CREATE TRIGGER advance_only BEFORE UPDATE ON active_configs
WHEN NEW.version != OLD.version + 1 OR NEW.app_id != OLD.app_id
BEGIN SELECT RAISE(ABORT, 'invalid advance'); END;
CREATE TABLE replay_inputs (
    app_id TEXT NOT NULL REFERENCES applications,
    replay_case_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY(app_id, replay_case_id)
);
CREATE TABLE telemetry (
    app_id TEXT NOT NULL REFERENCES applications,
    event_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    config_version INTEGER NOT NULL,
    replay_case_id TEXT,
    payload TEXT NOT NULL,
    PRIMARY KEY(app_id, event_id),
    FOREIGN KEY(app_id, config_version) REFERENCES config_versions(app_id, version),
    FOREIGN KEY(app_id, replay_case_id) REFERENCES replay_inputs(app_id, replay_case_id)
);
CREATE INDEX telemetry_time ON telemetry(app_id, timestamp DESC, event_id DESC);
PRAGMA user_version = 1;
"""

MIGRATION_2 = """
CREATE TABLE incidents (
 app_id TEXT NOT NULL, incident_id TEXT NOT NULL, category TEXT NOT NULL,
 context TEXT NOT NULL, severity TEXT NOT NULL, state TEXT NOT NULL,
 detected_at TEXT NOT NULL, last_occurrence_at TEXT NOT NULL,
 config_version INTEGER NOT NULL, baseline TEXT NOT NULL, observed TEXT NOT NULL,
 thresholds TEXT NOT NULL, summary TEXT NOT NULL, occurrence_count INTEGER NOT NULL,
 PRIMARY KEY(app_id, incident_id),
 FOREIGN KEY(app_id, config_version) REFERENCES config_versions(app_id, version)
);
CREATE UNIQUE INDEX incident_active_group ON incidents(app_id, category, context)
 WHERE state NOT IN ('RESOLVED', 'ROLLED_BACK', 'REJECTED');
CREATE INDEX incident_listing ON incidents(app_id, detected_at DESC, incident_id DESC);
CREATE TABLE incident_evidence (
 app_id TEXT NOT NULL, incident_id TEXT NOT NULL, event_id TEXT NOT NULL,
 PRIMARY KEY(app_id, incident_id, event_id),
 FOREIGN KEY(app_id, incident_id) REFERENCES incidents(app_id, incident_id),
 FOREIGN KEY(app_id, event_id) REFERENCES telemetry(app_id, event_id)
);
CREATE TABLE incident_timeline (
 id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, incident_id TEXT NOT NULL,
 timestamp TEXT NOT NULL, event_type TEXT NOT NULL, details TEXT NOT NULL,
 FOREIGN KEY(app_id, incident_id) REFERENCES incidents(app_id, incident_id)
);
CREATE INDEX incident_timeline_order ON incident_timeline(app_id, incident_id, id);
PRAGMA user_version = 2;
"""

MIGRATION_3 = """
CREATE TABLE investigations (
 app_id TEXT NOT NULL, investigation_id TEXT NOT NULL, incident_id TEXT NOT NULL,
 status TEXT NOT NULL, started_at TEXT NOT NULL, completed_at TEXT,
 evidence TEXT NOT NULL DEFAULT '[]', hypotheses TEXT NOT NULL DEFAULT '[]',
 tool_history TEXT NOT NULL DEFAULT '[]', proposal TEXT, provider TEXT NOT NULL,
 model TEXT NOT NULL, input_tokens INTEGER NOT NULL DEFAULT 0,
 output_tokens INTEGER NOT NULL DEFAULT 0, duration_ms REAL, error TEXT,
 PRIMARY KEY(app_id, investigation_id),
 FOREIGN KEY(app_id, incident_id) REFERENCES incidents(app_id, incident_id)
);
CREATE UNIQUE INDEX investigation_active ON investigations(app_id, incident_id)
 WHERE status = 'RUNNING';
CREATE INDEX investigation_incident ON investigations(app_id, incident_id, started_at);
CREATE TABLE investigation_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, investigation_id TEXT NOT NULL,
 timestamp TEXT NOT NULL, event_type TEXT NOT NULL, payload TEXT NOT NULL,
 FOREIGN KEY(app_id, investigation_id) REFERENCES investigations(app_id, investigation_id)
);
CREATE INDEX investigation_event_order ON investigation_events(app_id, investigation_id, id);
PRAGMA user_version = 3;
"""

MIGRATION_4 = """
ALTER TABLE investigations ADD COLUMN owner_id TEXT;
ALTER TABLE investigations ADD COLUMN expires_at TEXT;
UPDATE investigations SET expires_at = started_at WHERE status = 'RUNNING';
CREATE INDEX investigation_expiry ON investigations(status, expires_at);
PRAGMA user_version = 4;
"""

MIGRATION_5 = """
CREATE TABLE replays (
 app_id TEXT NOT NULL, replay_id TEXT NOT NULL, incident_id TEXT NOT NULL,
 investigation_id TEXT NOT NULL, status TEXT NOT NULL, owner_id TEXT NOT NULL,
 expires_at TEXT NOT NULL, started_at TEXT NOT NULL, completed_at TEXT,
 baseline_version INTEGER NOT NULL, candidate TEXT NOT NULL, input_ids TEXT NOT NULL,
 mode TEXT NOT NULL, policy TEXT NOT NULL, report TEXT, duration_ms REAL, error TEXT,
 PRIMARY KEY(app_id, replay_id),
 FOREIGN KEY(app_id, incident_id) REFERENCES incidents(app_id, incident_id),
 FOREIGN KEY(app_id, investigation_id) REFERENCES investigations(app_id, investigation_id),
 FOREIGN KEY(app_id, baseline_version) REFERENCES config_versions(app_id, version)
);
CREATE UNIQUE INDEX replay_running ON replays(app_id, incident_id) WHERE status='RUNNING';
CREATE INDEX replay_by_incident ON replays(app_id, incident_id, started_at);
CREATE TABLE replay_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, replay_id TEXT NOT NULL,
 timestamp TEXT NOT NULL, event_type TEXT NOT NULL, details TEXT NOT NULL,
 FOREIGN KEY(app_id, replay_id) REFERENCES replays(app_id, replay_id)
);
CREATE INDEX replay_events_order ON replay_events(app_id, replay_id, id);
CREATE TRIGGER completed_replay_immutable BEFORE UPDATE ON replays
 WHEN OLD.status != 'RUNNING' BEGIN SELECT RAISE(ABORT, 'immutable replay'); END;
CREATE TRIGGER completed_replay_nodelete BEFORE DELETE ON replays
 WHEN OLD.status != 'RUNNING' BEGIN SELECT RAISE(ABORT, 'immutable replay'); END;
PRAGMA user_version = 5;
"""

MIGRATION_6 = """
CREATE TABLE remediations (
 app_id TEXT NOT NULL, remediation_id TEXT NOT NULL, incident_id TEXT NOT NULL,
 investigation_id TEXT NOT NULL, replay_id TEXT NOT NULL, decision TEXT NOT NULL,
 actor TEXT NOT NULL, approved_at TEXT NOT NULL, state TEXT NOT NULL,
 previous_version INTEGER NOT NULL, applied_version INTEGER, baseline TEXT NOT NULL,
 thresholds TEXT NOT NULL, adoption TEXT NOT NULL DEFAULT '{}', verification_deadline TEXT,
 live_metrics TEXT, rollback_version INTEGER, rollback_reason TEXT, rollback_adoption TEXT,
 completed_at TEXT, failure_reason TEXT, proposal TEXT NOT NULL, mode TEXT NOT NULL,
 PRIMARY KEY(app_id, remediation_id),
 FOREIGN KEY(app_id, incident_id) REFERENCES incidents(app_id, incident_id),
 FOREIGN KEY(app_id, investigation_id) REFERENCES investigations(app_id, investigation_id),
 FOREIGN KEY(app_id, replay_id) REFERENCES replays(app_id, replay_id),
 FOREIGN KEY(app_id, previous_version) REFERENCES config_versions(app_id, version),
 FOREIGN KEY(app_id, applied_version) REFERENCES config_versions(app_id, version),
 FOREIGN KEY(app_id, rollback_version) REFERENCES config_versions(app_id, version)
);
CREATE UNIQUE INDEX remediation_active ON remediations(app_id)
 WHERE state IN ('WAITING_FOR_ADOPTION','INSUFFICIENT_DATA','VERIFYING');
CREATE UNIQUE INDEX remediation_replay_once ON remediations(app_id, replay_id);
CREATE INDEX remediation_pending ON remediations(state, verification_deadline);
CREATE TABLE remediation_events (
 id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, remediation_id TEXT NOT NULL,
 timestamp TEXT NOT NULL, event_type TEXT NOT NULL, details TEXT NOT NULL,
 FOREIGN KEY(app_id, remediation_id) REFERENCES remediations(app_id, remediation_id)
);
CREATE INDEX remediation_events_order ON remediation_events(app_id, remediation_id, id);
CREATE TABLE live_verification_evidence (
 app_id TEXT NOT NULL, event_id TEXT NOT NULL,
 traffic_origin TEXT NOT NULL CHECK(traffic_origin IN ('production','demo','replay')),
 quality_passed INTEGER NOT NULL CHECK(quality_passed IN (0,1)),
 PRIMARY KEY(app_id, event_id),
 FOREIGN KEY(app_id, event_id) REFERENCES telemetry(app_id, event_id)
);
CREATE TRIGGER completed_remediation_immutable BEFORE UPDATE ON remediations
 WHEN OLD.state IN ('PASSED','FAILED','TIMED_OUT','REJECTED','ROLLBACK_FAILED')
 BEGIN SELECT RAISE(ABORT, 'immutable remediation'); END;
CREATE TRIGGER completed_remediation_nodelete BEFORE DELETE ON remediations
 WHEN OLD.state IN ('PASSED','FAILED','TIMED_OUT','REJECTED','ROLLBACK_FAILED')
 BEGIN SELECT RAISE(ABORT, 'immutable remediation'); END;
PRAGMA user_version = 6;
"""

# Scoped to a single investigation task. Other store operations retain their defaults.
investigation_deadline = ContextVar("investigation_deadline", default=None)


class Conflict(Exception):
    """A duplicate, missing reference or stale version."""


def digest(token: str) -> bytes:
    return sha256(token.encode()).digest()


class Store:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        deadline = investigation_deadline.get()
        remaining = deadline - monotonic() if deadline is not None else 3.0
        if remaining <= 0:
            raise TimeoutError("deadline")
        with closing(sqlite3.connect(self.path, timeout=min(3.0, remaining), isolation_level=None)) as db:
            if deadline is not None:
                db.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA recursive_triggers = ON")
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                # Recheck under a write lock in case another worker initialized first.
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                        statement = ""
                        for line in SCHEMA.splitlines(keepends=True):
                            statement += line
                            if sqlite3.complete_statement(statement):
                                db.execute(statement)
                                statement = ""
            if db.execute("PRAGMA user_version").fetchone()[0] == 1:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("PRAGMA user_version").fetchone()[0] == 1:
                        statement = ""
                        for line in MIGRATION_2.splitlines(keepends=True):
                            statement += line
                            if sqlite3.complete_statement(statement):
                                db.execute(statement)
                                statement = ""
            if db.execute("PRAGMA user_version").fetchone()[0] == 2:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("PRAGMA user_version").fetchone()[0] == 2:
                        statement = ""
                        for line in MIGRATION_3.splitlines(keepends=True):
                            statement += line
                            if sqlite3.complete_statement(statement):
                                db.execute(statement)
                                statement = ""
            if db.execute("PRAGMA user_version").fetchone()[0] == 3:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("PRAGMA user_version").fetchone()[0] == 3:
                        statement = ""
                        for line in MIGRATION_4.splitlines(keepends=True):
                            statement += line
                            if sqlite3.complete_statement(statement):
                                db.execute(statement)
                                statement = ""
            if db.execute("PRAGMA user_version").fetchone()[0] == 4:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("PRAGMA user_version").fetchone()[0] == 4:
                        statement = ""
                        for line in MIGRATION_5.splitlines(keepends=True):
                            statement += line
                            if sqlite3.complete_statement(statement):
                                db.execute(statement)
                                statement = ""
            if db.execute("PRAGMA user_version").fetchone()[0] == 5:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if db.execute("PRAGMA user_version").fetchone()[0] == 5:
                        statement = ""
                        for line in MIGRATION_6.splitlines(keepends=True):
                            statement += line
                            if sqlite3.complete_statement(statement):
                                db.execute(statement)
                                statement = ""
            if db.execute("PRAGMA user_version").fetchone()[0] != 6:
                raise sqlite3.DatabaseError("unsupported schema")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                if deadline is not None and monotonic() >= deadline:
                    raise TimeoutError("deadline")
                yield db
                if deadline is not None and monotonic() >= deadline:
                    raise TimeoutError("deadline")

    def ready(self) -> None:
        with self.connect() as db:
            db.execute("""SELECT a.token_hash, c.payload, p.version, t.timestamp, r.payload
                          FROM applications a, config_versions c, active_configs p,
                               telemetry t, replay_inputs r LIMIT 0""")

    def register(self, registration: Registration) -> Registered:
        app = Registered(app_id=str(uuid4()), app_token=secrets.token_urlsafe(32))
        initial = Config(version=1, parent_version=None, applied_by="bootstrap")
        with self.connect(write=True) as db:
            inserted = db.execute(
                "INSERT INTO applications VALUES (?, ?, ?) ON CONFLICT(name) DO NOTHING",
                (app.app_id, registration.name, digest(app.app_token)),
            )
            if not inserted.rowcount:
                raise Conflict("duplicate_app")
            db.execute("INSERT INTO config_versions VALUES (?, 1, NULL, ?)",
                       (app.app_id, initial.model_dump_json()))
            db.execute("INSERT INTO active_configs VALUES (?, 1)", (app.app_id,))
        return app

    def authorized(self, app_id: str, token: str) -> bool:
        with self.connect() as db:
            row = db.execute("SELECT token_hash FROM applications WHERE app_id = ?",
                             (app_id,)).fetchone()
            return row is not None and secrets.compare_digest(row[0], digest(token))

    def active(self, app_id: str) -> Config:
        with self.connect() as db:
            row = db.execute("""SELECT payload FROM config_versions
                                JOIN active_configs USING(app_id, version)
                                WHERE app_id = ?""", (app_id,)).fetchone()
            if row is None:
                raise sqlite3.DatabaseError("missing active version")
            return Config.model_validate_json(row[0])

    def history(self, app_id: str) -> list[Config]:
        with self.connect() as db:
            return [Config.model_validate_json(row[0]) for row in db.execute(
                "SELECT payload FROM config_versions WHERE app_id = ? ORDER BY version", (app_id,)
            )]

    def restore(self, app_id: str, expected: int, previous: int) -> Config:
        if not 1 <= previous < expected:
            raise Conflict("invalid_restore")
        with self.connect() as db:
            row = db.execute("SELECT payload FROM config_versions WHERE app_id = ? AND version = ?",
                             (app_id, previous)).fetchone()
            if row is None:
                raise Conflict("unknown_config")
            source = Config.model_validate_json(row[0])
        settings = Settings.model_validate(source.model_dump(include=set(Settings.model_fields)))
        return self._advance(app_id, expected, settings, rollback=True)

    def update(self, app_id: str, expected: int, settings: Settings) -> Config:
        return self._advance(app_id, expected, settings, rollback=False)

    def _advance(self, app_id: str, expected: int, settings: Settings, *, rollback: bool) -> Config:
        new = Config(**settings.model_dump(), version=expected + 1, parent_version=expected,
                     applied_by="rollback" if rollback else "operator")
        with self.connect(write=True) as db:
            current = db.execute("SELECT version FROM active_configs WHERE app_id = ?",
                                 (app_id,)).fetchone()
            if current != (expected,):
                raise Conflict("stale_version")
            db.execute("INSERT INTO config_versions VALUES (?, ?, ?, ?)",
                       (app_id, new.version, expected, new.model_dump_json()))
            changed = db.execute("""UPDATE active_configs SET version = ?
                                    WHERE app_id = ? AND version = ?""",
                                 (new.version, app_id, expected))
            if not changed.rowcount:
                raise Conflict("stale_version")
        return new

    def save_replay(self, replay: Replay) -> None:
        from .models import RagInput
        if isinstance(replay.input, RagInput):
            from .replay.target import TargetAdapterBridge
            try:
                adapter = TargetAdapterBridge()
            except (ImportError, OSError, ValueError, KeyError):
                raise Conflict("target_adapter_unavailable") from None
            adapter.fixture(replay.input)
        with self.connect(write=True) as db:
            inserted = db.execute(
                "INSERT INTO replay_inputs VALUES (?, ?, ?) ON CONFLICT(app_id, replay_case_id) DO NOTHING",
                (replay.app_id, replay.replay_case_id, replay.input.model_dump_json()),
            )
            if not inserted.rowcount:
                raise Conflict("duplicate_replay")

    def ingest(self, event: Event) -> None:
        with self.connect(write=True) as db:
            if not db.execute("SELECT 1 FROM config_versions WHERE app_id = ? AND version = ?",
                              (event.app_id, event.config_version)).fetchone():
                raise Conflict("unknown_config")
            if event.replay_case_id and not db.execute(
                "SELECT 1 FROM replay_inputs WHERE app_id = ? AND replay_case_id = ?",
                (event.app_id, event.replay_case_id),
            ).fetchone():
                raise Conflict("unknown_replay")
            # Fixed-width fractions keep the index chronologically sortable.
            timestamp = datetime.fromisoformat(event.timestamp).isoformat(timespec="microseconds")
            inserted = db.execute(
                "INSERT INTO telemetry VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(app_id, event_id) DO NOTHING",
                (event.app_id, event.event_id, timestamp, event.config_version,
                 event.replay_case_id, event.model_dump_json()),
            )
            if not inserted.rowcount:
                raise Conflict("duplicate_event")

    def events(self, app_id: str, limit: int, offset: int) -> list[Event]:
        with self.connect() as db:
            return [Event.model_validate_json(row[0]) for row in db.execute(
                """SELECT payload FROM telemetry WHERE app_id = ?
                   ORDER BY timestamp DESC, event_id DESC LIMIT ? OFFSET ?""",
                (app_id, limit, offset),
            )]
