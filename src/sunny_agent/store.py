"""SQLite store for tasks, the audit trail and approvals (FR-008, FR-009, SEC-007).

One file, WAL mode, opened per call site with short transactions so a crash
leaves a consistent database. Screenshots are files on disk; only their paths
are stored here.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sunny_common.redaction import redact
from sunny_common.states import TaskState, can_transition

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    origin TEXT NOT NULL,
    title TEXT NOT NULL,
    state TEXT NOT NULL,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    task_id TEXT,
    kind TEXT NOT NULL,
    tool TEXT,
    data TEXT
);
CREATE INDEX IF NOT EXISTS events_task ON events(task_id, seq);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    task_id TEXT,
    tool TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT
);
"""


class InvalidTransition(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    # -- tasks -------------------------------------------------------------

    def create_task(self, title: str, origin: str = "user") -> str:
        task_id = uuid.uuid4().hex[:12]
        now = _now()
        with self._connect() as db:
            db.execute(
                "INSERT INTO tasks (id, created_at, updated_at, origin, title, state) VALUES (?,?,?,?,?,?)",
                (task_id, now, now, origin, redact(title), TaskState.QUEUED.value),
            )
        self.log(task_id, "task_created", data={"origin": origin})
        return task_id

    def set_state(self, task_id: str, new: TaskState, detail: str | None = None) -> None:
        with self._connect() as db:
            row = db.execute("SELECT state FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                raise KeyError(task_id)
            current = TaskState(row["state"])
            if not can_transition(current, new):
                raise InvalidTransition(f"{current.value} -> {new.value}")
            db.execute(
                "UPDATE tasks SET state = ?, updated_at = ?, detail = ? WHERE id = ?",
                (new.value, _now(), redact(detail) if detail else None, task_id),
            )
        self.log(task_id, "state", data={"from": current.value, "to": new.value, "detail": detail})

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None

    def list_tasks(self, include_final: bool = True, limit: int = 50) -> list[dict[str, Any]]:
        query = "SELECT * FROM tasks"
        if not include_final:
            query += " WHERE state NOT IN ('completed', 'failed', 'cancelled')"
        query += " ORDER BY created_at DESC LIMIT ?"
        with self._connect() as db:
            return [dict(r) for r in db.execute(query, (limit,))]

    def recover_after_restart(self) -> list[str]:
        """Mark tasks that were mid-run when the process died as failed (never re-run silently)."""
        interrupted = [
            t["id"]
            for t in self.list_tasks(include_final=False, limit=10_000)
            if t["state"] == TaskState.RUNNING.value
        ]
        for task_id in interrupted:
            self.set_state(task_id, TaskState.FAILED, "Interrupted by a restart")
        return interrupted

    # -- audit -------------------------------------------------------------

    def log(self, task_id: str | None, kind: str, tool: str | None = None, data: Any = None) -> int:
        text = redact(json.dumps(data, default=str)) if data is not None else None
        with self._connect() as db:
            cur = db.execute(
                "INSERT INTO events (at, task_id, kind, tool, data) VALUES (?,?,?,?,?)",
                (_now(), task_id, kind, tool, text),
            )
            return int(cur.lastrowid)

    def events(self, task_id: str | None = None, after: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        with self._connect() as db:
            if task_id is None:
                rows = db.execute("SELECT * FROM events WHERE seq > ? ORDER BY seq LIMIT ?", (after, limit))
            else:
                rows = db.execute(
                    "SELECT * FROM events WHERE task_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                    (task_id, after, limit),
                )
            return [dict(r) for r in rows]

    def last_event(self, task_id: str, kind: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM events WHERE task_id = ? AND kind = ? ORDER BY seq DESC LIMIT 1", (task_id, kind)
            ).fetchone()
        return dict(row) if row else None

    def record_approval(
        self, task_id: str | None, tool: str, fingerprint: str, decision: str, reason: str | None = None
    ) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO approvals (at, task_id, tool, fingerprint, decision, reason) VALUES (?,?,?,?,?,?)",
                (_now(), task_id, tool, fingerprint, decision, redact(reason) if reason else None),
            )
        self.log(task_id, "approval", tool=tool, data={"decision": decision, "reason": reason})

    def purge_events_older_than(self, days: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        with self._connect() as db:
            cur = db.execute("DELETE FROM events WHERE at < ?", (cutoff,))
            return cur.rowcount
