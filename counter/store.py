"""The effect ledger: every world-changing action is recorded once."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional


def _json(value: Any) -> str:
    try:
        return json.dumps(value, sort_keys=True, default=str)
    except TypeError:
        return json.dumps(str(value))


def _unjson(value: Optional[str], default: Any = None) -> Any:
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return value


class Store:
    """A tiny SQLite store that survives restarts and also works in memory."""

    def __init__(self, path: Optional[str] = None):
        self.path = path
        if path and path != ":memory:":
            folder = os.path.dirname(os.path.abspath(path))
            if folder:
                os.makedirs(folder, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path or ":memory:", timeout=30, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS effects (
                idempotency_key TEXT PRIMARY KEY,
                amount_cents INTEGER NOT NULL,
                action TEXT NOT NULL,
                data TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS runs (
                run_key TEXT PRIMARY KEY,
                ticket_id TEXT,
                status TEXT NOT NULL,
                summary TEXT NOT NULL,
                decision TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS approvals (
                approval_id TEXT PRIMARY KEY,
                ticket_id TEXT,
                subject TEXT,
                amount_cents INTEGER,
                status TEXT,
                data TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        self._db.execute("""
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        self._db.commit()

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _effect_row(row: sqlite3.Row) -> Dict[str, Any]:
        data = _unjson(row["data"], {})
        return {
            "idempotency_key": row["idempotency_key"],
            "amount_cents": row["amount_cents"],
            "action": row["action"],
            "data": data,
            "created_at": row["created_at"],
        }

    def add_effect(self, idempotency_key: str, amount_cents: int, action: str,
                   data: Any = None) -> Dict[str, Any]:
        """Record an effect, returning the first record for this key."""
        with self._lock:
            existing = self._db.execute(
                "SELECT * FROM effects WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                return self._effect_row(existing)
            self._db.execute(
                "INSERT INTO effects "
                "(idempotency_key, amount_cents, action, data, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (idempotency_key, int(amount_cents), action, _json(data or {}),
                 self._now()),
            )
            self._db.commit()
            row = self._db.execute(
                "SELECT * FROM effects WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return self._effect_row(row)

    def effect(self, idempotency_key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM effects WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return self._effect_row(row) if row is not None else None

    def effects_for(self, action: Optional[str] = None) -> list:
        with self._lock:
            if action is None:
                rows = self._db.execute(
                    "SELECT * FROM effects ORDER BY created_at, idempotency_key"
                ).fetchall()
            else:
                rows = self._db.execute(
                    "SELECT * FROM effects WHERE action = ? "
                    "ORDER BY created_at, idempotency_key", (action,)
                ).fetchall()
            return [self._effect_row(row) for row in rows]

    def run(self, run_key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM runs WHERE run_key = ?", (run_key,)
            ).fetchone()
            if row is None:
                return None
            return {
                "run_key": row["run_key"],
                "ticket_id": row["ticket_id"],
                "status": row["status"],
                "summary": row["summary"],
                "decision": _unjson(row["decision"], {}),
                "updated_at": row["updated_at"],
            }

    def put_run(self, run_key: str, status: str, summary: str,
                decision: Any = None, ticket_id: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            current = self._db.execute(
                "SELECT ticket_id FROM runs WHERE run_key = ?", (run_key,)
            ).fetchone()
            ticket = ticket_id if ticket_id is not None else (
                current["ticket_id"] if current is not None else None
            )
            self._db.execute(
                "INSERT INTO runs (run_key, ticket_id, status, summary, decision, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(run_key) DO UPDATE SET "
                "ticket_id=excluded.ticket_id, status=excluded.status, "
                "summary=excluded.summary, decision=excluded.decision, "
                "updated_at=excluded.updated_at",
                (run_key, ticket, status, summary, _json(decision or {}), self._now()),
            )
            self._db.commit()
            return self.run(run_key)  # type: ignore[return-value]

    def approval(self, approval_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            if row is None:
                return None
            return {
                "approval_id": row["approval_id"],
                "ticket_id": row["ticket_id"],
                "subject": row["subject"],
                "amount_cents": row["amount_cents"],
                "status": row["status"],
                "data": _unjson(row["data"], {}),
                "updated_at": row["updated_at"],
            }

    def put_approval(self, approval_id: str, data: Any, ticket_id: Optional[str] = None,
                     subject: Optional[str] = None, amount_cents: Optional[int] = None,
                     status: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            self._db.execute(
                "INSERT INTO approvals "
                "(approval_id, ticket_id, subject, amount_cents, status, data, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(approval_id) DO UPDATE SET "
                "ticket_id=excluded.ticket_id, subject=excluded.subject, "
                "amount_cents=excluded.amount_cents, status=excluded.status, "
                "data=excluded.data, updated_at=excluded.updated_at",
                (approval_id, ticket_id, subject, amount_cents, status, _json(data),
                 self._now()),
            )
            self._db.commit()
            return self.approval(approval_id)  # type: ignore[return-value]

    def set_meta(self, key: str, value: Any) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, _json(value)),
            )
            self._db.commit()

    def get_meta(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM meta WHERE key = ?", (key,)
            ).fetchone()
            return _unjson(row["value"], default) if row is not None else default

    def close(self) -> None:
        with self._lock:
            self._db.close()
