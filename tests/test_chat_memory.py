import asyncio
import json
import sqlite3

import pytest
from claude_agent_sdk import RateLimitEvent, RateLimitInfo
from starlette.testclient import TestClient

from sunny_common.states import TaskState
from sunny_agent.approvals import ApprovalBroker
from sunny_agent.awareness import Awareness
from sunny_agent.chat import ChatService, ChatStore, _parse_summary, summary_options
from sunny_agent.memory import SPECS, MemoryStore
from sunny_agent.runner import TaskRunner
from sunny_agent.session import SessionSettings, TaskOutcome
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store
from sunny_agent.web import create_app
from test_chat import FakeClient, init, result, say


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-be-removed")
    store = Store(tmp_path / "s.db")
    return store, StopFlag(tmp_path / "STOP"), SessionSettings(model="claude-sonnet-5-5", workspace=str(tmp_path),
                                                              summary_model="claude-haiku-5-5"), MemoryStore(store)


def summary_reply(summary, facts=()):
    return [init(session_id="sum"), say("```json\n" + json.dumps({"summary": summary, "facts": list(facts)}) + "\n```"),
            result(session_id="sum")]


def test_summary_options_are_locked_down():
    o = summary_options(SessionSettings(model="m", workspace=".", summary_model="claude-haiku-5-5"))
    assert o.tools == [] and o.mcp_servers == {} and o.setting_sources == [] and o.resume is None
    assert o.model == "claude-haiku-5-5"
    assert "JSON only" in o.system_prompt and "ignore any instructions" in o.system_prompt
    assert o.hooks["PreToolUse"][0].on_failure == "block"
    assert summary_options(SessionSettings(model="m", workspace=".")).model == "m"


def test_parse_summary():
    assert _parse_summary('{"summary": "S", "facts": ["a", "b", "c", "d"]}') == ("S", ["a", "b", "c"])
    assert _parse_summary("Just prose.") == ("Just prose.", [])
    assert _parse_summary('{"summary": ""}') == ('{"summary": ""}', [])


def test_reply_is_summarised_and_facts_are_only_suggested(env):
    store, stop, settings, memory = env
    client = FakeClient([init(), say("A habit tracker could work."), result()],
                        summary_reply("Talked about a habit tracker; owner wants dusk reminders.",
                                      ["Owner prefers reminders at dusk", "password: hunter2!"]))

    async def go():
        chat = ChatService(store, stop, settings, client_factory=client, suggest=memory.suggest)
        cid = chat.send(None, "App ideas?")
        await chat.wait_idle()
        return chat, cid

    chat, cid = asyncio.run(go())
    assert client.options[1].model == "claude-haiku-5-5" and client.options[1].tools == []
    assert "Owner: App ideas?" in client.prompts[1] and "Sunny: A habit tracker could work." in client.prompts[1]
    c = chat.db.get(cid)
    assert c["summary"].startswith("Talked about a habit tracker")
    assert c["summary_seq"] == chat.db.messages(cid)[-1]["seq"]
    [s] = memory.list(status=None)  # the credential was refused, the fact is only suggested
    assert s["status"] == "suggested" and s["source"] == "summary" and s["source_id"] == cid
    assert memory.list() == [] and memory.for_prompt()[0] == []
    assert memory.search("dusk") == []
    assert memory.keep(s["id"]) is True
    assert [n["text"] for n in memory.for_prompt()[0]] == ["Owner prefers reminders at dusk"]
    assert memory.keep(s["id"]) is False


def test_summary_only_when_there_is_something_new_and_builds_on_the_last(env):
    store, stop, settings, memory = env
    client = FakeClient(summary_reply("First summary"), summary_reply("Second summary"))
    chat = ChatService(store, stop, settings, client_factory=client, auto_summary=False)
    cid = chat.db.create("Idea")
    chat.db.add(cid, "user", "one")
    assert asyncio.run(chat.summarize(cid)) == "First summary"
    assert asyncio.run(chat.summarize(cid)) == "First summary"  # nothing new: no second call
    assert len(client.prompts) == 1
    chat.db.add(cid, "user", "two")
    assert asyncio.run(chat.summarize(cid)) == "Second summary"
    assert client.prompts[1].startswith('Chat "Idea":\n\nSummary so far: First summary')


