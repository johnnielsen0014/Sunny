import asyncio

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    RateLimitEvent,
    RateLimitInfo,
    ResultMessage,
    SystemMessage,
    TextBlock,
)
from starlette.testclient import TestClient

from sunny_common.states import TaskState
from sunny_agent.approvals import ApprovalBroker
from sunny_agent.chat import MAX_MESSAGE_CHARS, ChatService, ChatStore, chat_options
from sunny_agent.runner import TaskRunner
from sunny_agent.session import SessionSettings, TaskOutcome
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store
from sunny_agent.web import create_app


def init(api_key_source="none", session_id="c1"):
    return SystemMessage("init", {"session_id": session_id, "model": "claude-sonnet-5-5", "apiKeySource": api_key_source})


def result(is_error=False, session_id="c1"):
    return ResultMessage("success", 10, 5, is_error, 1, session_id, result="ok")


def say(text):
    return AssistantMessage([TextBlock(text)], "claude-sonnet-5-5")


class FakeClient:
    """Stands in for ClaudeSDKClient. Each call to the factory uses the next scripted reply."""

    def __init__(self, *replies, gate=None):
        self.replies = list(replies)
        self.options = []
        self.prompts = []
        self.gate = gate

    def __call__(self, options):
        self.options.append(options)
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def query(self, prompt):
        self.prompts.append(prompt)

    async def receive_response(self):
        if self.gate is not None:
            await self.gate.wait()
        for m in self.replies.pop(0):
            yield m


