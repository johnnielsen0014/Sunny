"""Runs tasks in the background and keeps their state in the store.

Only one task runs at a time on the Surface (there is one desktop). Others
wait in the queue. The emergency stop cancels everything and denies every
pending approval without involving the model.
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable

from sunny_common.states import TaskState

from .approvals import ApprovalBroker
from .policy import Origin
from .session import TaskOutcome
from .stopflag import StopFlag
from .store import Store

# execute(task_id, prompt, origin, resume_session_id) -> TaskOutcome
Execute = Callable[[str, str, Origin, "str | None"], Awaitable[TaskOutcome]]

CONTINUE_PROMPT = "The usage limit has reset and the owner said continue. Carry on with the task."


class TaskRunner:
    def __init__(self, store: Store, broker: ApprovalBroker, stop: StopFlag, execute: Execute) -> None:
        self.store = store
        self.broker = broker
        self.stop_flag = stop
        self.execute = execute
        self._lock = asyncio.Lock()
        self._tasks: dict[str, asyncio.Task] = {}
        self._sessions: dict[str, str] = {}
        self._origins: dict[str, Origin] = {}
        # Called with a task id when the owner cancels it, and on emergency stop (task id None),
        # so remote coding jobs are cancelled too.
        self.on_cancel: Callable[[str | None], Any] | None = None

    def submit(self, prompt: str, origin: Origin = Origin.USER) -> str:
        if self.stop_flag.is_set():
            raise RuntimeError("Emergency stop is active; resume before starting new tasks")
        task_id = self.store.create_task(prompt[:200], origin.value)
        self.store.log(task_id, "prompt", data={"text": prompt})
        self._origins[task_id] = origin
        self._start(task_id, prompt, origin, None)
        return task_id

    def continue_task(self, task_id: str) -> None:
        """The owner said continue after the plan's usage limit."""
        task = self.store.get_task(task_id)
        if task is None or task["state"] != TaskState.USAGE_LIMIT_REACHED.value:
            raise ValueError("Only a task paused at the usage limit can be continued")
        if self.stop_flag.is_set():
            raise RuntimeError("Emergency stop is active")
        self._start(task_id, CONTINUE_PROMPT, self._origins.get(task_id, Origin.USER), self._sessions.get(task_id))

    def _notify_cancel(self, task_id: str | None) -> None:
        if self.on_cancel is None:
            return
        try:
            result = self.on_cancel(task_id)
            if asyncio.iscoroutine(result):
                asyncio.get_running_loop().create_task(result)
        except Exception:  # noqa: BLE001 - cancelling local work must never fail because of Dusk
            pass

    def cancel(self, task_id: str) -> bool:
        self._notify_cancel(task_id)
        running = self._tasks.get(task_id)
        if running and not running.done():
            running.cancel()
            return True
        task = self.store.get_task(task_id)
        if task and not TaskState(task["state"]).is_final:
            self.store.set_state(task_id, TaskState.CANCELLED, "Cancelled by the owner")
            return True
        return False

    def emergency_stop(self, reason: str = "Emergency stop") -> None:
        self.stop_flag.set(reason)
        self.broker.deny_all(reason)
        for running in list(self._tasks.values()):
            if not running.done():
                running.cancel()
        self.store.log(None, "emergency_stop", data={"reason": reason})
        self._notify_cancel(None)

    def running_ids(self) -> list[str]:
        return [tid for tid, t in self._tasks.items() if not t.done()]

    async def wait_idle(self) -> None:
        pending = [t for t in self._tasks.values() if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _start(self, task_id: str, prompt: str, origin: Origin, resume: str | None) -> None:
        self._tasks[task_id] = asyncio.get_running_loop().create_task(self._run(task_id, prompt, origin, resume))

    async def _run(self, task_id: str, prompt: str, origin: Origin, resume: str | None) -> None:
        try:
            async with self._lock:
                if self.stop_flag.is_set():
                    self.store.set_state(task_id, TaskState.CANCELLED, "Emergency stop")
                    return
                self.store.set_state(task_id, TaskState.RUNNING)
                outcome = await self.execute(task_id, prompt, origin, resume)
        except asyncio.CancelledError:
            reason = "Emergency stop" if self.stop_flag.is_set() else "Cancelled by the owner"
            self._final(task_id, TaskState.CANCELLED, reason)
            return
        except Exception as exc:  # noqa: BLE001 - any failure ends the task, never the service
            self._final(task_id, TaskState.FAILED, f"{type(exc).__name__}: {exc}")
            return
        if outcome.session_id:
            self._sessions[task_id] = outcome.session_id
        if outcome.text:
            self.store.log(task_id, "final_text", data={"text": outcome.text})
        self._final(task_id, outcome.state, outcome.detail)

    def _final(self, task_id: str, state: TaskState, detail: str | None) -> None:
        task = self.store.get_task(task_id)
        if task is None or TaskState(task["state"]).is_final:
            return
        if state is TaskState.RUNNING:
            state = TaskState.FAILED
        try:
            self.store.set_state(task_id, state, detail)
        except Exception:  # noqa: BLE001
            self.store.set_state(task_id, TaskState.FAILED, detail)
