from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from typing import Any

from fiction.models.events import Event
from fiction.models.sessions import Session, SessionState
from fiction.storage.database import Database


def _enum_value(value: Any) -> Any:
    return value.value if hasattr(value, "value") else value


def _json_dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _json_loads(value: str | None) -> Any:
    if value is None:
        return None
    return json.loads(value)


def _maybe_json(value: str) -> Any:
    if not isinstance(value, str) or value[:1] not in "{[":
        return value
    try:
        return _json_loads(value)
    except (TypeError, ValueError):
        return value


def _session_from_row(row: Any) -> Session:
    data = {
        "id": row["id"],
        "application": row["application"],
        "state": row["state"],
        "updated_at": float(row["updated_at"]),
        "detail": row["detail"],
    }
    if isinstance(data["detail"], str) and data["detail"][:1] in "{[":
        data["detail"] = _maybe_json(data["detail"])
    # Try common constructor shapes while staying compatible with model.
    try:
        state = SessionState(data["state"])
    except Exception:
        state = data["state"]
    try:
        return Session(
            id=data["id"],
            application=data["application"],
            state=state,
            updated_at=data["updated_at"],
            detail=data["detail"],
        )
    except TypeError:
        pass
    try:
        return Session(**{**data, "state": state})
    except Exception:
        # Last resort: construct without validation assumptions.
        obj = Session.__new__(Session)
        for k, v in {**data, "state": state}.items():
            setattr(obj, k, v)
        return obj


def _event_from_row(row: Any) -> Event:
    try:
        payload = _json_loads(row["payload"])
    except (TypeError, ValueError):
        payload = row["payload"]
    created_at = float(row["created_at"])
    base = {
        "name": row["name"],
        "source": row["source"],
        "payload": payload,
    }
    candidates = (
        {**base, "timestamp": created_at},
        {**base, "created_at": created_at},
        {**base, "id": row["id"], "timestamp": created_at},
        {**base, "id": row["id"], "created_at": created_at},
    )
    for kwargs in candidates:
        try:
            return Event(**kwargs)
        except TypeError:
            continue
    return Event(**base)


class SessionRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def save(self, session: Session) -> None:
        detail = getattr(session, "detail", None)
        if isinstance(detail, (dict, list)):
            detail = _json_dumps(detail)
        self.db.execute(
            """
            INSERT INTO sessions (id, application, state, updated_at, detail)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                application = excluded.application,
                state = excluded.state,
                updated_at = excluded.updated_at,
                detail = excluded.detail
            """,
            (
                session.id,
                session.application,
                str(_enum_value(session.state)),
                float(session.updated_at),
                detail,
            ),
        )

    def get(self, id: str) -> Session | None:
        row = self.db.fetchone("SELECT * FROM sessions WHERE id = ?", (id,))
        return _session_from_row(row) if row else None

    def list(self) -> list[Session]:
        rows = self.db.fetchall("SELECT * FROM sessions ORDER BY updated_at DESC, id ASC")
        return [_session_from_row(r) for r in rows]

    def delete(self, id: str) -> bool:
        cur = self.db.execute("DELETE FROM sessions WHERE id = ?", (id,))
        return cur.rowcount > 0


class EventRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def append(self, event: Event) -> int:
        ts = getattr(event, "timestamp", None)
        if ts is None:
            ts = getattr(event, "created_at", 0.0)
        created_at = float(ts if ts is not None else 0.0)
        cur = self.db.execute(
            """
            INSERT INTO events (name, source, payload, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                getattr(event, "name", ""),
                getattr(event, "source", ""),
                _json_dumps(getattr(event, "payload", None)),
                created_at,
            ),
        )
        lastrowid = cur.lastrowid
        return int(lastrowid) if lastrowid is not None else 0

    def recent(self, limit: int = 100) -> list[Event]:
        rows = self.db.fetchall(
            "SELECT * FROM events ORDER BY created_at DESC, id DESC LIMIT ?",
            (int(limit),),
        )
        return [_event_from_row(r) for r in rows]

    def count(self) -> int:
        row = self.db.fetchone("SELECT COUNT(*) AS c FROM events")
        return int(row["c"]) if row else 0


class WorkflowRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _definition(value: Any) -> str:
        if isinstance(value, str):
            return value
        if is_dataclass(value) and not isinstance(value, type):
            value = asdict(value)
        return _json_dumps(value)

    def save(self, workflow: Any) -> None:
        if isinstance(workflow, type):
            raise TypeError("workflow must be an instance, not a class")
        if isinstance(workflow, Mapping):
            data = dict(workflow)
        elif is_dataclass(workflow) and not isinstance(workflow, type):
            data = asdict(workflow)
        else:
            workflow_obj: Any = workflow
            data = {
                "id": workflow_obj.id,
                "definition": workflow_obj.definition,
                "state": workflow_obj.state,
                "updated_at": workflow_obj.updated_at,
            }
        self.db.execute(
            """
            INSERT INTO workflows (id, definition, state, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                definition = excluded.definition,
                state = excluded.state,
                updated_at = excluded.updated_at
            """,
            (
                data["id"],
                self._definition(data["definition"]),
                str(_enum_value(data["state"])),
                float(data["updated_at"]),
            ),
        )

    def get(self, id: str) -> dict[str, Any] | None:
        row = self.db.fetchone("SELECT * FROM workflows WHERE id = ?", (id,))
        if not row:
            return None
        definition = _maybe_json(row["definition"])
        return {
            "id": row["id"],
            "definition": definition,
            "state": row["state"],
            "updated_at": float(row["updated_at"]),
        }

    def list(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall("SELECT * FROM workflows ORDER BY updated_at DESC, id ASC")
        result = []
        for row in rows:
            definition = _maybe_json(row["definition"])
            result.append(
                {
                    "id": row["id"],
                    "definition": definition,
                    "state": row["state"],
                    "updated_at": float(row["updated_at"]),
                }
            )
        return result
