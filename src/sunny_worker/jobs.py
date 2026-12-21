"""Runs coding jobs one at a time: worktree, Claude Code, tests, push, draft PR, cleanup."""

from __future__ import annotations

import asyncio
import os
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from sunny_common.states import TaskState

from .gitops import GitOps
from .jobstore import JobStore

RunClaude = Callable[[Path, str, Callable[[str], None]], Awaitable[dict[str, Any]]]
OpenPR = Callable[[str, str, str, str, str], Awaitable[str]]


@dataclass(frozen=True)
class RepoPolicy:
    test_command: str | None = None
    test_timeout_seconds: int = 900


@dataclass
class WorkerSettings:
    repos: dict[str, RepoPolicy]
    max_instruction_chars: int = 20_000
    extra: dict[str, Any] = field(default_factory=dict)


class JobRejected(ValueError):
    pass


class JobRunner:
    def __init__(self, store: JobStore, git: GitOps, run_claude: RunClaude, open_pr: OpenPR, settings: WorkerSettings) -> None:
        self.store = store
        self.git = git
        self.run_claude = run_claude
        self.open_pr = open_pr
        self.settings = settings
        self._wake = asyncio.Event()
        self._current: tuple[str, asyncio.Task] | None = None
        self._stopped = False

    # -- API side ------------------------------------------------------------

    def submit(self, idempotency_key: str, repo: str, base_branch: str, instructions: str) -> tuple[str, bool]:
        if repo not in self.settings.repos:
            raise JobRejected(f"{repo} is not on the worker's repository allowlist")
        if not idempotency_key or len(idempotency_key) > 100:
            raise JobRejected("idempotency_key is required (max 100 characters)")
        if not instructions.strip() or len(instructions) > self.settings.max_instruction_chars:
            raise JobRejected("instructions are empty or too long")
        job_id, created = self.store.create(idempotency_key, repo, base_branch or "main", instructions)
        self._wake.set()
        return job_id, created

    def cancel(self, job_id: str) -> bool:
        if self._current and self._current[0] == job_id and not self._current[1].done():
            self._current[1].cancel()
            return True
        job = self.store.get(job_id)
        if job and job["state"] == TaskState.QUEUED.value:
            self.store.set_state(job_id, TaskState.CANCELLED, "Cancelled before it started")
            return True
        return False

    # -- loop ------------------------------------------------------------------

    async def loop(self) -> None:
        while not self._stopped:
            job = self.store.next_queued()
            if job is None:
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=5)
                except asyncio.TimeoutError:
                    pass
                continue
            task = asyncio.create_task(self.run_job(job))
            self._current = (job["id"], task)
            try:
                await task
            except asyncio.CancelledError:
                if self._stopped:
                    raise
            finally:
                self._current = None

    def stop(self) -> None:
        self._stopped = True
        self._wake.set()

    async def run_job(self, job: dict[str, Any]) -> None:
        job_id, repo, base = job["id"], job["repo"], job["base_branch"]
        log = lambda line: self.store.log(job_id, line)  # noqa: E731
        work: Path | None = None
        self.store.set_state(job_id, TaskState.RUNNING)
        try:
            work, branch = await asyncio.to_thread(self.git.create_worktree, repo, base, job_id)
            self.store.set_state(job_id, TaskState.RUNNING, branch=branch)
            log(f"worktree ready on {branch} from {base}")

            claude = await self.run_claude(work, job["instructions"], log)
            if claude.get("usage_limit"):
                await asyncio.to_thread(self.git.commit_leftovers, work, f"Sunny job {job_id}: work in progress")
                self.store.set_state(job_id, TaskState.USAGE_LIMIT_REACHED,
                                     f"Plan usage limit reached; work so far is on local branch {branch}", result=claude)
                return
            await asyncio.to_thread(self.git.commit_leftovers, work, f"Sunny job {job_id}: remaining changes")
            if not await asyncio.to_thread(self.git.has_new_commits, work, base):
                self.store.set_state(job_id, TaskState.COMPLETED, "Claude made no changes", result=claude)
                return

            tests = await self._run_tests(repo, work, log)
            await asyncio.to_thread(self.git.push, repo, work, branch)
            log(f"pushed {branch}")
            body = self._pr_body(job, claude, tests)
            pr_url = await self.open_pr(repo, branch, base, job["instructions"].splitlines()[0][:120], body)
            log(f"opened {pr_url}")
            result = {"claude": claude, "tests": tests}
            state = TaskState.COMPLETED
            detail = "Draft PR opened" + ("" if tests.get("passed", True) else "; tests FAILED")
            self.store.set_state(job_id, state, detail, pr_url=pr_url, result=result)
        except asyncio.CancelledError:
            self.store.set_state(job_id, TaskState.CANCELLED, "Cancelled by Sunny")
            raise
        except Exception as exc:  # noqa: BLE001 - a job failure never stops the worker
            log(f"failed: {type(exc).__name__}: {exc}")
            self.store.set_state(job_id, TaskState.FAILED, f"{type(exc).__name__}: {exc}")
        finally:
            if work is not None:
                await asyncio.to_thread(self.git.remove_worktree, repo, work)

    async def _run_tests(self, repo: str, work: Path, log: Callable[[str], None]) -> dict[str, Any]:
        policy = self.settings.repos[repo]
        if not policy.test_command:
            return {"ran": False}
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GITHUB_", "ANTHROPIC_", "GIT_"))}
        proc = await asyncio.create_subprocess_exec(
            *shlex.split(policy.test_command), cwd=work, env=env,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=policy.test_timeout_seconds)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            log("tests timed out")
            return {"ran": True, "passed": False, "output": "timed out"}
        except asyncio.CancelledError:
            proc.kill()
            raise
        text = out.decode("utf-8", errors="replace")
        log(f"tests exit {proc.returncode}")
        return {"ran": True, "passed": proc.returncode == 0, "output": text[-3000:]}

    @staticmethod
    def _pr_body(job: dict[str, Any], claude: dict[str, Any], tests: dict[str, Any]) -> str:
        if not tests.get("ran"):
            test_line = "No test command is configured for this repository."
        else:
            test_line = "Tests passed." if tests["passed"] else "**Tests failed.** See the output below."
        out = f"\n\n```\n{tests.get('output', '')[-2000:]}\n```" if tests.get("ran") else ""
        return (
            f"Opened by Sunny's coding worker (job `{job['id']}`). Draft: review before merging.\n\n"
            f"## Request\n\n{job['instructions'][:3000]}\n\n"
            f"## Summary from Claude\n\n{claude.get('summary', '')[:3000]}\n\n"
            f"## Tests\n\n{test_line}{out}\n"
        )
