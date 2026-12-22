"""Coding jobs that Sunny has sent to Dusk: tracking, monitoring, cancellation and notices.

Dawn coordinates and Dusk does the coding. A job can run far longer than the
conversation that started it, so every job Sunny submits is recorded in
Sunny's own database and followed by ordinary code (no Claude usage):

* A background loop asks Dusk for its job list every few seconds and
  reconciles the records. Losing contact never marks a job failed and never
  resubmits it; the record simply waits until Dusk answers again.
* When a job reaches a final state Sunny writes one notice into the task's
  history and shows it on the page until the owner dismisses it. A
  ``notified`` flag in the database stops restarts from repeating it.
* Cancelling is confirmed: Sunny asks Dusk to cancel, then reports
  "cancelled" only once Dusk's own record says so. Unconfirmed requests are
  sent again when Dusk is reachable. Emergency STOP blocks new submissions
  and asks Dusk to cancel every open job.

Everything that comes from Dusk (summaries, logs, error details) is
untrusted text: it is stored and shown as plain text and labelled as such
when given to Claude.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from claude_agent_sdk import SdkMcpTool, tool

from .coding import UNTRUSTED, WorkerClient, explain, idempotency_key
from .stopflag import StopFlag
from .store import Store

log = logging.getLogger("sunny.coding")

OPEN_STATES = frozenset({"queued", "running"})
FINAL_STATES = frozenset({"completed", "failed", "cancelled", "usage_limit_reached"})
NOT_SENT = "not_sent"
PR_URL = re.compile(r"^https://github\.com/[\w.-]+/[\w.-]+/pull/\d+$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS coding_jobs (
    job_id TEXT PRIMARY KEY,
    task_id TEXT,
    repo TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    title TEXT NOT NULL,
    instructions TEXT NOT NULL,
    idem_key TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    state TEXT NOT NULL,
    detail TEXT,
    branch TEXT,
    last_update TEXT,
    finished_at TEXT,
    tests TEXT,
    pr_url TEXT,
    summary TEXT,
    no_changes INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    cancel_note TEXT,
    contact_error TEXT,
    notified INTEGER NOT NULL DEFAULT 0,
    acknowledged INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS coding_jobs_task ON coding_jobs(task_id);
"""

FIELDS = ("task_id", "repo", "base_branch", "title", "instructions", "idem_key", "submitted_at", "state", "detail",
          "branch", "last_update", "finished_at", "tests", "pr_url", "summary", "no_changes", "cancel_requested",
          "cancel_note", "contact_error", "notified", "acknowledged")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _title(instructions: str) -> str:
    first = next((line.strip() for line in instructions.splitlines() if line.strip()), "Coding job")
    return first[:120]


def tests_outcome(result: dict[str, Any] | None) -> str:
    tests = (result or {}).get("tests") if isinstance(result, dict) else None
    if not isinstance(tests, dict) or not tests.get("ran"):
        return "not_run"
    return "passed" if tests.get("passed") else "failed"


def summary_of(result: dict[str, Any] | None, *, state: str = "", branch: str | None = None,
               pr_url: str | None = None, detail: str | None = None) -> str:
    """Final worker facts supersede Claude's earlier, pre-publication commentary.

    Older workers also return state, branch, PR and test results, so this does
    not require a worker upgrade. Keep Claude's answer for no-change research
    jobs, where there is no later publication result to report.
    """
    if state == "completed" and pr_url:
        tests = {"passed": "Passed", "failed": "FAILED", "not_run": "Not run"}[tests_outcome(result)]
        lines = ["The worker committed and pushed the changes and opened a draft pull request."]
        if branch:
            lines.append(f"Branch: {branch}")
        lines.extend((f"Tests: {tests}", f"Draft pull request: {pr_url}",
                      "Nothing has been merged or deployed."))
        return "\n".join(lines)
    if state in {"failed", "cancelled", "usage_limit_reached"}:
        return str(detail or "")[:4000]
    if not isinstance(result, dict):
        return ""
    claude = result.get("claude")
    text = claude.get("summary") if isinstance(claude, dict) else result.get("summary")
    return str(text or "")[-4000:]


