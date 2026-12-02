from __future__ import annotations

import sqlite3

import pytest

from fiction.core.exceptions import FictionError
from fiction.models.events import Event
from fiction.models.sessions import Session, SessionState
from fiction.storage.database import Database
from fiction.storage.migrations import MIGRATIONS, SCHEMA_VERSION, apply
from fiction.storage.repositories import EventRepository, SessionRepository, WorkflowRepository


def test_migrations_create_schema_and_record_version(tmp_path):
    db = Database(tmp_path / "fiction.db").connect()
    try:
        assert SCHEMA_VERSION == 1
        assert set(MIGRATIONS) == {1}

        version = db.migrate()

        assert version == SCHEMA_VERSION
        tables = {
            row["name"]
            for row in db.fetchall("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert {"sessions", "events", "workflows", "devices", "schema_version"} <= tables
        row = db.fetchone("SELECT version FROM schema_version")
        assert row is not None and row["version"] == SCHEMA_VERSION
    finally:
        db.close()


def test_migrations_are_idempotent_and_refuse_newer_schema(tmp_path):
    db = Database(tmp_path / "fiction.db").connect()
    try:
        assert db.migrate() == SCHEMA_VERSION
        assert db.migrate() == SCHEMA_VERSION
        row = db.fetchone("SELECT version FROM schema_version")
        assert row is not None and row["version"] == SCHEMA_VERSION
    finally:
        db.close()

    conn = sqlite3.connect(":memory:")
    try:
        assert apply(conn) == SCHEMA_VERSION
        conn.execute("UPDATE schema_version SET version = ?", (SCHEMA_VERSION + 1,))
        conn.commit()
        with pytest.raises(FictionError):
            apply(conn)
    finally:
        conn.close()


def test_database_context_manager(tmp_path):
    path = tmp_path / "context.db"
    with Database(path) as db:
        assert db.migrate() == SCHEMA_VERSION
    with Database(path) as db:
        row = db.fetchone("SELECT version FROM schema_version")
        assert row is not None and row["version"] == SCHEMA_VERSION


def test_session_repository_crud(tmp_path):
    with Database(tmp_path / "sessions.db") as db:
        db.migrate()
        repo = SessionRepository(db)
        session = Session(
            id="s1",
            application="demo",
            state=SessionState.ACTIVE,
            updated_at=100.5,
            detail="first",
        )

        repo.save(session)
        loaded = repo.get("s1")

        assert loaded is not None
        assert loaded.id == "s1"
        assert loaded.application == "demo"
        assert SessionState(loaded.state) is SessionState.ACTIVE
        assert loaded.updated_at == pytest.approx(100.5)
        assert loaded.detail == "first"
        assert [item.id for item in repo.list()] == ["s1"]

        repo.save(
            Session(
                id="s1",
                application="demo",
                state=SessionState.EXPIRED,
                updated_at=200.25,
                detail="second",
            )
        )
        updated = repo.get("s1")
        assert updated is not None
        assert SessionState(updated.state) is SessionState.EXPIRED
        assert updated.detail == "second"

        repo.delete("s1")
        assert repo.get("s1") is None
        assert repo.list() == []


def test_event_repository_append_count_and_json_roundtrip(tmp_path):
    with Database(tmp_path / "events.db") as db:
        db.migrate()
        repo = EventRepository(db)
        payload = {"user": "a@example.com", "nested": {"items": [1, 2, 3]}, "ok": True}

        event_id = repo.append(
            Event(name="test.event", payload=payload, source="unit", timestamp=10.0)
        )

        assert isinstance(event_id, int)
        assert repo.count() == 1
        recent = repo.recent()
        assert len(recent) == 1
        assert recent[0].name == "test.event"
        assert recent[0].source == "unit"
        assert recent[0].payload == payload
        assert recent[0].timestamp == pytest.approx(10.0)


def test_event_repository_recent_orders_newest_first(tmp_path):
    with Database(tmp_path / "events.db") as db:
        db.migrate()
        repo = EventRepository(db)
        for name, timestamp in (("oldest", 1.0), ("newest", 3.0), ("middle", 2.0)):
            repo.append(Event(name=name, payload={}, source="unit", timestamp=timestamp))

        assert [event.name for event in repo.recent(2)] == ["newest", "middle"]
        assert [event.name for event in repo.recent()] == ["newest", "middle", "oldest"]


def test_workflow_repository_crud_and_json_definition(tmp_path):
    with Database(tmp_path / "workflows.db") as db:
        db.migrate()
        repo = WorkflowRepository(db)
        definition = {"steps": [{"name": "login", "timeout": 5}], "retries": 2}

        repo.save(
            {
                "id": "w1",
                "definition": definition,
                "state": "pending",
                "updated_at": 42.0,
            }
        )

        loaded = repo.get("w1")
        assert loaded is not None
        assert loaded["id"] == "w1"
        assert loaded["definition"] == definition
        assert loaded["state"] == "pending"
        assert loaded["updated_at"] == pytest.approx(42.0)
        assert [item["id"] for item in repo.list()] == ["w1"]

        repo.save(
            {
                "id": "w1",
                "definition": {"steps": []},
                "state": "complete",
                "updated_at": 43.0,
            }
        )
        updated = repo.get("w1")
        assert updated is not None
        assert updated["definition"] == {"steps": []}
        assert updated["state"] == "complete"
