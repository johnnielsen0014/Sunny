import asyncio
import ssl

import pytest
from starlette.testclient import TestClient

from sunny_common.states import TaskState
from sunny_agent.approvals import ApprovalBroker
from sunny_agent.make_cert import make
from sunny_agent.mira_listener import create_mira_app
from sunny_agent.policy import Origin
from sunny_agent.runner import TaskRunner
from sunny_agent.session import TaskOutcome
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store

TOKEN = "m" * 40
H = {"Authorization": f"Bearer {TOKEN}"}


class FakeRunner:
    """Records submissions; the real runner is covered in test_runner."""

    def __init__(self, store):
        self.store = store
        self.origins = []

    def submit(self, prompt, origin=Origin.USER):
        self.origins.append(origin)
        return self.store.create_task(prompt, origin.value)


@pytest.fixture
def kit(tmp_path):
    store = Store(tmp_path / "s.db")
    runner = FakeRunner(store)
    now = [0.0]
    app = create_mira_app(store, runner, lambda: TOKEN, ("testclient",), max_waiting=2, max_per_hour=3, clock=lambda: now[0])
    return TestClient(app), store, runner, now


def test_auth_and_client_checks(tmp_path, kit):
    client, store, runner, _ = kit
    assert client.get("/health").status_code == 401
    assert client.get("/health", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.get("/health", headers=H).status_code == 200
    other = TestClient(create_mira_app(store, runner, lambda: TOKEN, ("192.168.1.222",)))
    assert other.get("/health", headers=H).status_code == 403
    unset = TestClient(create_mira_app(store, runner, lambda: None, ("testclient",)))
    assert unset.get("/health", headers=H).status_code == 503


def test_requests_run_as_mira_and_mira_sees_only_its_tasks(kit):
    client, store, runner, _ = kit
    r = client.post("/mira/tasks", json={"prompt": "What is on the Surface's screen?"}, headers=H)
    assert r.status_code == 202
    tid = r.json()["id"]
    assert runner.origins == [Origin.MIRA]
    assert client.get(f"/mira/tasks/{tid}", headers=H).json()["state"] == "queued"
    owner_task = store.create_task("owner's private task", "user")
    assert client.get(f"/mira/tasks/{owner_task}", headers=H).status_code == 404


def test_answer_returned_when_completed(kit):
    client, store, _, _ = kit
    tid = client.post("/mira/tasks", json={"prompt": "hi"}, headers=H).json()["id"]
    store.set_state(tid, TaskState.RUNNING)
    store.log(tid, "final_text", data={"text": "Hello Mira"})
    store.set_state(tid, TaskState.COMPLETED)
    body = client.get(f"/mira/tasks/{tid}", headers=H).json()
    assert body["state"] == "completed" and body["answer"] == "Hello Mira"


def test_limits(kit):
    client, store, _, now = kit
    ids = [client.post("/mira/tasks", json={"prompt": f"p{i}"}, headers=H) for i in range(3)]
    assert [r.status_code for r in ids] == [202, 202, 429]  # max 2 waiting
    for r in ids[:2]:
        tid = r.json()["id"]
        store.set_state(tid, TaskState.CANCELLED)
    assert client.post("/mira/tasks", json={"prompt": "p3"}, headers=H).status_code == 202
    store.set_state(store.list_tasks(include_final=False)[0]["id"], TaskState.CANCELLED)
    assert client.post("/mira/tasks", json={"prompt": "p4"}, headers=H).status_code == 429  # 3 per hour
    now[0] = 3601
    assert client.post("/mira/tasks", json={"prompt": "p5"}, headers=H).status_code == 202
    assert client.post("/mira/tasks", json={"prompt": ""}, headers=H).status_code == 400
    assert client.post("/mira/tasks", json={"prompt": "x" * 5000}, headers=H).status_code == 400


def test_mira_task_runs_through_real_runner(tmp_path):
    store = Store(tmp_path / "s.db")
    seen = []

    async def execute(task_id, prompt, origin, resume):
        seen.append(origin)
        return TaskOutcome(TaskState.COMPLETED, text="done")

    async def scenario():
        runner = TaskRunner(store, ApprovalBroker(), StopFlag(tmp_path / "STOP"), execute)
        app = create_mira_app(store, runner, lambda: TOKEN, ("127.0.0.1",))
        import httpx

        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1234))
        async with httpx.AsyncClient(transport=transport, base_url="http://sunny") as c:
            r = await c.post("/mira/tasks", json={"prompt": "hi"}, headers=H)
            tid = r.json()["id"]
            await runner.wait_idle()
            return (await c.get(f"/mira/tasks/{tid}", headers=H)).json()

    body = asyncio.run(scenario())
    assert seen == [Origin.MIRA]
    assert body["answer"] == "done"


def test_make_cert_produces_a_trustable_certificate(tmp_path):
    crt, key = make("127.0.0.1", tmp_path)
    ctx = ssl.create_default_context(cafile=str(crt))  # loads as a trust anchor
    ctx.load_cert_chain(str(crt), str(key))
    assert key.read_text().startswith("-----BEGIN PRIVATE KEY-----")
