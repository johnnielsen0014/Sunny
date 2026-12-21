import asyncio

import pytest
from starlette.testclient import TestClient

from sunny_common.states import TaskState
from sunny_agent.approvals import ApprovalBroker
from sunny_agent.config import load
from sunny_agent.policy import Decision, ToolCall, Verdict
from sunny_agent.runner import TaskRunner
from sunny_agent.session import TaskOutcome
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store
from sunny_agent.web import create_app

TOKEN = "test-token"


@pytest.fixture
def app_parts(tmp_path):
    store = Store(tmp_path / "s.db")
    broker = ApprovalBroker(timeout_seconds=5)
    stop = StopFlag(tmp_path / "STOP")

    async def execute(task_id, prompt, origin, resume):
        return TaskOutcome(TaskState.COMPLETED, text="ok")

    runner = TaskRunner(store, broker, stop, execute)
    app = create_app(store, broker, stop, runner, token=TOKEN)
    return TestClient(app, base_url="http://127.0.0.1:8080"), store, broker, stop


H = {"X-Sunny-Token": TOKEN}


def test_page_contains_token_and_security_headers(app_parts):
    client, *_ = app_parts
    r = client.get("/")
    assert r.status_code == 200
    assert TOKEN in r.text
    assert r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_api_needs_token(app_parts):
    client, *_ = app_parts
    assert client.get("/api/tasks").status_code == 403
    assert client.get("/api/tasks", headers={"X-Sunny-Token": "wrong"}).status_code == 403
    assert client.post("/api/stop").status_code == 403
    assert client.get("/api/tasks", headers=H).status_code == 200


def test_foreign_host_is_refused(app_parts):
    client, *_ = app_parts
    r = client.get("/api/tasks", headers={**H, "Host": "evil.example:8080"})
    assert r.status_code == 403
    assert client.get("/", headers={"Host": "attacker.test"}).status_code == 403


def test_create_task_and_read_it(app_parts):
    client, store, *_ = app_parts
    r = client.post("/api/tasks", json={"prompt": "open notepad"}, headers=H)
    assert r.status_code == 201
    tid = r.json()["id"]
    detail = client.get(f"/api/tasks/{tid}", headers=H).json()
    assert detail["task"]["title"] == "open notepad"
    assert client.post("/api/tasks", json={"prompt": "  "}, headers=H).status_code == 400


def test_stop_and_resume(app_parts):
    client, _, _, stop = app_parts
    client.post("/api/stop", headers=H)
    assert stop.is_set()
    assert client.post("/api/tasks", json={"prompt": "x"}, headers=H).status_code == 409
    client.post("/api/resume", headers=H)
    assert not stop.is_set()


def test_approval_answered_from_page(app_parts):
    client, _, broker, _ = app_parts

    async def scenario():
        call = ToolCall("email.send", {"to": "a@example.com"})
        ask = asyncio.create_task(broker.ask(call, Decision(Verdict.ASK, "needs approval")))
        await asyncio.sleep(0)
        pending = client.get("/api/approvals", headers=H).json()["pending"]
        assert len(pending) == 1
        r = client.post(f"/api/approvals/{pending[0]['id']}", json={"approve": True}, headers=H)
        assert r.json()["ok"]
        return await ask

    outcome = asyncio.run(scenario())
    assert outcome.approved


def test_approve_needs_literal_true(app_parts):
    client, _, broker, _ = app_parts

    async def scenario():
        ask = asyncio.create_task(broker.ask(ToolCall("email.send", {}), Decision(Verdict.ASK, "x")))
        await asyncio.sleep(0)
        aid = broker.pending()[0]["id"]
        client.post(f"/api/approvals/{aid}", json={"approve": "yes"}, headers=H)
        return await ask

    assert asyncio.run(scenario()).approved is False


def test_config_refuses_network_bind_and_api_keys(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[agent]\nui_bind = "0.0.0.0"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load(p)
    p.write_text('[claude]\nauth = "api_key"\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load(p)
    p.write_text('[agent]\nworkspace = "C:\\\\AI-Workspace"\n', encoding="utf-8")
    assert load(p).ui_bind == "127.0.0.1"


def test_event_stream_sends_events_and_state(app_parts):
    client, store, *_ = app_parts
    store.log(None, "hello", data={"x": 1})
    seen = []
    with client.stream("GET", "/api/stream?token=" + TOKEN) as r:
        assert r.status_code == 200
        for line in r.iter_lines():
            seen.append(line)
            if line.startswith("event: state"):
                break
    assert any(l.startswith("id: ") for l in seen)
    assert any('"kind": "hello"' in l for l in seen)
