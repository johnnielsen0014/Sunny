"""Git plumbing for jobs: one bare mirror per repo, one worktree and branch per job.

The GitHub token is passed to git through environment variables for each
command (GIT_CONFIG_*), so it never appears in a command line, a remote URL,
a config file or a log. Only branches named ``sunny/<job>`` are ever pushed.
"""

from __future__ import annotations

import base64
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable

BRANCH_PREFIX = "sunny/"
SAFE_REF = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
SAFE_REPO = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")


class GitError(RuntimeError):
    pass


def github_url(repo: str) -> str:
    return f"https://github.com/{repo}.git"


class GitOps:
    def __init__(
        self,
        base_dir: Path,
        token: Callable[[], str | None] = lambda: None,
        url_for: Callable[[str], str] = github_url,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.token = token
        self.url_for = url_for
        (self.base_dir / "repos").mkdir(parents=True, exist_ok=True)
        (self.base_dir / "work").mkdir(parents=True, exist_ok=True)

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GH_", "GITHUB_"))}
        env["GIT_TERMINAL_PROMPT"] = "0"
        tok = self.token()
        if tok:
            basic = base64.b64encode(f"x-access-token:{tok}".encode()).decode()
            env.update({
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
            })
        return env

    def git(self, *args: str, cwd: Path | None = None, timeout: int = 300) -> str:
        proc = subprocess.run(
            ["git", *args], cwd=cwd, env=self._env(), capture_output=True, text=True, timeout=timeout
        )
        if proc.returncode != 0:
            raise GitError(f"git {args[0]} failed: {proc.stderr.strip()[:500]}")
        return proc.stdout

    def mirror(self, repo: str) -> Path:
        if not SAFE_REPO.match(repo):
            raise GitError(f"Bad repository name {repo!r}")
        path = self.base_dir / "repos" / (repo.replace("/", "__") + ".git")
        if not path.exists():
            self.git("clone", "--bare", "--quiet", self.url_for(repo), str(path))
        self.git("fetch", "--quiet", "--prune", "origin", "+refs/heads/*:refs/heads/*", cwd=path)
        return path

    def create_worktree(self, repo: str, base_branch: str, job_id: str) -> tuple[Path, str]:
        if not SAFE_REF.match(base_branch) or ".." in base_branch:
            raise GitError(f"Bad base branch {base_branch!r}")
        mirror = self.mirror(repo)
        branch = BRANCH_PREFIX + job_id
        work = self.base_dir / "work" / job_id
        self.git("worktree", "add", "--quiet", "-b", branch, str(work), base_branch, cwd=mirror)
        self.git("config", "user.name", "Sunny worker", cwd=work)
        self.git("config", "user.email", "sunny-worker@localhost", cwd=work)
        return work, branch

    def has_new_commits(self, work: Path, base_branch: str) -> bool:
        return bool(self.git("rev-list", f"{base_branch}..HEAD", cwd=work).strip())

    def commit_leftovers(self, work: Path, message: str) -> None:
        if self.git("status", "--porcelain", cwd=work).strip():
            self.git("add", "-A", cwd=work)
            self.git("commit", "--quiet", "-m", message, cwd=work)

    def push(self, repo: str, work: Path, branch: str) -> None:
        if not branch.startswith(BRANCH_PREFIX) or not SAFE_REF.match(branch):
            raise GitError("The worker only pushes sunny/ branches")
        self.git("push", "--quiet", self.url_for(repo), f"HEAD:refs/heads/{branch}", cwd=work)

    def remove_worktree(self, repo: str, work: Path) -> None:
        mirror = self.base_dir / "repos" / (repo.replace("/", "__") + ".git")
        try:
            self.git("worktree", "remove", "--force", str(work), cwd=mirror)
        except GitError:
            shutil.rmtree(work, ignore_errors=True)
            self.git("worktree", "prune", cwd=mirror)
