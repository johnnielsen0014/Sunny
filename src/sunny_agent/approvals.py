"""Pending approvals that the owner answers in Sunny's UI.

The model never sees or answers these. A tool call that the policy gate marks
ASK waits here until the owner approves or denies it in the UI, the request
times out, or the emergency stop is pressed. Anything other than an explicit
approval counts as a denial.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from .policy import Decision, ToolCall


@dataclass
class ApprovalRequest:
    id: str
    call: ToolCall
    decision: Decision
    created_at: str
    future: asyncio.Future = field(repr=False)

    def summary(self) -> dict[str, Any]:
        """What the UI shows. Arguments are shown as given; the UI escapes them."""
        return {
            "id": self.id,
            "tool": self.call.tool,
            "args": dict(self.call.args),
            "origin": self.call.origin.value,
            "task_id": self.call.task_id,
            "reason": self.decision.reason,
            "created_at": self.created_at,
        }


@dataclass(frozen=True)
class ApprovalOutcome:
    approved: bool
    by: str
    reason: str


class ApprovalBroker:
    def __init__(self, timeout_seconds: float = 15 * 60) -> None:
        self.timeout_seconds = timeout_seconds
        self._pending: dict[str, ApprovalRequest] = {}

    def pending(self) -> list[dict[str, Any]]:
        return [r.summary() for r in self._pending.values()]

    async def ask(self, call: ToolCall, decision: Decision) -> ApprovalOutcome:
        loop = asyncio.get_running_loop()
        req = ApprovalRequest(
            id=uuid.uuid4().hex,
            call=call,
            decision=decision,
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            future=loop.create_future(),
        )
        self._pending[req.id] = req
        try:
            return await asyncio.wait_for(asyncio.shield(req.future), self.timeout_seconds)
        except asyncio.TimeoutError:
            return ApprovalOutcome(False, "timeout", "No answer before the approval timed out")
        finally:
            self._pending.pop(req.id, None)

    def resolve(self, request_id: str, approved: bool, by: str = "owner", reason: str = "") -> bool:
        """Called by the UI. Returns False if the request no longer exists."""
        req = self._pending.get(request_id)
        if req is None or req.future.done():
            return False
        _settle(req.future, ApprovalOutcome(approved, by, reason or ("Approved" if approved else "Denied")))
        return True

    def deny_all(self, reason: str) -> int:
        """Used by the emergency stop."""
        count = 0
        for req in list(self._pending.values()):
            if not req.future.done():
                _settle(req.future, ApprovalOutcome(False, "stop", reason))
                count += 1
        return count


def _settle(future: asyncio.Future, outcome: ApprovalOutcome) -> None:
    """Sets the result on the future's own event loop, from any thread."""

    def _set() -> None:
        if not future.done():
            future.set_result(outcome)

    loop = future.get_loop()
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        _set()
    else:
        loop.call_soon_threadsafe(_set)
