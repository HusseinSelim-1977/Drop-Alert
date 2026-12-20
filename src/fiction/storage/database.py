from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

from fiction.storage import migrations


class Database:
    """SQLite database wrapper.

    Thread-safety note: connections and operations are guarded by a lock, making
    this class safe for concurrent use from multiple threads within the same
    process. For heavy concurrent workloads prefer separate connections per
    worker.
    """

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    def connect(self) -> Database:
        with self._lock:
            if self._conn is not None:
                return self
            conn = sqlite3.connect(self.path, check_same_thread=False)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys = ON")
                conn.execute("PRAGMA busy_timeout = 5000")
                if self.path != ":memory:":
                    conn.execute("PRAGMA journal_mode = WAL")
            except Exception:
                conn.close()
                raise
            self._conn = conn
        return self

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> Database:
        self.connect()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def migrate(self) -> int:
        self.connect()
        with self._lock:
            return migrations.apply(self.conn)

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> sqlite3.Cursor:
        self.connect()
        with self._lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def fetchone(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> sqlite3.Row | None:
        self.connect()
        with self._lock:
            cur = self.conn.execute(sql, params)
            return cur.fetchone()

    def fetchall(self, sql: str, params: tuple[Any, ...] | list[Any] = ()) -> list[sqlite3.Row]:
        self.connect()
        with self._lock:
            cur = self.conn.execute(sql, params)
            return list(cur.fetchall())
