import asyncio

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    RateLimitEvent,
    RateLimitInfo,
    ResultMessage,
    SystemMessage,
    TextBlock,
    ToolUseBlock,
    create_sdk_mcp_server,
)

from sunny_common.states import TaskState
from sunny_agent.approvals import ApprovalBroker
from sunny_agent.permissions import PermissionBridge
from sunny_agent.policy import Origin, PolicyConfig, PolicyGate, Risk, ToolSpec
from sunny_agent.session import SessionSettings, build_options, run_task
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store

SPECS = {"fs.read": ToolSpec("fs.read", Risk.READ), "email.send": ToolSpec("email.send", Risk.EXTERNAL)}


def init(api_key_source="none"):
    return SystemMessage("init", {"session_id": "s1", "model": "claude-sonnet-5-5", "apiKeySource": api_key_source})


def result(is_error=False):
    return ResultMessage("success", 10, 5, is_error, 2, "s1", result="err" if is_error else "ok")


def assistant(*blocks):
    return AssistantMessage(list(blocks), "claude-sonnet-5-5")


class FakeClient:
    def __init__(self, messages):
        self.messages = messages
        self.prompts = []

    def __call__(self, options):
        self.options = options
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def query(self, prompt):
        self.prompts.append(prompt)

    async def receive_response(self):
        for m in self.messages:
            yield m


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-be-removed")
    store = Store(tmp_path / "s.db")
    gate = PolicyGate(PolicyConfig(workspace=r"C:\AI-Workspace"), SPECS, StopFlag(tmp_path / "STOP"))
    bridge = PermissionBridge(gate, ApprovalBroker(timeout_seconds=0.05), store)
    settings = SessionSettings(model="claude-sonnet-5-5", workspace=str(tmp_path))
    task_id = store.create_task("t")
    options = build_options(settings, bridge, create_sdk_mcp_server("sunny"), Origin.USER, task_id)
    return store, settings, task_id, options


def go(env, messages):
    store, settings, task_id, options = env
    client = FakeClient(messages)
    return asyncio.run(run_task("hello", task_id, store, options, settings, client_factory=client)), client


def test_options_lock_down_the_session(env):
    *_, options = env
    assert options.tools == []
    assert options.setting_sources == []
    assert options.strict_mcp_config is True
    assert list(options.mcp_servers) == ["sunny"]
    matcher = options.hooks["PreToolUse"][0]
    assert matcher.on_failure == "block"
    assert matcher.timeout > 0.05


def test_completed_task_collects_text(env, monkeypatch):
    import os

    outcome, client = go(env, [init(), assistant(TextBlock("Done."), ToolUseBlock("1", "mcp__sunny__fs_read", {})), result()])
    assert outcome.state is TaskState.COMPLETED
    assert outcome.text == "Done."
    assert outcome.tool_uses == ["mcp__sunny__fs_read"]
    assert client.prompts == ["hello"]
    assert "ANTHROPIC_API_KEY" not in os.environ


def test_api_key_login_is_refused(env):
    outcome, _ = go(env, [init("ANTHROPIC_API_KEY"), assistant(TextBlock("hi")), result()])
    assert outcome.state is TaskState.FAILED
    assert outcome.text == ""
    store = env[0]
    assert any(e["kind"] == "auth_refused" for e in store.events())


def test_output_before_init_is_refused(env):
    outcome, _ = go(env, [assistant(TextBlock("hi")), result()])
    assert outcome.state is TaskState.FAILED


def test_error_result_fails_task(env):
    outcome, _ = go(env, [init(), result(is_error=True)])
    assert outcome.state is TaskState.FAILED
    assert outcome.detail == "err"


def test_usage_limit_pauses_task(env):
    limit = RateLimitEvent(RateLimitInfo(status="rejected", resets_at=1767000000), "u1", "s1")
    outcome, _ = go(env, [init(), limit, result(is_error=True)])
    assert outcome.state is TaskState.USAGE_LIMIT_REACHED
    assert outcome.resets_at == 1767000000


def _hook(options):
    return options.hooks["PreToolUse"][0].hooks[0]


def test_hook_allows_safe_reads_and_blocks_builtins(env):
    *_, options = env
    hook = _hook(options)
    ok = asyncio.run(hook({"tool_name": "mcp__sunny__fs_read", "tool_input": {"path": r"C:\AI-Workspace\a"}}, "1", None))
    assert ok["hookSpecificOutput"]["permissionDecision"] == "allow"
    bad = asyncio.run(hook({"tool_name": "Bash", "tool_input": {"command": "whoami"}}, "2", None))
    assert bad["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_hook_denies_unanswered_approval(env):
    *_, options = env
    out = asyncio.run(_hook(options)({"tool_name": "mcp__sunny__email_send", "tool_input": {}}, "3", None))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
