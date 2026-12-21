import asyncio
import subprocess
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from sunny_common.states import TaskState
from sunny_worker.claude_job import check_tool
from sunny_worker.commands import command_allowed
from sunny_worker.gitops import GitError, GitOps
from sunny_worker.jobs import JobRejected, JobRunner, RepoPolicy, WorkerSettings
from sunny_worker.jobstore import JobStore
from sunny_worker.server import create_app

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the worker runs on Ubuntu")

REPO = "owner/demo"
TOKEN = "t" * 40


@pytest.mark.parametrize("cmd", [
    "git status", "git diff --stat", "pytest -q", "python -m pytest tests/test_x.py", "git commit -m 'fix bug'",
    "ls src", "npm test",
])
def test_allowed_commands(cmd):
    assert command_allowed(cmd)[0], cmd


@pytest.mark.parametrize("cmd", [
    "git push origin main", "git remote add x y", "curl https://example.com", "pytest; rm -rf .",
    "cat /etc/passwd", "cat ../../secret", "ls ~", "sudo pytest", "pip install requests", "bash -c ls",
    "git config user.email x", "find . -exec rm {} +", "echo $(whoami)", "env", "python script.py",
    "pytest | tee out", "git fetch", "cat x\nrm y",
])
def test_refused_commands(cmd):
    assert not command_allowed(cmd)[0], cmd


def test_file_tools_stay_inside_worktree(tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    assert check_tool(wt, "Read", {"file_path": str(wt / "a.py")})[0]
    assert check_tool(wt, "Edit", {"file_path": "src/a.py"})[0]
    assert not check_tool(wt, "Read", {"file_path": "/etc/shadow"})[0]
    assert not check_tool(wt, "Write", {"file_path": str(wt / ".." / "x")})[0]
    assert not check_tool(wt, "WebFetch", {"url": "https://x"})[0]
    assert check_tool(wt, "Bash", {"command": "pytest"})[0]


def sh(*args, cwd):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def origin(tmp_path, monkeypatch):
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}.items():
        monkeypatch.setenv(k, v)
    src = tmp_path / "src"
    src.mkdir()
    sh("git", "init", "-q", "-b", "main", cwd=src)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init", cwd=src)
    bare = tmp_path / "origin.git"
    sh("git", "clone", "-q", "--bare", str(src), str(bare), cwd=tmp_path)
    return bare


def make_runner(tmp_path, origin, claude, test_command=None):
    store = JobStore(tmp_path / "jobs.db")
    git = GitOps(tmp_path / "base", url_for=lambda repo: str(origin))
    prs = []

    async def open_pr(repo, branch, base, title, body):
        prs.append((repo, branch, base, title, body))
        return "https://github.com/owner/demo/pull/1"

    settings = WorkerSettings(repos={REPO: RepoPolicy(test_command=test_command)})
    return JobRunner(store, git, claude, open_pr, settings), store, prs


def run_one(runner, store, instructions="Add hello.txt"):
    job_id, _ = runner.submit("k1", REPO, "main", instructions)
    asyncio.run(runner.run_job(store.get(job_id)))
    return store.get(job_id)


def test_job_happy_path_pushes_sunny_branch_and_opens_draft_pr(tmp_path, origin):
    async def claude(work, text, log):
        (work / "hello.txt").write_text("hi")
        return {"ok": True, "summary": "Added hello.txt"}

    runner, store, prs = make_runner(tmp_path, origin, claude, test_command=f"{sys.executable} -c pass")
    job = run_one(runner, store)
    assert job["state"] == "completed", job["detail"]
    assert job["pr_url"].endswith("/pull/1")
    branch = job["branch"]
    assert branch.startswith("sunny/")
    refs = subprocess.run(["git", "branch", "--list"], cwd=origin, capture_output=True, text=True).stdout
    assert branch in refs and "main" in refs
    assert "Tests passed." in prs[0][4]
    assert not (tmp_path / "base" / "work" / job["id"]).exists()  # worktree cleaned up


def test_failing_tests_are_reported_in_draft_pr(tmp_path, origin):
    async def claude(work, text, log):
        (work / "x.txt").write_text("x")
        return {"ok": True, "summary": ""}

    runner, store, prs = make_runner(tmp_path, origin, claude, test_command=f"{sys.executable} -c 'raise SystemExit(1)'")
    job = run_one(runner, store)
    assert job["state"] == "completed"
    assert "tests FAILED" in job["detail"]
    assert "**Tests failed.**" in prs[0][4]


def test_no_changes_means_no_pr(tmp_path, origin):
    async def claude(work, text, log):
        return {"ok": True, "summary": "Nothing to do"}

    runner, store, prs = make_runner(tmp_path, origin, claude)
    job = run_one(runner, store)
    assert job["detail"] == "Claude made no changes"
    assert prs == []


def test_claude_crash_fails_job_and_cleans_up(tmp_path, origin):
    async def claude(work, text, log):
        raise RuntimeError("boom")

    runner, store, _ = make_runner(tmp_path, origin, claude)
    job = run_one(runner, store)
    assert job["state"] == "failed"
    assert not list((tmp_path / "base" / "work").iterdir())


def test_repo_allowlist_and_idempotency(tmp_path, origin):
    async def claude(*a):
        return {}

    runner, store, _ = make_runner(tmp_path, origin, claude)
    with pytest.raises(JobRejected):
        runner.submit("k", "someone/else", "main", "x")
    a = runner.submit("same", REPO, "main", "x")
    b = runner.submit("same", REPO, "main", "x")
    assert a[0] == b[0] and a[1] and not b[1]


def test_bad_branch_names_refused(tmp_path, origin):
    git = GitOps(tmp_path / "base", url_for=lambda r: str(origin))
    with pytest.raises(GitError):
        git.create_worktree(REPO, "main;rm", "j1")
    with pytest.raises(GitError):
        git.push(REPO, tmp_path, "main")


def test_server_auth_and_submit(tmp_path, origin):
    async def claude(*a):
        return {}

    runner, store, _ = make_runner(tmp_path, origin, claude)
    app = create_app(store, runner, TOKEN, ("testclient",))
    client = TestClient(app)
    assert client.get("/jobs").status_code == 401
    assert client.get("/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401
    h = {"Authorization": f"Bearer {TOKEN}"}
    r = client.post("/jobs", json={"idempotency_key": "a", "repo": REPO, "instructions": "do it"}, headers=h)
    assert r.status_code == 202
    jid = r.json()["id"]
    assert client.get(f"/jobs/{jid}", headers=h).json()["state"] == "queued"
    assert client.post("/jobs", json={"idempotency_key": "b", "repo": "x/y", "instructions": "z"}, headers=h).status_code == 422
    assert client.post(f"/jobs/{jid}/cancel", headers=h).json()["cancelled"]

    other = TestClient(create_app(store, runner, TOKEN, ("192.168.30.10",)))
    assert other.get("/jobs", headers=h).status_code == 403


def test_short_token_refused(tmp_path, origin):
    runner, store, _ = make_runner(tmp_path, origin, None)
    with pytest.raises(ValueError):
        create_app(store, runner, "short", ())


def test_restart_marks_running_jobs_failed(tmp_path):
    store = JobStore(tmp_path / "j.db")
    jid, _ = store.create("k", REPO, "main", "x")
    store.set_state(jid, TaskState.RUNNING)
    assert store.recover_after_restart() == [jid]
    assert store.get(jid)["state"] == "failed"