class CodingJobStore:
    def __init__(self, store: Store) -> None:
        self.path = store.path
        with self._connect() as db:
            db.executescript(SCHEMA)
            # Repair cached completion cards from older Sunny versions without
            # contacting Dusk or emitting another completion notification.
            rows = db.execute("SELECT job_id, branch, pr_url, tests FROM coding_jobs "
                              "WHERE state = 'completed' AND pr_url IS NOT NULL").fetchall()
            for row in rows:
                result = {"tests": {"ran": row["tests"] in {"passed", "failed"},
                                    "passed": row["tests"] == "passed"}}
                summary = summary_of(result, state="completed", branch=row["branch"], pr_url=row["pr_url"])
                db.execute("UPDATE coding_jobs SET summary = ? WHERE job_id = ?", (summary, row["job_id"]))

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def insert(self, job_id: str, **f: Any) -> None:
        cols = ["job_id", *f]
        with self._connect() as db:
            db.execute(
                f"INSERT OR IGNORE INTO coding_jobs ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                [job_id, *f.values()],
            )

    def update(self, job_id: str, **f: Any) -> None:
        bad = set(f) - set(FIELDS)
        if bad:
            raise ValueError(f"unknown fields {bad}")
        if not f:
            return
        with self._connect() as db:
            db.execute(f"UPDATE coding_jobs SET {', '.join(k + ' = ?' for k in f)} WHERE job_id = ?", [*f.values(), job_id])

    def rename(self, old: str, new: str) -> None:
        with self._connect() as db:
            db.execute("UPDATE coding_jobs SET job_id = ? WHERE job_id = ?", (new, old))

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM coding_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def list(self, limit: int = 50, task_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as db:
            if task_id:
                rows = db.execute("SELECT * FROM coding_jobs WHERE task_id = ? ORDER BY submitted_at DESC", (task_id,))
            else:
                rows = db.execute("SELECT * FROM coding_jobs ORDER BY submitted_at DESC LIMIT ?", (limit,))
            return [dict(r) for r in rows.fetchall()]

    def open_jobs(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM coding_jobs WHERE state IN ('queued','running') OR (notified = 0 AND state != ?)",
                (NOT_SENT,),
            ).fetchall()
        return [dict(r) for r in rows]


def public(job: dict[str, Any]) -> dict[str, Any]:
    """What the page may see. No instructions body beyond the title; no tokens exist here at all."""
    keys = ("job_id", "task_id", "repo", "base_branch", "title", "submitted_at", "state", "detail", "branch",
            "last_update", "finished_at", "tests", "summary", "no_changes", "cancel_requested", "cancel_note",
            "contact_error", "acknowledged")
    out = {k: job.get(k) for k in keys}
    out["pr_url"] = job["pr_url"] if job.get("pr_url") and PR_URL.match(job["pr_url"]) else None
    return out


class CodingJobs:
    def __init__(self, client: WorkerClient, store: Store, stop: StopFlag, repos: list[str], interval: float = 10.0) -> None:
        self.client = client
        self.store = store
        self.db = CodingJobStore(store)
        self.stop = stop
        self.repos = list(repos)
        self.interval = interval
        self.activity: dict[str, Any] = {"running": None, "queued": None}
        self._lock = asyncio.Lock()

    # -- submission ----------------------------------------------------------------

    async def submit(self, task_id: str | None, repo: str, instructions: str, base_branch: str = "main",
                     retry_of: str | None = None) -> dict[str, Any]:
        """Send a job to Dusk and record it. Raises ValueError for requests Sunny refuses itself."""
        if self.stop.is_set():
            raise ValueError("Emergency stop is active, so no new coding jobs can be sent. Resume first.")
        if repo not in self.repos:
            raise ValueError(f"{repo} is not an allowed repository. Allowed: {', '.join(self.repos) or 'none'}")
        instructions = instructions.strip()
        if not instructions:
            raise ValueError("The instructions are empty")
        key = idempotency_key(repo, base_branch, instructions, task_id or "")
        placeholder = retry_of or f"unsent-{key[:12]}"
        self.db.insert(placeholder, task_id=task_id, repo=repo, base_branch=base_branch, title=_title(instructions),
                       instructions=instructions, idem_key=key, submitted_at=_now(), state=NOT_SENT, notified=1)
        try:
            r = await self.client.submit(repo, base_branch, instructions, key=key)
        except Exception as exc:  # noqa: BLE001
            reason = explain(exc)
            self.db.update(placeholder, detail=reason, contact_error=reason, last_update=_now())
            self.store.log(task_id, "coding_not_sent", data={"job": placeholder, "reason": reason})
            raise ConnectionError(reason) from exc
        job_id = str(r["id"])
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,64}", job_id):
            raise ConnectionError("Dusk returned an unexpected job id")
        if self.db.get(job_id) is None:
            self.db.rename(placeholder, job_id)
        else:  # Dusk already had this job (an idempotent retry): keep the original record
            with contextlib.suppress(Exception):
                self._delete(placeholder)
        self.db.update(job_id, state="queued" if self.db.get(job_id)["state"] == NOT_SENT else self.db.get(job_id)["state"],
                       detail=None, contact_error=None, notified=0, last_update=_now())
        self.store.log(task_id, "coding_job", data={"job": job_id, "repo": repo, "title": _title(instructions),
                                                     "already_sent": not r.get("created", True)})
        job = self.db.get(job_id)
        assert job is not None
        await self._safe_refresh(job_id)
        return self.db.get(job_id) or job

    def _delete(self, job_id: str) -> None:
        with self.db._connect() as db:
            db.execute("DELETE FROM coding_jobs WHERE job_id = ?", (job_id,))

    # -- reconciliation ------------------------------------------------------------

    async def _safe_refresh(self, job_id: str) -> None:
        try:
            await self.refresh(job_id)
        except Exception as exc:  # noqa: BLE001 - lost contact keeps the record as it is
            self.db.update(job_id, contact_error=explain(exc))

    async def refresh(self, job_id: str) -> dict[str, Any]:
        """Fetch one job from Dusk and store what it says."""
        remote = await self.client.job(job_id)
        self._apply(job_id, remote)
        return self.db.get(job_id) or {}

    def _apply(self, job_id: str, remote: dict[str, Any]) -> None:
        local = self.db.get(job_id)
        if local is None:
            return
        state = str(remote.get("state") or local["state"])
        if state not in OPEN_STATES | FINAL_STATES:
            state = local["state"]
        fields: dict[str, Any] = {"state": state, "last_update": _now(), "contact_error": None,
                                  "detail": str(remote.get("detail") or "")[:500] or None,
                                  "branch": remote.get("branch") or local.get("branch")}
        if remote.get("pr_url"):
            fields["pr_url"] = str(remote["pr_url"])[:300]
        if "result" in remote:
            result = remote.get("result")
            fields["tests"] = tests_outcome(result)
            fields["summary"] = summary_of(
                result, state=state, branch=fields["branch"],
                pr_url=remote.get("pr_url") or local.get("pr_url"), detail=fields["detail"],
            ) or None
        if state in FINAL_STATES and not local.get("finished_at"):
            fields["finished_at"] = str(remote.get("updated_at") or _now())
        if state == "completed" and not (remote.get("pr_url") or local.get("pr_url")):
            fields["no_changes"] = 1
        if local.get("cancel_requested") and state == "cancelled":
            fields["cancel_note"] = "Cancellation confirmed by Dusk"
        elif local.get("cancel_requested") and state in FINAL_STATES:
            fields["cancel_note"] = f"Dusk finished the job ({state}) before it could be cancelled"
        self.db.update(job_id, **fields)
        if state in FINAL_STATES:
            self._notify(job_id)

    async def reconcile(self) -> None:
        """One monitoring pass: Dusk's job list, then details for jobs that need them."""
        async with self._lock:
            open_jobs = self.db.open_jobs()
            try:
                listing = (await self.client.jobs()).get("jobs") or []
            except Exception as exc:  # noqa: BLE001
                reason = explain(exc)
                self.activity = {"running": None, "queued": None}
                for j in open_jobs:
                    self.db.update(j["job_id"], contact_error=reason)
                return
            remote = {str(j.get("id")): j for j in listing if isinstance(j, dict)}
            self.activity = {
                "running": sum(1 for j in listing if isinstance(j, dict) and j.get("state") == "running"),
                "queued": sum(1 for j in listing if isinstance(j, dict) and j.get("state") == "queued"),
            }
            for j in open_jobs:
                jid = j["job_id"]
                r = remote.get(jid)
                needs_detail = r is None or r.get("state") in FINAL_STATES or r.get("state") != j["state"]
                if j["cancel_requested"] and (r or {}).get("state") in OPEN_STATES:
                    await self._send_cancel(jid)
                if needs_detail:
                    await self._safe_refresh(jid)
                elif r is not None:
                    self._apply(jid, {k: v for k, v in r.items() if k != "result"})

    async def run(self) -> None:
        while True:
            try:
                await self.reconcile()
            except Exception:  # noqa: BLE001 - monitoring must never stop
                log.exception("Coding job monitoring pass failed")
            await asyncio.sleep(self.interval)

    # -- notices -------------------------------------------------------------------

    def _notify(self, job_id: str) -> None:
        job = self.db.get(job_id)
        if job is None or job["notified"]:
            return
        self.db.update(job_id, notified=1, acknowledged=0)
        self.store.log(job.get("task_id"), "coding_notice", data={"job": job_id, "text": notice_text(job),
                                                                   "untrusted_summary": job.get("summary") or ""})

    def acknowledge(self, job_id: str) -> bool:
        if self.db.get(job_id) is None:
            return False
        self.db.update(job_id, acknowledged=1)
        return True

    # -- cancellation --------------------------------------------------------------

    async def _send_cancel(self, job_id: str) -> str:
        try:
            r = await self.client.cancel(job_id)
        except Exception as exc:  # noqa: BLE001
            note = f"Cancel request not delivered: {explain(exc)} Sunny will try again when Dusk answers."
            self.db.update(job_id, cancel_note=note, contact_error=explain(exc))
            return note
        note = "Cancel requested; waiting for Dusk to confirm" if r.get("cancelled") else "Dusk had nothing to cancel"
        self.db.update(job_id, cancel_note=note)
        return note

    async def cancel(self, job_id: str, wait: float = 10.0) -> dict[str, Any]:
        """Ask Dusk to cancel and wait briefly for its confirmation. Never claims success without it."""
        job = self.db.get(job_id)
        if job is None:
            raise KeyError("Sunny has no record of that job")
        if job["state"] == NOT_SENT:
            self.db.update(job_id, state="cancelled", cancel_note="Never sent to Dusk; dropped", notified=1,
                           finished_at=_now())
            return self.db.get(job_id) or job
        if job["state"] in FINAL_STATES:
            return job
        self.db.update(job_id, cancel_requested=1)
        await self._send_cancel(job_id)
        deadline = asyncio.get_running_loop().time() + wait
        while asyncio.get_running_loop().time() < deadline:
            await self._safe_refresh(job_id)
            current = self.db.get(job_id) or job
            if current["state"] in FINAL_STATES:
                return current
            await asyncio.sleep(0.5)
        return self.db.get(job_id) or job

    async def cancel_for_task(self, task_id: str) -> None:
        for j in self.db.list(task_id=task_id):
            if j["state"] in OPEN_STATES:
                await self.cancel(j["job_id"], wait=0)

    async def cancel_all(self) -> None:
        for j in self.db.open_jobs():
            if j["state"] in OPEN_STATES:
                self.db.update(j["job_id"], cancel_requested=1)
                await self._send_cancel(j["job_id"])

    # -- page ----------------------------------------------------------------------

    def attention(self) -> bool:
        for j in self.db.list(limit=20):
            if j["state"] == "usage_limit_reached" and not j["acknowledged"]:
                return True
            if j["cancel_requested"] and j["state"] in OPEN_STATES and (j.get("cancel_note") or "").startswith("Cancel request not delivered"):
                return True
        return False

    async def logs(self, job_id: str) -> list[dict[str, Any]]:
        if self.db.get(job_id) is None:
            raise KeyError("Sunny has no record of that job")
        data = await self.client.logs(job_id)
        return [{"at": str(l.get("at", "")), "line": str(l.get("line", ""))[:2000]}
                for l in (data.get("logs") or [])[-300:] if isinstance(l, dict)]


