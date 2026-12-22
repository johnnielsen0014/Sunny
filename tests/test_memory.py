import asyncio

import pytest
from starlette.testclient import TestClient

from sunny_common.states import TaskState
from sunny_agent.approvals import ApprovalBroker
from sunny_agent.awareness import Awareness
from sunny_agent.memory import MAX_NOTE_CHARS, SPECS, MemoryStore, build_memory_tools, looks_secret
from sunny_agent.permissions import sunny_tool_name
from sunny_agent.policy import Origin, PolicyConfig, PolicyGate, ToolCall, Verdict
from sunny_agent.runner import TaskRunner
from sunny_agent.session import TaskOutcome
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store
from sunny_agent.web import create_app


@pytest.fixture
def mem(tmp_path):
    store = Store(tmp_path / "s.db")
    return store, MemoryStore(store), StopFlag(tmp_path / "STOP")


def test_add_edit_delete_search(mem):
    _, m, _ = mem
    a = m.add("I'm in Sydney (AEDT). Use 24-hour times.")
    b = m.add("Dusk's repos: Sunny and mira-agent", "chat", "c1")
    assert [n["id"] for n in m.list()] == [b, a]
    assert m.get(b)["source"] == "chat" and m.get(b)["source_id"] == "c1"
    assert [n["id"] for n in m.search("sydney times")] == [a]
    assert m.search("sydney dusk") == []
    assert m.update(a, "I'm in Sydney.") is True
    assert m.get(a)["text"] == "I'm in Sydney."
    assert m.delete(a) is True and m.get(a) is None
    assert m.update("nope", "x") is False
    with pytest.raises(ValueError):
        m.add("  ")
    with pytest.raises(ValueError):
        m.add("x" * (MAX_NOTE_CHARS + 1))
    with pytest.raises(ValueError):
        m.add("ok", "mira")


@pytest.mark.parametrize("text", [
    "my key sk-ant-api03-abcdefghijklmnop",
    "github token ghp_abcdefghijklmnopqrstuvwxyz0123",
    "github_pat_11ABCDEFG0123456789_abcdefghijkl",
    "AWS AKIAIOSFODNN7EXAMPLE",
    "-----BEGIN OPENSSH PRIVATE KEY-----",
    "wifi password: hunter2!",
    "The bank PIN is 4821",
    "api key = 9f8e7d6c5b4a",
    "use 4f9a2c81d7e3b6a05c9e8d7f6a5b4c3d2e1f0a9b for the worker",
])
def test_credentials_are_refused(mem, text):
    _, m, _ = mem
    assert looks_secret(text)
    with pytest.raises(ValueError, match="never stores credentials"):
        m.add(text)


@pytest.mark.parametrize("text", [
    "The worker token is stored in Credential Manager as sunny/worker-token",
    "Never use banking sites, and keep my password manager closed",
    "Prefer short answers; meetings after 10:30 only",
    "Repo johnnielsen0014/Sunny, branch main",
])
def test_ordinary_notes_are_allowed(mem, text):
    _, m, _ = mem
    assert not looks_secret(text)
    m.add(text)


def test_prompt_budget(mem):
    _, m, _ = mem
    for i in range(10):
        m.add(f"note {i} " + "x" * 990)
    shown, hidden = m.for_prompt(budget=5000)
    assert len(shown) == 5 and hidden == 5
    assert shown[0]["text"].startswith("note 9")


def test_snapshot_includes_memory(mem):
    store, m, stop = mem
    aw = Awareness(store, stop, SPECS, memory=m)
    assert "Saved memory: no notes yet" in aw.snapshot()
    m.add("I like short answers")
    text = aw.snapshot()
    assert "Saved memory (notes the owner keeps" in text
    assert "- I like short answers (from you," in text


def test_tools(mem):
    _, m, stop = mem
    tools = {t.name: t for t in build_memory_tools(m, stop, "task1")}
    assert {sunny_tool_name("mcp__sunny__" + n) for n in tools} == set(SPECS)
    out = asyncio.run(tools["memory_save"].handler({"text": "Owner prefers Edge"}))
    assert "Saved to memory" in out["content"][0]["text"]
    [note] = m.list()
    assert note["source"] == "task" and note["source_id"] == "task1"
    found = asyncio.run(tools["memory_search"].handler({"query": "edge"}))["content"][0]["text"]
    assert "Owner prefers Edge" in found
    bad = asyncio.run(tools["memory_save"].handler({"text": "password: s3cret!!"}))
    assert bad["is_error"] and len(m.list()) == 1
    stop.set("test")
    assert asyncio.run(tools["memory_save"].handler({"text": "x"}))["is_error"]


def test_saving_needs_no_approval_for_owner(tmp_path):
    gate = PolicyGate(PolicyConfig(workspace=str(tmp_path)), SPECS, StopFlag(tmp_path / "STOP"))
    assert not SPECS["memory.save"].always_ask
    assert gate.evaluate(ToolCall("memory.save", {"text": "x"}, Origin.USER, "t")).verdict is Verdict.ALLOW
    # Mira-requested actions beyond reading still need approval, and the emergency stop still denies.
    assert gate.evaluate(ToolCall("memory.save", {"text": "x"}, Origin.MIRA, "t")).verdict is Verdict.ASK
    stop = StopFlag(tmp_path / "STOP2")
    stop.set("test")
    stopped = PolicyGate(PolicyConfig(workspace=str(tmp_path)), SPECS, stop)
    assert stopped.evaluate(ToolCall("memory.save", {"text": "x"}, Origin.USER, "t")).verdict is Verdict.DENY
    assert gate.evaluate(ToolCall("memory.search", {"query": "x"}, Origin.USER, "t")).verdict is Verdict.ALLOW


H = {"X-Sunny-Token": "tok"}


def test_web_routes(mem):
    store, m, stop = mem
    broker = ApprovalBroker()

    async def execute(task_id, prompt, origin, resume):
        return TaskOutcome(TaskState.COMPLETED)

    app = create_app(store, broker, stop, TaskRunner(store, broker, stop, execute), memory=m, token="tok")
    with TestClient(app, base_url="http://127.0.0.1:8080") as c:
        assert c.get("/api/memory").status_code == 403
        assert c.post("/api/memory", json={"text": "x"}).status_code == 403
        r = c.post("/api/memory", json={"text": "I'm in Sydney"}, headers=H)
        assert r.status_code == 201
        nid = r.json()["id"]
        r = c.post("/api/memory", json={"text": "From a chat", "chat_id": "c9"}, headers=H)
        assert m.get(r.json()["id"])["source"] == "chat"
        bad = c.post("/api/memory", json={"text": "password: hunter2!"}, headers=H)
        assert bad.status_code == 400 and "credentials" in bad.json()["error"]
        assert c.put(f"/api/memory/{nid}", json={"text": "Sydney, AEDT"}, headers=H).json() == {"ok": True}
        assert c.put("/api/memory/nope", json={"text": "x"}, headers=H).status_code == 404
        notes = c.get("/api/memory", headers=H).json()["notes"]
        assert {n["text"] for n in notes} == {"Sydney, AEDT", "From a chat"}
        assert c.delete(f"/api/memory/{nid}", headers=H).json()["deleted"] is True
        assert len(c.get("/api/memory", headers=H).json()["notes"]) == 1