@pytest.fixture
def parts(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-be-removed")
    store = Store(tmp_path / "s.db")
    stop = StopFlag(tmp_path / "STOP")
    settings = SessionSettings(model="claude-sonnet-5-5", workspace=str(tmp_path))
    return store, stop, settings


def service(parts, client):
    store, stop, settings = parts
    return ChatService(store, stop, settings, repos=["johnnielsen0014/Sunny"], client_factory=client, auto_summary=False)


def run(coro):
    return asyncio.run(coro)


def test_options_have_no_tools():
    o = chat_options(SessionSettings(model="m", workspace="."), ["a/b"], None)
    assert o.tools == []
    assert o.mcp_servers == {}
    assert o.strict_mcp_config is True
    assert o.setting_sources == []
    assert o.skills == []
    assert o.resume is None
    assert "a/b" in o.system_prompt
    matcher = o.hooks["PreToolUse"][0]
    assert matcher.on_failure == "block"
    out = run(matcher.hooks[0]({"tool_name": "Bash"}, "1", None))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    deny = run(o.can_use_tool("Bash", {}, None))
    assert deny.behavior == "deny"


def test_reply_is_stored_and_session_resumes(parts):
    client = FakeClient([init(), say("Try a habit tracker."), result()], [init(), say("Sure."), result()])

    async def go():
        chat = service(parts, client)
        cid = chat.send(None, "Ideas for a small app?")
        await chat.wait_idle()
        chat.send(cid, "Tell me more")
        await chat.wait_idle()
        return chat, cid

    chat, cid = run(go())
    msgs = chat.db.messages(cid)
    assert [(m["role"], m["text"]) for m in msgs] == [
        ("user", "Ideas for a small app?"), ("assistant", "Try a habit tracker."),
        ("user", "Tell me more"), ("assistant", "Sure.")]
    c = chat.db.get(cid)
    assert c["state"] == "idle" and c["title"] == "Ideas for a small app?"
    assert client.options[0].resume is None
    assert client.options[1].resume == "c1"
    assert client.prompts == ["Ideas for a small app?", "Tell me more"]


def test_api_key_login_is_refused(parts):
    client = FakeClient([init("ANTHROPIC_API_KEY"), say("hi"), result()])

    async def go():
        chat = service(parts, client)
        cid = chat.send(None, "hello")
        await chat.wait_idle()
        return chat, cid

    chat, cid = run(go())
    assert chat.db.get(cid)["state"] == "error"
    assert [m["role"] for m in chat.db.messages(cid)] == ["user"]


def test_output_before_init_is_refused(parts):
    client = FakeClient([say("hi"), result()])

    async def go():
        chat = service(parts, client)
        cid = chat.send(None, "hello")
        await chat.wait_idle()
        return chat, cid

    chat, cid = run(go())
    assert chat.db.get(cid)["state"] == "error"
    assert len(chat.db.messages(cid)) == 1


def test_usage_limit_is_shown(parts):
    limit = RateLimitEvent(RateLimitInfo(status="rejected"), "u1", "c1")
    client = FakeClient([init(), limit, result(is_error=True)])

    async def go():
        chat = service(parts, client)
        cid = chat.send(None, "hello")
        await chat.wait_idle()
        return chat, cid

    chat, cid = run(go())
    c = chat.db.get(cid)
    assert c["state"] == "usage_limit"
    assert "usage limit" in c["detail"]


def test_stop_flag_blocks_chat(parts):
    store, stop, _ = parts
    stop.set()
    chat = service(parts, FakeClient())

    async def go():
        with pytest.raises(RuntimeError):
            chat.send(None, "hello")

    run(go())
    assert chat.db.list() == []


def test_bad_messages_are_refused(parts):
    chat = service(parts, FakeClient())

    async def go():
        with pytest.raises(ValueError):
            chat.send(None, "   ")
        with pytest.raises(ValueError):
            chat.send(None, "x" * (MAX_MESSAGE_CHARS + 1))
        with pytest.raises(KeyError):
            chat.send("nope", "hello")

    run(go())


def test_busy_chat_and_cancel_all(parts):
    async def go():
        gate = asyncio.Event()
        client = FakeClient([init(), say("late"), result()], gate=gate)
        chat = service(parts, client)
        cid = chat.send(None, "hello")
        await asyncio.sleep(0)
        assert chat.busy(cid)
        with pytest.raises(RuntimeError):
            chat.send(cid, "again")
        chat.cancel_all()
        await chat.wait_idle()
        return chat, cid

    chat, cid = run(go())
    c = chat.db.get(cid)
    assert c["state"] == "idle" and c["detail"] == "Reply stopped"
    assert [m["role"] for m in chat.db.messages(cid)] == ["user"]


def test_restart_recovers_thinking_chats(parts):
    store, _, _ = parts
    db = ChatStore(store)
    cid = db.create("t")
    db.update(cid, state="thinking")
    service(parts, FakeClient())
    assert ChatStore(store).get(cid)["state"] == "idle"


def test_delete(parts):
    db = ChatStore(parts[0])
    cid = db.create("t")
    db.add(cid, "user", "x")
    assert db.delete(cid) is True
    assert db.get(cid) is None and db.messages(cid) == []


TOKEN = "test-token"
H = {"X-Sunny-Token": TOKEN}


def test_web_routes(parts):
    store, stop, settings = parts
    broker = ApprovalBroker(timeout_seconds=5)

    async def execute(task_id, prompt, origin, resume):
        return TaskOutcome(TaskState.COMPLETED, text="ok")

    runner = TaskRunner(store, broker, stop, execute)
    client_factory = FakeClient([init(), say("An idea."), result()])
    chat = ChatService(store, stop, settings, client_factory=client_factory)
    app = create_app(store, broker, stop, runner, chat=chat, token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8080") as c:
        assert c.get("/api/chats").status_code == 403
        assert c.post("/api/chats", json={"text": "hi"}, headers={"X-Sunny-Token": "bad"}).status_code == 403
        r = c.post("/api/chats", json={"text": "Ideas?"}, headers=H)
        assert r.status_code == 201
        cid = r.json()["id"]
        for _ in range(100):
            d = c.get(f"/api/chats/{cid}", headers=H).json()
            if d["chat"]["state"] != "thinking":
                break
            import time
            time.sleep(0.02)
        assert [m["text"] for m in d["messages"]] == ["Ideas?", "An idea."]
        assert "session_id" not in d["chat"]
        assert c.get("/api/chats", headers=H).json()["chats"][0]["id"] == cid
        assert c.get("/api/tasks", headers=H).json()["tasks"] == []
        assert c.post(f"/api/chats/{cid}/messages", json={"text": " "}, headers=H).status_code == 409
        assert c.post("/api/chats/nope/messages", json={"text": "x"}, headers=H).status_code == 404
        assert c.delete(f"/api/chats/{cid}", headers=H).json()["deleted"] is True
        assert c.get(f"/api/chats/{cid}", headers=H).status_code == 404


def test_brief_and_task_prompt(parts):
    from sunny_agent.chat import BRIEF_REQUEST

    client = FakeClient([init(), say("Idea."), result()], [init(), say("Do the thing\n\nSteps..."), result()])

    async def go():
        chat = service(parts, client)
        cid = chat.send(None, "An idea")
        await chat.wait_idle()
        chat.draft_task(cid)
        await chat.wait_idle()
        return chat, cid

    chat, cid = run(go())
    assert client.prompts[1] == BRIEF_REQUEST
    assert client.options[1].tools == [] and client.options[1].resume == "c1"
    roles = [m["role"] for m in chat.db.messages(cid)]
    assert roles == ["user", "assistant", "brief"]  # the request itself is not shown as John's message
    assert chat.db.get(cid)["state"] == "idle"
    p = chat.task_prompt(cid, "  My edited task  ")
    assert p.startswith("My edited task\n\n---\nBackground")
    assert "Owner: An idea" in p and "Sunny: Idea." in p and "Steps" not in p.split("---")[1]
    with pytest.raises(ValueError):
        chat.task_prompt(cid, " ")
    chat.task_started(cid, "t1")
    assert chat.db.messages(cid)[-1] == {**chat.db.messages(cid)[-1], "role": "task", "text": "t1"}


def test_brief_needs_a_conversation_and_no_stop(parts):
    store, stop, _ = parts
    chat = service(parts, FakeClient())
    cid = chat.db.create("t")
    with pytest.raises(ValueError):
        chat.draft_task(cid)
    stop.set()
    with pytest.raises(RuntimeError):
        chat.draft_task(cid)


def test_long_chats_are_trimmed_in_the_task(parts):
    from sunny_agent.chat import MAX_CONTEXT_CHARS

    chat = service(parts, FakeClient())
    cid = chat.db.create("t")
    for _ in range(10):
        chat.db.add(cid, "user", "x" * 5000)
    p = chat.task_prompt(cid, "Task")
    assert "[earlier messages left out]" in p
    assert len(p) < MAX_CONTEXT_CHARS + 500


def test_web_task_from_chat(parts):
    store, stop, settings = parts
    broker = ApprovalBroker(timeout_seconds=5)
    seen = []

    async def execute(task_id, prompt, origin, resume):
        seen.append((prompt, origin))
        return TaskOutcome(TaskState.COMPLETED, text="ok")

    runner = TaskRunner(store, broker, stop, execute)
    chat = ChatService(store, stop, settings, client_factory=FakeClient())
    cid = chat.db.create("Idea")
    chat.db.add(cid, "user", "hello")
    app = create_app(store, broker, stop, runner, chat=chat, token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8080") as c:
        assert c.post(f"/api/chats/{cid}/task", json={"brief": "Go"}).status_code == 403
        assert c.post(f"/api/chats/{cid}/brief", headers=H).status_code == 409  # nothing to brief yet
        assert c.post(f"/api/chats/{cid}/task", json={"brief": " "}, headers=H).status_code == 409
        assert c.post("/api/chats/nope/task", json={"brief": "Go"}, headers=H).status_code == 404
        r = c.post(f"/api/chats/{cid}/task", json={"brief": "Go"}, headers=H)
        assert r.status_code == 201
        tid = r.json()["id"]
        assert c.get(f"/api/tasks/{tid}", headers=H).status_code == 200
        msgs = c.get(f"/api/chats/{cid}", headers=H).json()["messages"]
        assert msgs[-1]["role"] == "task" and msgs[-1]["text"] == tid
        c.post("/api/stop", headers=H)
        assert c.post(f"/api/chats/{cid}/task", json={"brief": "Go"}, headers=H).status_code == 409


def test_each_reply_gets_a_fresh_status_snapshot(parts):
    store, stop, settings = parts
    client = FakeClient([init(), say("a"), result()], [init(), say("b"), result()], [init(), say("c"), result()])
    calls = []

    def status(chat_id):
        calls.append(chat_id)
        if len(calls) == 3:
            raise RuntimeError("boom")
        return f"<sunny_status>snapshot {len(calls)}</sunny_status>"

    async def go():
        chat = ChatService(store, stop, settings, client_factory=client, status=status, auto_summary=False)
        cid = chat.send(None, "one")
        await chat.wait_idle()
        chat.send(cid, "two")
        await chat.wait_idle()
        chat.send(cid, "three")
        await chat.wait_idle()
        return chat, cid

    chat, cid = run(go())
    assert calls == [cid, cid, cid]
    assert client.options[0].system_prompt.endswith("<sunny_status>snapshot 1</sunny_status>")
    assert client.options[1].system_prompt.endswith("<sunny_status>snapshot 2</sunny_status>")
    assert "could not be read" in client.options[2].system_prompt  # a broken snapshot never stops the reply
    assert chat.db.messages(cid)[-1]["text"] == "c"
    assert all(o.tools == [] for o in client.options)
