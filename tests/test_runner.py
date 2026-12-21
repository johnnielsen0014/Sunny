import asyncio

import pytest

from sunny_common.states import TaskState
from sunny_agent.approvals import ApprovalBroker
from sunny_agent.policy import Origin
from sunny_agent.runner import CONTINUE_PROMPT, TaskRunner
from sunny_agent.session import TaskOutcome
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store


@pytest.fixture
def parts(tmp_path):
    return Store(tmp_path / "s.db"), ApprovalBroker(), StopFlag(tmp_path / "STOP")


def state(store, task_id):
    return store.get_task(task_id)["state"]


def test_task_completes(parts):
    store, broker, stop = parts

    async def execute(task_id, prompt, origin, resume):
        return TaskOutcome(TaskState.COMPLETED, text="done", session_id="s1")

    async def scenario():
        runner = TaskRunner(store, broker, stop, execute)
        tid = runner.submit("say hi")
        await runner.wait_idle()
        return tid

    tid = asyncio.run(scenario())
    assert state(store, tid) == "completed"
    assert any(e["kind"] == "final_text" for e in store.events(tid))


def test_exception_fails_task_not_service(parts):
    store, broker, stop = parts

    async def execute(*a):
        raise RuntimeError("boom")

    async def scenario():
        runner = TaskRunner(store, broker, stop, execute)
        tid = runner.submit("x")
        await runner.wait_idle()
        return tid

    tid = asyncio.run(scenario())
    assert state(store, tid) == "failed"
    assert "boom" in store.get_task(tid)["detail"]


def test_tasks_run_one_at_a_time(parts):
    store, broker, stop = parts
    active = 0
    peak = 0

    async def execute(*a):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return TaskOutcome(TaskState.COMPLETED)

    async def scenario():
        runner = TaskRunner(store, broker, stop, execute)
        for i in range(3):
            runner.submit(f"t{i}")
        await runner.wait_idle()

    asyncio.run(scenario())
    assert peak == 1


def test_emergency_stop_cancels_running_and_blocks_new(parts):
    store, broker, stop = parts
    started = asyncio.Event

    async def execute(*a):
        await asyncio.sleep(10)
        return TaskOutcome(TaskState.COMPLETED)

    async def scenario():
        runner = TaskRunner(store, broker, stop, execute)
        tid = runner.submit("long")
        await asyncio.sleep(0.01)
        runner.emergency_stop("test")
        await runner.wait_idle()
        with pytest.raises(RuntimeError):
            runner.submit("another")
        return tid

    tid = asyncio.run(scenario())
    assert state(store, tid) == "cancelled"
    assert stop.is_set()


def test_cancel_by_owner(parts):
    store, broker, stop = parts

    async def execute(*a):
        await asyncio.sleep(10)

    async def scenario():
        runner = TaskRunner(store, broker, stop, execute)
        tid = runner.submit("long")
        await asyncio.sleep(0.01)
        assert runner.cancel(tid)
        await runner.wait_idle()
        return tid

    tid = asyncio.run(scenario())
    assert state(store, tid) == "cancelled"
    assert store.get_task(tid)["detail"] == "Cancelled by the owner"


def test_usage_limit_then_continue_resumes_session(parts):
    store, broker, stop = parts
    calls = []

    async def execute(task_id, prompt, origin, resume):
        calls.append((prompt, resume))
        if len(calls) == 1:
            return TaskOutcome(TaskState.USAGE_LIMIT_REACHED, session_id="s1")
        return TaskOutcome(TaskState.COMPLETED, session_id="s1")

    async def scenario():
        runner = TaskRunner(store, broker, stop, execute)
        tid = runner.submit("big job", Origin.MIRA)
        await runner.wait_idle()
        assert state(store, tid) == "usage_limit_reached"
        runner.continue_task(tid)
        await runner.wait_idle()
        return tid

    tid = asyncio.run(scenario())
    assert state(store, tid) == "completed"
    assert calls[1] == (CONTINUE_PROMPT, "s1")


def test_continue_refused_unless_paused(parts):
    store, broker, stop = parts

    async def execute(*a):
        return TaskOutcome(TaskState.COMPLETED)

    async def scenario():
        runner = TaskRunner(store, broker, stop, execute)
        tid = runner.submit("x")
        await runner.wait_idle()
        with pytest.raises(ValueError):
            runner.continue_task(tid)

    asyncio.run(scenario())
