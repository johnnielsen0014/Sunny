"""SQLite job store for the worker (survives restarts; jobs never re-run silently)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from sunny_common.redaction import redact
from sunny_common.states import TaskState, can_transition

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    repo TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    instructions TEXT NOT NULL,
    state TEXT NOT NULL,
    branch TEXT,
    pr_url TEXT,
    result TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS job_logs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    at TEXT NOT NULL,
    line TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS job_logs_job ON job_logs(job_id, seq);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self, idempotency_key: str, repo: str, base_branch: str, instructions: str) -> tuple[str, bool]:
        """Returns (job_id, created). Re-sending the same key returns the existing job."""
        with self._db() as db:
            row = db.execute("SELECT id FROM jobs WHERE idempotency_key = ?", (idempotency_key,)).fetchone()
            if row:
                return row["id"], False
            job_id = uuid.uuid4().hex[:12]
            now = _now()
            db.execute(
                "INSERT INTO jobs (id, idempotency_key, created_at, updated_at, repo, base_branch, instructions, state)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (job_id, idempotency_key, now, now, repo, base_branch, instructions, TaskState.QUEUED.value),
            )
        return job_id, True

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return None
        job = dict(row)
        job["result"] = json.loads(job["result"]) if job["result"] else None
        return job

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id, created_at, updated_at, repo, state, branch, pr_url, detail FROM jobs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def next_queued(self) -> dict[str, Any] | None:
        with self._db() as db:
            row = db.execute("SELECT id FROM jobs WHERE state = 'queued' ORDER BY created_at LIMIT 1").fetchone()
        return self.get(row["id"]) if row else None

    def set_state(self, job_id: str, new: TaskState, detail: str | None = None, **fields: Any) -> None:
        allowed = {"branch", "pr_url", "result"}
        if set(fields) - allowed:
            raise ValueError(f"Unknown fields {set(fields) - allowed}")
        with self._db() as db:
            row = db.execute("SELECT state FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            current = TaskState(row["state"])
            if current != new and not can_transition(current, new):
                raise ValueError(f"{current.value} -> {new.value}")
            sets = ["state = ?", "updated_at = ?", "detail = ?"]
            values: list[Any] = [new.value, _now(), redact(detail) if detail else None]
            for k, v in fields.items():
                sets.append(f"{k} = ?")
                values.append(json.dumps(v) if k == "result" else v)
            db.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?", (*values, job_id))

    def recover_after_restart(self) -> list[str]:
        with self._db() as db:
            ids = [r["id"] for r in db.execute("SELECT id FROM jobs WHERE state = 'running'")]
        for job_id in ids:
            self.set_state(job_id, TaskState.FAILED, "Interrupted by a worker restart")
        return ids

    def log(self, job_id: str, line: str) -> None:
        with self._db() as db:
            db.execute("INSERT INTO job_logs (job_id, at, line) VALUES (?,?,?)", (job_id, _now(), redact(line)[:4000]))

    def logs(self, job_id: str, after: int = 0, limit: int = 1000) -> list[dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT seq, at, line FROM job_logs WHERE job_id = ? AND seq > ? ORDER BY seq LIMIT ?",
                (job_id, after, limit),
            ).fetchall()
        return [dict(r) for r in rows]