def notice_text(job: dict[str, Any]) -> str:
    repo = job["repo"].split("/")[-1].capitalize() if job.get("repo") else "?"
    head = f"Repository: {repo}\nChange: {job['title']}"
    tests = {"passed": "Passed", "failed": "FAILED", "not_run": "Not run"}.get(job.get("tests") or "not_run", "Not run")
    state = job["state"]
    if state == "completed" and job.get("pr_url"):
        lines = ["Dusk has completed the task." if tests != "FAILED" else "Dusk finished the task, but the TESTS FAILED.",
                 head, f"Tests: {tests}", f"Draft pull request: {job['pr_url']}",
                 "The changes are ready for review. Nothing has been merged or deployed."]
    elif state == "completed":
        lines = ["Dusk has finished. It did not change any files, so no pull request was opened.", head]
    elif state == "cancelled":
        lines = ["The job was cancelled on Dusk (confirmed by Dusk).", head]
    elif state == "usage_limit_reached":
        lines = ["Dusk stopped because the Claude plan's usage limit was reached. "
                 "Work so far is on a local branch on Dusk; nothing was pushed.", head]
    else:
        lines = ["Dusk could not finish the job.", head, f"Reason (from Dusk): {job.get('detail') or 'not given'}"]
    return "\n".join(lines)


