import asyncio
import shutil
import socket
import subprocess
import threading
import time

import httpx
import pytest
import uvicorn

from sunny_agent.coding import SPECS, WorkerClient, idempotency_key, pinned_context
from sunny_agent.coding_jobs import CodingJobs, build_coding_tools
from sunny_agent.store import Store
from sunny_agent.permissions import sunny_tool_name
from sunny_agent.stopflag import StopFlag
from sunny_common.states import TaskState
from sunny_worker.jobs import JobRunner, RepoPolicy, WorkerSettings
from sunny_worker.jobstore import JobStore
from sunny_worker.server import create_app

REPO = "owner/demo"
TOKEN = "k" * 40


@pytest.fixture
def worker(tmp_path):
    store = JobStore(tmp_path / "jobs.db")
    runner = JobRunner(store, None, None, None, WorkerSettings(repos={REPO: RepoPolicy()}))
    app = create_app(store, runner, TOKEN, ("127.0.0.1",))
    return app, store


def tools_for(app, tmp_path, token=TOKEN):
    client = WorkerClient("http://worker", lambda: token, verify=True)
    client.transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
    stop = StopFlag(tmp_path / "STOP")
    jobs = CodingJobs(client, Store(tmp_path / "s.db"), stop, [REPO])
    return {t.name: t for t in build_coding_tools(jobs, "task1")}, stop


def call(tools, name, **args):
    return asyncio.run(tools[name].handler(args))


def text(out):
    return out["content"][0]["text"]


def test_specs_match_tools(worker, tmp_path):
    tools, _ = tools_for(worker[0], tmp_path)
    assert {sunny_tool_name("mcp__sunny__" + n) for n in tools} == set(SPECS)


def test_submit_status_result_end_to_end(worker, tmp_path):
    app, store = worker
    tools, _ = tools_for(app, tmp_path)
    out = call(tools, "coding_submit_task", repo=REPO, instructions="Fix the typo in README")
    assert not out.get("is_error"), text(out)
    job_id = text(out).split("Job ")[1].split()[0]
    again = call(tools, "coding_submit_task", repo=REPO, instructions="Fix the typo in README")
    assert job_id in text(again) and len(store.list()) == 1
    assert "queued" in text(call(tools, "coding_get_status", job_id=job_id))

    store.set_state(job_id, TaskState.RUNNING)
    store.set_state(job_id, TaskState.COMPLETED, "Draft PR opened", pr_url="https://github.com/owner/demo/pull/7",
                    result={"tests": {"ran": True, "passed": True}, "claude": {"summary": "Fixed it"}})
    res = text(call(tools, "coding_get_result", job_id=job_id))
    assert "pull/7" in res and "Tests: passed" in res and "UNTRUSTED" in res
    assert "committed and pushed" in res and "Fixed it" not in res
    assert job_id in text(call(tools, "coding_list_tasks"))


def test_disallowed_repo_and_stop(worker, tmp_path):
    tools, stop = tools_for(worker[0], tmp_path)
    assert call(tools, "coding_submit_task", repo="evil/repo", instructions="x").get("is_error")
    stop.set("t")
    assert call(tools, "coding_list_tasks").get("is_error")
    assert call(tools, "coding_submit_task", repo=REPO, instructions="x").get("is_error")


def test_wrong_token_is_reported(worker, tmp_path):
    tools, _ = tools_for(worker[0], tmp_path, token="w" * 40)
    out = call(tools, "coding_submit_task", repo=REPO, instructions="x")
    assert out.get("is_error") and "rejected Sunny's worker token" in text(out)


def test_missing_token_is_reported(worker, tmp_path):
    tools, _ = tools_for(worker[0], tmp_path, token=None)
    assert "Credential Manager" in text(call(tools, "coding_submit_task", repo=REPO, instructions="x"))


def test_idempotency_key_is_stable():
    assert idempotency_key("a/b", "main", "x") == idempotency_key("a/b", "main", "x")
    assert idempotency_key("a/b", "main", "x") != idempotency_key("a/b", "dev", "x")
    assert idempotency_key("a/b", "main", "x", "t1") != idempotency_key("a/b", "main", "x", "t2")


def _cert(tmp_path, name):
    key, crt = tmp_path / f"{name}.key", tmp_path / f"{name}.crt"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "1",
         "-subj", f"/CN={name}", "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key), "-out", str(crt)],
        check=True, capture_output=True,
    )
    return key, crt


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_tls_pinning_accepts_only_the_worker_certificate(worker, tmp_path):
    app, _ = worker
    key, crt = _cert(tmp_path, "worker")
    _, other = _cert(tmp_path, "impostor")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error",
                                           ssl_keyfile=str(key), ssl_certfile=str(crt)))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        good = WorkerClient(f"https://127.0.0.1:{port}", lambda: TOKEN, pinned_context(crt))
        assert asyncio.run(good.jobs()) == {"jobs": []}
        bad = WorkerClient(f"https://127.0.0.1:{port}", lambda: TOKEN, pinned_context(other))
        with pytest.raises(httpx.ConnectError):
            asyncio.run(bad.jobs())
    finally:
        server.should_exit = True
        t.join(timeout=5)
