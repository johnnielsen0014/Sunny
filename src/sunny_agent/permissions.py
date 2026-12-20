"""Connects the Agent SDK's permission callback to Sunny's policy gate.

Every tool call the model makes passes through ``PermissionBridge.check``
before it runs. The bridge maps the SDK tool name to a Sunny tool, asks the
policy gate, waits for the owner when the gate says ASK, and records the
outcome in the audit log. This module does not import the SDK, so the rules
can be tested on any machine; ``session.py`` turns the result into the SDK's
allow or deny objects.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .approvals import ApprovalBroker
from .policy import Origin, PolicyGate, ToolCall, Verdict
from .store import Store

# In-process MCP server name used for Sunny's own tools.
SDK_SERVER = "sunny"
SDK_PREFIX = f"mcp__{SDK_SERVER}__"


def sunny_tool_name(sdk_name: str) -> str | None:
    """``mcp__sunny__fs_read`` -> ``fs.read``. Anything else is not a Sunny tool."""
    if not sdk_name.startswith(SDK_PREFIX):
        return None
    rest = sdk_name[len(SDK_PREFIX):]
    if not rest or "." in rest:
        return None
    group, _, action = rest.partition("_")
    return f"{group}.{action}" if action else group


def sdk_tool_name(name: str) -> str:
    """``fs.read`` -> ``mcp__sunny__fs_read``."""
    return SDK_PREFIX + name.replace(".", "_", 1)


@dataclass(frozen=True)
class PermissionResult:
    allowed: bool
    message: str


class PermissionBridge:
    def __init__(self, gate: PolicyGate, broker: ApprovalBroker, store: Store) -> None:
        self.gate = gate
        self.broker = broker
        self.store = store

    async def check(
        self,
        sdk_name: str,
        args: Mapping[str, Any],
        origin: Origin = Origin.USER,
        task_id: str | None = None,
    ) -> PermissionResult:
        name = sunny_tool_name(sdk_name)
        if name is None:
            # Built-in Claude Code tools are switched off; anything else is refused.
            self.store.log(task_id, "tool_denied", tool=sdk_name, data={"reason": "not a Sunny tool"})
            return PermissionResult(False, f"{sdk_name} is not available in Sunny")

        call = ToolCall(tool=name, args=dict(args), origin=origin, task_id=task_id)
        decision = self.gate.evaluate(call)

        if decision.verdict is Verdict.ALLOW:
            self.store.log(task_id, "tool_allowed", tool=name, data={"reason": decision.reason})
            return PermissionResult(True, decision.reason)

        if decision.verdict is Verdict.DENY:
            self.store.record_approval(task_id, name, call.fingerprint(), "denied_by_policy", decision.reason)
            return PermissionResult(False, decision.reason)

        self.store.log(task_id, "approval_requested", tool=name, data={"reason": decision.reason})
        outcome = await self.broker.ask(call, decision)
        # Check the stop flag again: it may have been pressed while waiting.
        if outcome.approved and self.gate.stop.is_set():
            outcome_text = "Emergency stop pressed while waiting"
            self.store.record_approval(task_id, name, call.fingerprint(), "denied_by_stop", outcome_text)
            return PermissionResult(False, outcome_text)

        verdict = "approved" if outcome.approved else f"denied_by_{outcome.by}"
        self.store.record_approval(task_id, name, call.fingerprint(), verdict, outcome.reason)
        return PermissionResult(outcome.approved, outcome.reason)
