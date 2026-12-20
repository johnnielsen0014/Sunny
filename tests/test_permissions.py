import asyncio

import pytest

from sunny_agent.approvals import ApprovalBroker
from sunny_agent.permissions import PermissionBridge, sdk_tool_name, sunny_tool_name
from sunny_agent.policy import Origin, PolicyConfig, PolicyGate, Risk, ToolSpec
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store

SPECS = {
    s.name: s
    for s in [
        ToolSpec("fs.read", Risk.READ),
        ToolSpec("fs.write", Risk.LOCAL_WRITE),
        ToolSpec("email.send", Risk.EXTERNAL, always_ask=True),
        ToolSpec("coding.submit_task", Risk.LOCAL_WRITE),
    ]
}


@pytest.fixture
def parts(tmp_path):
    stop = StopFlag(tmp_path / "STOP")
    gate = PolicyGate(PolicyConfig(workspace=r"C:\AI-Workspace"), SPECS, stop)
    broker = ApprovalBroker(timeout_seconds=2)
    store = Store(tmp_path / "sunny.db")
    return PermissionBridge(gate, broker, store), broker, store, stop


def run(coro):
    return asyncio.run(coro)


def test_name_mapping():
    assert sunny_tool_name("mcp__sunny__fs_read") == "fs.read"
    assert sunny_tool_name("mcp__sunny__coding_submit_task") == "coding.submit_task"
    assert sunny_tool_name("Bash") is None
    assert sunny_tool_name("mcp__other__fs_read") is None
    assert sdk_tool_name("coding.submit_task") == "mcp__sunny__coding_submit_task"


def test_builtin_tools_are_refused(parts):
    bridge, *_ = parts
    for name in ("Bash", "Write", "WebFetch", "mcp__evil__run"):
        assert run(bridge.check(name, {})).allowed is False


def test_read_in_workspace_runs_without_asking(parts):
    bridge, broker, store, _ = parts
    result = run(bridge.check("mcp__sunny__fs_read", {"path": r"C:\AI-Workspace\input\a.txt"}))
    assert result.allowed
    assert broker.pending() == []
    assert store.events()[-1]["kind"] == "tool_allowed"


def _ask_and_answer(bridge, broker, sdk_name, args, answer, origin=Origin.USER):
    async def scenario():
        task = asyncio.create_task(bridge.check(sdk_name, args, origin))
        for _ in range(100):
            await asyncio.sleep(0)
            if broker.pending():
                break
        pending = broker.pending()
        assert len(pending) == 1
        answer(pending[0]["id"])
        return await task

    return run(scenario())


def test_owner_approval_lets_the_call_run(parts):
    bridge, broker, *_ = parts
    result = _ask_and_answer(
        bridge, broker, "mcp__sunny__email_send", {"to": "a@example.com"}, lambda i: broker.resolve(i, True)
    )
    assert result.allowed


def test_owner_denial_blocks_the_call(parts):
    bridge, broker, store, _ = parts
    result = _ask_and_answer(
        bridge, broker, "mcp__sunny__email_send", {"to": "a@example.com"}, lambda i: broker.resolve(i, False)
    )
    assert not result.allowed
    assert any(e["kind"] == "approval" for e in store.events())


def test_mira_writes_need_approval(parts):
    bridge, broker, *_ = parts
    result = _ask_and_answer(
        bridge,
        broker,
        "mcp__sunny__fs_write",
        {"path": r"C:\AI-Workspace\output\x.txt"},
        lambda i: broker.resolve(i, False),
        origin=Origin.MIRA,
    )
    assert not result.allowed


def test_stop_denies_pending_and_new_calls(parts):
    bridge, broker, _, stop = parts

    def press_stop(_id):
        stop.set("test")
        broker.deny_all("Emergency stop")

    result = _ask_and_answer(bridge, broker, "mcp__sunny__email_send", {}, press_stop)
    assert not result.allowed
    assert not run(bridge.check("mcp__sunny__fs_read", {"path": r"C:\AI-Workspace\a"})).allowed


def test_approval_after_stop_is_still_denied(parts):
    bridge, broker, _, stop = parts

    def approve_then_stop(i):
        broker.resolve(i, True)
        stop.set("test")

    result = _ask_and_answer(bridge, broker, "mcp__sunny__email_send", {}, approve_then_stop)
    assert not result.allowed


def test_timeout_counts_as_denial(tmp_path):
    stop = StopFlag(tmp_path / "STOP")
    gate = PolicyGate(PolicyConfig(workspace=r"C:\AI-Workspace"), SPECS, stop)
    broker = ApprovalBroker(timeout_seconds=0.05)
    bridge = PermissionBridge(gate, broker, Store(tmp_path / "s.db"))
    result = run(bridge.check("mcp__sunny__email_send", {}))
    assert not result.allowed
    assert broker.pending() == []


def test_resolve_unknown_request_returns_false():
    assert ApprovalBroker().resolve("nope", True) is False