def describe(job: dict[str, Any]) -> str:
    """Plain facts about a job for Claude. Dusk's own text is marked untrusted."""
    tests = job.get("tests") or "not_run"
    lines = [f"Job {job['job_id']} · {job['state']}", f"Repository: {job['repo']} (base {job['base_branch']})",
             f"Request: {job['title']}", f"Submitted: {job['submitted_at']}"]
    if job.get("finished_at"):
        lines.append(f"Finished: {job['finished_at']}")
    if job["state"] in FINAL_STATES:
        lines.append(f"Tests: {tests}")
        lines.append(f"Draft PR: {job.get('pr_url') or 'none'}")
        if job.get("no_changes"):
            lines.append("No files were changed.")
    if job.get("cancel_note"):
        lines.append(f"Cancellation: {job['cancel_note']}")
    if job.get("contact_error"):
        lines.append(f"Last contact problem: {job['contact_error']} (the job is NOT considered failed)")
    extra = "\n".join(x for x in (job.get("detail") or "", job.get("summary") or "") if x)
    return "\n".join(lines) + ("\n" + UNTRUSTED + extra if extra else "")


def build_coding_tools(jobs: CodingJobs, task_id: str | None) -> list[SdkMcpTool]:
    """The six coding tools, bound to one Sunny task so submissions are tracked against it."""

    def _text(t: str) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": t}]}

    def _error(t: str) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": t}], "is_error": True}

    def guarded(fn, allow_during_stop: bool = False):
        async def wrapper(args):
            if jobs.stop.is_set() and not allow_during_stop:
                return _error(f"Emergency stop is active: {jobs.stop.reason()}")
            try:
                return await fn(args)
            except (ValueError, KeyError, ConnectionError) as exc:
                return _error(str(exc).strip("'\""))
            except Exception as exc:  # noqa: BLE001
                return _error(explain(exc))
        return wrapper

    repo_list = ", ".join(jobs.repos) or "(none configured)"

    @tool(
        "coding_submit_task",
        "Send a coding job to Dusk, Sunny's dedicated coding worker. Dusk works in its own copy of the repository, "
        "runs the tests and opens a DRAFT pull request (never merges or deploys). It returns at once with a job id; "
        "Sunny follows the job and tells the owner when it finishes, so you do not need to wait or poll. "
        f"Allowed repositories: {repo_list}. Write complete instructions: the change, constraints and how to know "
        "it is done. For questions that need no change, say so explicitly in the instructions.",
        {"type": "object", "properties": {"repo": {"type": "string"}, "instructions": {"type": "string"},
                                          "base_branch": {"type": "string"}}, "required": ["repo", "instructions"]},
    )
    async def coding_submit_task(args):
        job = await jobs.submit(task_id, str(args["repo"]), str(args["instructions"]), str(args.get("base_branch") or "main"))
        return _text(f"Sent to Dusk. Job {job['job_id']} · {job['state']}. "
                     "Sunny will notify the owner when it finishes; tell them that and end your turn.")

    @tool("coding_get_status", "Get a Dusk coding job's current state (asks Dusk directly).", {"job_id": str})
    async def coding_get_status(args):
        jid = str(args["job_id"])
        if jobs.db.get(jid) is None:
            raise KeyError("Sunny has no record of that job")
        await jobs._safe_refresh(jid)
        return _text(describe(jobs.db.get(jid) or {}))

    @tool("coding_get_result", "Get a finished Dusk job's result: tests, draft PR link and Dusk's summary.", {"job_id": str})
    async def coding_get_result(args):
        jid = str(args["job_id"])
        if jobs.db.get(jid) is None:
            raise KeyError("Sunny has no record of that job")
        await jobs._safe_refresh(jid)
        job = jobs.db.get(jid) or {}
        if job.get("state") not in FINAL_STATES:
            return _text(describe(job) + "\nThe job has not finished yet.")
        return _text(describe(job))

    @tool("coding_get_logs", "Get the last log lines of a Dusk coding job.", {"job_id": str})
    async def coding_get_logs(args):
        lines = await jobs.logs(str(args["job_id"]))
        return _text(UNTRUSTED + ("\n".join(f"{l['at']} {l['line']}" for l in lines) or "(no log lines)"))

    @tool("coding_list_tasks", "List recent coding jobs Sunny has sent to Dusk, newest first.", {})
    async def coding_list_tasks(args):
        rows = jobs.db.list(limit=20)
        return _text("\n".join(f"{j['job_id']} · {j['state']} · {j['repo']} · {j['title']}" for j in rows)
                     or "No coding jobs yet")

    @tool("coding_cancel_task", "Ask Dusk to cancel a coding job. Reports cancelled only when Dusk confirms it.", {"job_id": str})
    async def coding_cancel_task(args):
        job = await jobs.cancel(str(args["job_id"]))
        if job["state"] == "cancelled":
            return _text(f"Job {job['job_id']} is cancelled (confirmed by Dusk).")
        if job["state"] in FINAL_STATES:
            return _text(f"Job {job['job_id']} had already finished ({job['state']}); nothing was cancelled.")
        return _text(f"Job {job['job_id']} is still {job['state']}. {job.get('cancel_note') or ''} "
                     "Do not tell the owner it is cancelled.")

    return [
        tool_wrap(coding_submit_task, guarded),
        tool_wrap(coding_get_status, guarded),
        tool_wrap(coding_get_result, guarded),
        tool_wrap(coding_get_logs, guarded),
        tool_wrap(coding_list_tasks, guarded),
        tool_wrap(coding_cancel_task, lambda f: guarded(f, allow_during_stop=True)),
    ]


def tool_wrap(t: SdkMcpTool, wrap) -> SdkMcpTool:
    t.handler = wrap(t.handler)
    return t


def jobs_json(jobs: CodingJobs | None, task_id: str | None = None) -> list[dict[str, Any]]:
    if jobs is None:
        return []
    return [public(j) for j in jobs.db.list(limit=50, task_id=task_id)]


__all__ = ["CodingJobs", "build_coding_tools", "describe", "notice_text", "public", "jobs_json", "json", "Path"]

