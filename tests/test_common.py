import pytest

from sunny_common.claude_auth import ApiKeyLoginRefused, check_init_message, scrub_environment
from sunny_common.redaction import redact
from sunny_common.states import TaskState, can_transition


def test_scrub_environment_removes_api_key_variables():
    env = {"ANTHROPIC_API_KEY": "x", "CLAUDE_CODE_USE_BEDROCK": "1", "PATH": "/bin"}
    removed = scrub_environment(env)
    assert set(removed) == {"ANTHROPIC_API_KEY", "CLAUDE_CODE_USE_BEDROCK"}
    assert env == {"PATH": "/bin"}


def test_subscription_login_is_accepted():
    check_init_message({"apiKeySource": "none"})


@pytest.mark.parametrize("source", ["ANTHROPIC_API_KEY", "apiKeyHelper", "/login managed key", None])
def test_any_api_key_source_is_refused(source):
    with pytest.raises(ApiKeyLoginRefused):
        check_init_message({"apiKeySource": source})


def test_unknown_auth_mode_is_refused():
    with pytest.raises(ApiKeyLoginRefused):
        check_init_message({"apiKeySource": "none"}, auth_mode="api_key")


@pytest.mark.parametrize(
    "secret",
    [
        "sk-ant-api03-" + "a" * 40,
        "ghp_" + "b" * 36,
        "github_pat_" + "c" * 60,
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop",
        "tvly-" + "d" * 32,
    ],
)
def test_redact_removes_known_token_shapes(secret):
    out = redact(f"value {secret} end")
    assert secret not in out
    assert "REDACTED" in out


def test_redact_removes_assignments_and_bearer():
    out = redact("HA_TOKEN=abcdef123456 and Authorization: Bearer abcdefghijklmnopqrstuvwxyz")
    assert "abcdef123456" not in out
    assert "abcdefghijklmnopqrstuvwxyz" not in out


def test_redact_keeps_ordinary_text():
    text = "Saved today's tasks to C:\\AI-Workspace\\output\\tasks.txt"
    assert redact(text) == text


def test_state_transitions():
    assert can_transition(TaskState.QUEUED, TaskState.RUNNING)
    assert can_transition(TaskState.RUNNING, TaskState.USAGE_LIMIT_REACHED)
    assert can_transition(TaskState.USAGE_LIMIT_REACHED, TaskState.RUNNING)
    assert not can_transition(TaskState.COMPLETED, TaskState.RUNNING)
    assert TaskState.CANCELLED.is_final
