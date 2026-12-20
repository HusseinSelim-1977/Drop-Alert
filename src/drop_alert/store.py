"""SQLite persistence: orders, idempotency, users, secrets and audit.

SQLite is used exactly as required: no database server.  Every public method is
thread-safe.  Async callers should use ``asyncio.to_thread`` instead of calling
these methods from the event loop for large operations.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from .errors import ErrorCode
from .models import AppSpec, ChallengeKind, DeliveryResult, DeliveryStatus, Order, Role, User

SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS app_state (
    app_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '1',
    enabled INTEGER NOT NULL DEFAULT 1,
    paused INTEGER NOT NULL DEFAULT 0,
    healthy INTEGER NOT NULL DEFAULT 1,
    unhealthy_reason TEXT NOT NULL DEFAULT '',
    last_poll_at REAL,
    last_start_at REAL,
    last_stop_at REAL,
    last_transaction_at REAL,
    container_state TEXT NOT NULL DEFAULT 'stopped',
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    buyer_user_id TEXT NOT NULL,
    token_amount INTEGER NOT NULL,
    confirmed INTEGER NOT NULL,
    status TEXT NOT NULL,
    error_code INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    result_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_orders_app ON orders(application_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status, updated_at DESC);
CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY,
    role TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    invited_by INTEGER
);
CREATE TABLE IF NOT EXISTS credentials (
    app_id TEXT PRIMARY KEY,
    ciphertext BLOB NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS order_keys (
    app_id TEXT PRIMARY KEY,
    ciphertext BLOB NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit(timestamp DESC);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    sent_at REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_pending ON alerts(sent_at, id);
CREATE TABLE IF NOT EXISTS challenges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    app_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    prompt TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    answered_by INTEGER,
    answered_at REAL
);
CREATE INDEX IF NOT EXISTS idx_challenges_pending ON challenges(status, expires_at);
CREATE TABLE IF NOT EXISTS invites (
    code TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    created_by INTEGER NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_by INTEGER
);
CREATE TABLE IF NOT EXISTS journal (
    order_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    updated_at REAL NOT NULL
);
"""


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def _rows(rows: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


class Store:
    def __init__(self, path: str) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        parent = Path(self.path).parent
        parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(SCHEMA)
        with self._lock:
            count = self._db.execute("SELECT COUNT(*) FROM schema_meta").fetchone()[0]
            if not count:
                self._db.execute("INSERT INTO schema_meta(version) VALUES (1)")
            self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, params)
            self._db.commit()
            return cur

    def _one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            return _row(self._db.execute(sql, params).fetchone())

    def _many(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            return _rows(self._db.execute(sql, params).fetchall())

    # -- applications -------------------------------------------------
    def upsert_app(self, app: AppSpec) -> None:
        now = time.time()
        self._execute(
            """INSERT INTO app_state(app_id,name,version,enabled,updated_at)
               VALUES(?,?,?,?,?)
               ON CONFLICT(app_id) DO UPDATE SET
                 name=excluded.name, version=excluded.version,
                 enabled=excluded.enabled, updated_at=excluded.updated_at""",
            (app.app_id, app.name, app.version, int(app.enabled), now),
        )

    def app_state(self, app_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM app_state WHERE app_id=?", (app_id,))

    def app_states(self) -> list[dict[str, Any]]:
        return self._many("SELECT * FROM app_state ORDER BY app_id")

    def set_app_paused(self, app_id: str, paused: bool) -> None:
        self._execute(
            "UPDATE app_state SET paused=?, updated_at=? WHERE app_id=?",
            (int(paused), time.time(), app_id),
        )

    def set_app_health(self, app_id: str, healthy: bool, reason: str = "") -> None:
        self._execute(
            "UPDATE app_state SET healthy=?, unhealthy_reason=?, updated_at=? WHERE app_id=?",
            (int(healthy), reason[:500], time.time(), app_id),
        )

    def set_container_state(self, app_id: str, state: str) -> None:
        now = time.time()
        column = "last_start_at" if state == "running" else "last_stop_at"
        self._execute(
            f"UPDATE app_state SET container_state=?, {column}=?, updated_at=? WHERE app_id=?",
            (state, now, now, app_id),
        )

    def touch_poll(self, app_id: str) -> None:
        self._execute("UPDATE app_state SET last_poll_at=? WHERE app_id=?", (time.time(), app_id))

    # -- users --------------------------------------------------------
    def add_user(self, telegram_id: int, role: Role | str, name: str = "", invited_by: int | None = None) -> None:
        role = Role.parse(role)
        self._execute(
            """INSERT INTO users(telegram_id,role,name,created_at,invited_by)
               VALUES(?,?,?,?,?)
               ON CONFLICT(telegram_id) DO UPDATE SET role=excluded.role,name=excluded.name""",
            (int(telegram_id), role.value, name[:200], time.time(), invited_by),
        )

    def get_user(self, telegram_id: int) -> User | None:
        row = self._one("SELECT * FROM users WHERE telegram_id=?", (int(telegram_id),))
        if not row:
            return None
        return User(int(row["telegram_id"]), Role(row["role"]), row["name"], row["created_at"])

    def list_users(self) -> list[dict[str, Any]]:
        return self._many("SELECT * FROM users ORDER BY created_at")

    def remove_user(self, telegram_id: int) -> bool:
        cur = self._execute("DELETE FROM users WHERE telegram_id=?", (int(telegram_id),))
        return cur.rowcount > 0

    def owner_exists(self) -> bool:
        return bool(self._one("SELECT 1 AS ok FROM users WHERE role='owner' LIMIT 1"))

    # -- settings and audit ------------------------------------------
    def get_setting(self, key: str, default: str = "") -> str:
        row = self._one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self._execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    def audit(self, actor: str, action: str, outcome: str, detail: str = "") -> None:
        self._execute(
            "INSERT INTO audit(timestamp,actor,action,outcome,detail) VALUES(?,?,?,?,?)",
            (time.time(), str(actor)[:200], str(action)[:200], str(outcome)[:200], str(detail)[:1000]),
        )

    def audit_entries(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._many("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (int(limit),))

    # -- encrypted material ------------------------------------------
    def save_credential(self, app_id: str, ciphertext: bytes) -> None:
        self._execute(
            """INSERT INTO credentials(app_id,ciphertext,updated_at) VALUES(?,?,?)
               ON CONFLICT(app_id) DO UPDATE SET ciphertext=excluded.ciphertext,
               updated_at=excluded.updated_at""",
            (app_id, sqlite3.Binary(ciphertext), time.time()),
        )

    def load_credential(self, app_id: str) -> bytes | None:
        row = self._one("SELECT ciphertext FROM credentials WHERE app_id=?", (app_id,))
        return bytes(row["ciphertext"]) if row else None

    def delete_credential(self, app_id: str) -> None:
        self._execute("DELETE FROM credentials WHERE app_id=?", (app_id,))

    def save_order_key(self, app_id: str, ciphertext: bytes) -> None:
        self._execute(
            """INSERT INTO order_keys(app_id,ciphertext,updated_at) VALUES(?,?,?)
               ON CONFLICT(app_id) DO UPDATE SET ciphertext=excluded.ciphertext,
               updated_at=excluded.updated_at""",
            (app_id, sqlite3.Binary(ciphertext), time.time()),
        )

    def load_order_key(self, app_id: str) -> bytes | None:
        row = self._one("SELECT ciphertext FROM order_keys WHERE app_id=?", (app_id,))
        return bytes(row["ciphertext"]) if row else None

    def has_order_key(self, app_id: str) -> bool:
        return self.load_order_key(app_id) is not None

    # -- orders -------------------------------------------------------
    def enqueue_order(self, order: Order) -> str:
        """Insert an order once.  Return 'new', 'duplicate' or 'terminal'."""
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                """INSERT OR IGNORE INTO orders
                   (order_id,application_id,buyer_user_id,token_amount,confirmed,status,
                    error_code,detail,created_at,updated_at,attempts)
                   VALUES(?,?,?,?,?,?,0,'',?,?,0)""",
                (
                    order.order_id,
                    order.application_id,
                    order.buyer_user_id,
                    order.token_amount,
                    int(order.confirmed),
                    DeliveryStatus.PENDING.value,
                    order.created_at,
                    now,
                ),
            )
            self._db.commit()
            if cur.rowcount:
                return "new"
            row = self._db.execute(
                "SELECT status FROM orders WHERE order_id=?", (order.order_id,)
            ).fetchone()
            state = DeliveryStatus(row["status"]) if row else DeliveryStatus.PENDING
            if state in {DeliveryStatus.DELIVERED, DeliveryStatus.FAILED, DeliveryStatus.NEEDS_REVIEW}:
                return "terminal"
            return "duplicate"

    def claim_order(self, order_id: str) -> bool:
        """Atomically move PENDING to PROCESSING.  Never re-claims UNKNOWN."""
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "UPDATE orders SET status=?, attempts=attempts+1, updated_at=? "
                "WHERE order_id=? AND status=?",
                (
                    DeliveryStatus.PROCESSING.value,
                    now,
                    order_id,
                    DeliveryStatus.PENDING.value,
                ),
            )
            self._db.commit()
            return cur.rowcount == 1

    def finish_order(self, order_id: str, result: DeliveryResult) -> None:
        status = result.status
        if status == DeliveryStatus.UNKNOWN:
            status = DeliveryStatus.NEEDS_REVIEW
        self._execute(
            """UPDATE orders SET status=?,error_code=?,detail=?,result_json=?,updated_at=?
               WHERE order_id=?""",
            (
                status.value,
                int(result.error_code),
                result.detail[:1000],
                json.dumps(
                    {
                        "status": status.value,
                        "error_code": int(result.error_code),
                        "detail": result.detail[:1000],
                        "screenshot_path": result.screenshot_path,
                    },
                    separators=(",", ":"),
                ),
                time.time(),
                order_id,
            ),
        )

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM orders WHERE order_id=?", (order_id,))

    def orders(
        self,
        status: str | None = None,
        app_id: str | None = None,
        error_code: int | None = None,
        limit: int = 20,
        order_id: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if order_id:
            clauses.append("order_id=?")
            params.append(order_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        if app_id:
            clauses.append("application_id=?")
            params.append(app_id)
        if error_code is not None:
            clauses.append("error_code=?")
            params.append(int(error_code))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(max(1, min(int(limit), 200)))
        return self._many(
            f"SELECT * FROM orders{where} ORDER BY updated_at DESC LIMIT ?", tuple(params)
        )

    def recover_interrupted(self) -> list[str]:
        """Mark orders interrupted by a crash as NEEDS_REVIEW (never retry).

        Any order that was PROCESSING when the process died, or that was
        waiting on a human challenge (the in-memory automation is gone after a
        restart), cannot be resumed safely.  Both become NEEDS_REVIEW and their
        pending challenges are expired so they cannot be answered later.
        """
        now = time.time()
        with self._lock:
            rows = self._db.execute(
                "SELECT order_id FROM orders WHERE status IN (?,?)",
                (DeliveryStatus.PROCESSING.value, DeliveryStatus.NEEDS_HUMAN.value),
            ).fetchall()
            ids = [row["order_id"] for row in rows]
            # Defensive: an order that durably reached the point of no return but
            # never wrote a final state must also be reviewed, never resumed.
            journal_rows = self._db.execute(
                "SELECT o.order_id FROM orders o JOIN journal j ON j.order_id=o.order_id "
                "WHERE j.state='about_to_confirm' AND o.status NOT IN (?,?,?)",
                (
                    DeliveryStatus.DELIVERED.value,
                    DeliveryStatus.FAILED.value,
                    DeliveryStatus.NEEDS_REVIEW.value,
                ),
            ).fetchall()
            for row in journal_rows:
                if row["order_id"] not in ids:
                    ids.append(row["order_id"])
            if ids:
                placeholders = ",".join("?" for _ in ids)
                self._db.execute(
                    "UPDATE orders SET status=?, error_code=?, detail=?, updated_at=? "
                    f"WHERE order_id IN ({placeholders})",
                    (
                        DeliveryStatus.NEEDS_REVIEW.value,
                        int(ErrorCode.DELIVERY_UNKNOWN),
                        "The service stopped during delivery; automatic retry is blocked.",
                        now,
                        *ids,
                    ),
                )
                self._db.execute(
                    "UPDATE challenges SET status='expired' "
                    f"WHERE status='pending' AND order_id IN ({placeholders})",
                    tuple(ids),
                )
                self._db.commit()
            return ids

    # -- delivery journal ---------------------------------------------
    def mark_journal(self, order_id: str, state: str) -> None:
        """Durably record a delivery-transaction milestone (e.g. about_to_confirm)."""
        self._execute(
            """INSERT INTO journal(order_id,state,updated_at) VALUES(?,?,?)
               ON CONFLICT(order_id) DO UPDATE SET state=excluded.state,
               updated_at=excluded.updated_at""",
            (order_id, str(state)[:64], time.time()),
        )

    def journal_state(self, order_id: str) -> str | None:
        row = self._one("SELECT state FROM journal WHERE order_id=?", (order_id,))
        return row["state"] if row else None

    # -- challenges ---------------------------------------------------
    def create_challenge(
        self, order_id: str, app_id: str, kind: ChallengeKind, prompt: str, expires_at: float
    ) -> int:
        cur = self._execute(
            """INSERT INTO challenges(order_id,app_id,kind,prompt,status,created_at,expires_at)
               VALUES(?,?,?,?, 'pending', ?, ?)""",
            (order_id, app_id, kind.value, prompt[:1000], time.time(), expires_at),
        )
        return int(cur.lastrowid or 0)

    def get_challenge(self, challenge_id: int) -> dict[str, Any] | None:
        return self._one("SELECT * FROM challenges WHERE id=?", (int(challenge_id),))

    def pending_challenges(self) -> list[dict[str, Any]]:
        return self._many(
            "SELECT * FROM challenges WHERE status='pending' ORDER BY created_at LIMIT 20"
        )

    def pending_challenge_for_order(self, order_id: str) -> dict[str, Any] | None:
        return self._one(
            "SELECT * FROM challenges WHERE order_id=? AND status='pending' "
            "ORDER BY id DESC LIMIT 1",
            (order_id,),
        )

    def answer_challenge(self, challenge_id: int, telegram_id: int) -> bool:
        now = time.time()
        with self._lock:
            cur = self._db.execute(
                "UPDATE challenges SET status='answered',answered_by=?,answered_at=? "
                "WHERE id=? AND status='pending' AND expires_at>?",
                (int(telegram_id), now, int(challenge_id), now),
            )
            self._db.commit()
            return cur.rowcount == 1

    def expire_challenges(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM challenges WHERE status='pending' AND expires_at<=?", (now,)
            ).fetchall()
            self._db.execute(
                "UPDATE challenges SET status='expired' WHERE status='pending' AND expires_at<=?",
                (now,),
            )
            self._db.commit()
            return _rows(rows)

    def expire_challenge(self, challenge_id: int) -> None:
        self._execute(
            "UPDATE challenges SET status='expired' WHERE id=? AND status='pending'",
            (int(challenge_id),),
        )

    # -- alerts -------------------------------------------------------
    def enqueue_alert(self, payload: dict[str, Any]) -> int:
        cur = self._execute(
            "INSERT INTO alerts(created_at,payload) VALUES(?,?)",
            (time.time(), json.dumps(payload, separators=(",", ":"), ensure_ascii=False)),
        )
        return int(cur.lastrowid or 0)

    def pending_alerts(self, limit: int = 20) -> list[dict[str, Any]]:
        return self._many(
            "SELECT * FROM alerts WHERE sent_at IS NULL ORDER BY id LIMIT ?", (int(limit),)
        )

    def mark_alert_sent(self, alert_id: int) -> None:
        self._execute("UPDATE alerts SET sent_at=? WHERE id=?", (time.time(), int(alert_id)))

    def mark_alert_attempt(self, alert_id: int) -> None:
        self._execute("UPDATE alerts SET attempts=attempts+1 WHERE id=?", (int(alert_id),))

    # -- invites ------------------------------------------------------
    def create_invite(self, code: str, role: Role, created_by: int, expires_at: float) -> None:
        self._execute(
            "INSERT INTO invites(code,role,created_by,created_at,expires_at) VALUES(?,?,?,?,?)",
            (code, role.value, int(created_by), time.time(), expires_at),
        )

    def consume_invite(self, code: str, telegram_id: int) -> Role | None:
        now = time.time()
        with self._lock:
            row = self._db.execute("SELECT * FROM invites WHERE code=?", (code,)).fetchone()
            if not row or row["used_by"] is not None or row["expires_at"] <= now:
                return None
            cur = self._db.execute(
                "UPDATE invites SET used_by=? WHERE code=? AND used_by IS NULL",
                (int(telegram_id), code),
            )
            self._db.commit()
            if cur.rowcount != 1:
                return None
            return Role(row["role"])