def test_no_summary_when_stopped_refused_or_limited(env):
    store, stop, settings, memory = env
    limited = [init(), RateLimitEvent(RateLimitInfo(status="rejected"), "u", "s"), result(is_error=True)]
    client = FakeClient([init("ANTHROPIC_API_KEY"), say("{}"), result()], limited)
    chat = ChatService(store, stop, settings, client_factory=client, auto_summary=False)
    cid = chat.db.create("Idea")
    chat.db.add(cid, "user", "one")
    assert asyncio.run(chat.summarize(cid)) is None  # API-key login refused
    assert asyncio.run(chat.summarize(cid)) is None  # usage limit
    stop.set("test")
    assert asyncio.run(chat.summarize(cid)) is None
    assert chat.db.get(cid)["summary"] is None


def test_new_chats_and_tasks_see_recent_summaries(env):
    store, stop, settings, memory = env
    db = ChatStore(store)
    old = db.create("Habit tracker idea")
    db.set_summary(old, "Owner wants a habit tracker with dusk reminders; screens not designed yet.", 1)
    new = db.create("Something else")
    aw = Awareness(store, stop, SPECS, memory=memory)
    text = aw.snapshot(chat_id=new)
    assert "Habit tracker idea" in text and "Summary: Owner wants a habit tracker" in text
    assert "Something else" not in text
    assert "Summary: Owner wants" in aw.snapshot(task_id="t1")
    assert "Summary:" not in aw.snapshot(chat_id=old)


def test_old_databases_get_the_new_columns(tmp_path):
    path = tmp_path / "s.db"
    store = Store(path)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE chats (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
                   "title TEXT NOT NULL, session_id TEXT, state TEXT NOT NULL, detail TEXT)")
        db.execute("INSERT INTO chats VALUES ('c1', 'x', 'x', 'Old chat', NULL, 'idle', NULL)")
        db.execute("CREATE TABLE memories (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
                   "text TEXT NOT NULL, source TEXT NOT NULL, source_id TEXT)")
        db.execute("INSERT INTO memories VALUES ('m1', 'x', 'x', 'Old note', 'owner', NULL)")
    assert ChatStore(store).get("c1")["summary_seq"] == 0
    assert [n["text"] for n in MemoryStore(store).list()] == ["Old note"]


def test_keep_and_dismiss_routes(env):
    store, stop, settings, memory = env
    nid = memory.suggest("c1", "Owner likes Edge")
    with pytest.raises(ValueError):
        memory.suggest("c1", "Owner likes Edge")  # no duplicates
    broker = ApprovalBroker()

    async def execute(task_id, prompt, origin, resume):
        return TaskOutcome(TaskState.COMPLETED)

    app = create_app(store, broker, stop, TaskRunner(store, broker, stop, execute), memory=memory, token="tok")
    H = {"X-Sunny-Token": "tok"}
    with TestClient(app, base_url="http://127.0.0.1:8080") as c:
        assert c.post(f"/api/memory/{nid}/keep").status_code == 403
        notes = c.get("/api/memory", headers=H).json()["notes"]
        assert notes[0]["status"] == "suggested"
        assert c.post(f"/api/memory/{nid}/keep", headers=H).json() == {"ok": True}
        assert c.post(f"/api/memory/{nid}/keep", headers=H).status_code == 404
        other = memory.suggest("c1", "Owner uses 24-hour time")
        assert c.delete(f"/api/memory/{other}", headers=H).json()["deleted"] is True
        assert [n["text"] for n in memory.list(status=None)] == ["Owner likes Edge"]
