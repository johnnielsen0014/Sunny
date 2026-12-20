import pytest

from sunny_agent.store import InvalidTransition, Store
from sunny_common.states import TaskState


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "sunny.db")


def test_task_lifecycle_and_audit(store):
    task_id = store.create_task("Write today's tasks in Notepad")
    store.set_state(task_id, TaskState.RUNNING)
    store.set_state(task_id, TaskState.COMPLETED, "Saved and verified")
    task = store.get_task(task_id)
    assert task["state"] == "completed"
    kinds = [e["kind"] for e in store.events(task_id)]
    assert kinds == ["task_created", "state", "state"]


def test_invalid_transition_is_refused(store):
    task_id = store.create_task("x")
    store.set_state(task_id, TaskState.CANCELLED)
    with pytest.raises(InvalidTransition):
        store.set_state(task_id, TaskState.RUNNING)


def test_state_survives_reopen_and_running_tasks_fail_on_recovery(tmp_path):
    path = tmp_path / "sunny.db"
    first = Store(path)
    running = first.create_task("long job")
    first.set_state(running, TaskState.RUNNING)
    queued = first.create_task("waiting job")

    second = Store(path)
    assert second.recover_after_restart() == [running]
    assert second.get_task(running)["state"] == "failed"
    assert second.get_task(queued)["state"] == "queued"


def test_secrets_are_redacted_in_logs(store):
    store.log(None, "tool_result", tool="fs.read", data={"text": "HA_TOKEN=supersecretvalue"})
    assert "supersecretvalue" not in store.events()[-1]["data"]


def test_approvals_are_recorded(store):
    task_id = store.create_task("send email")
    store.record_approval(task_id, "email.send", "abc123", "approved", "owner clicked approve")
    assert store.events(task_id)[-1]["kind"] == "approval"
