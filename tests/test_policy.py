import pytest

from sunny_agent.policy import (
    ApprovalBook,
    Origin,
    PolicyConfig,
    PolicyGate,
    Risk,
    ToolCall,
    ToolSpec,
    Verdict,
)
from sunny_agent.stopflag import StopFlag

SPECS = {
    s.name: s
    for s in [
        ToolSpec("fs.read", Risk.READ),
        ToolSpec("fs.write", Risk.LOCAL_WRITE),
        ToolSpec("fs.delete", Risk.LOCAL_WRITE),
        ToolSpec("app.launch", Risk.LOCAL_WRITE),
        ToolSpec("browser.navigate", Risk.READ),
        ToolSpec("email.send", Risk.EXTERNAL, always_ask=True),
        ToolSpec("coding.submit_task", Risk.LOCAL_WRITE),
    ]
}


@pytest.fixture
def gate(tmp_path):
    config = PolicyConfig(
        workspace=r"C:\AI-Workspace",
        user_writable_roots=(r"C:\Users\sunny-op\Downloads", r"C:\Users\sunny-op\AppData\Local\Temp"),
        denied_domains=("paypal.com",),
    )
    return PolicyGate(config, SPECS, StopFlag(tmp_path / "STOP"))


def verdict(gate, tool, origin=Origin.USER, **args):
    return gate.evaluate(ToolCall(tool, args, origin)).verdict


def test_unknown_tool_is_denied(gate):
    assert verdict(gate, "shell.run", command="format c:") is Verdict.DENY


def test_workspace_reads_and_writes_are_allowed(gate):
    assert verdict(gate, "fs.read", path=r"C:\AI-Workspace\input\notes.txt") is Verdict.ALLOW
    assert verdict(gate, "fs.write", path=r"c:\ai-workspace\output\today.txt") is Verdict.ALLOW


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Users\sunny-op\Documents\secret.txt",
        r"C:\AI-Workspace\..\Windows\System32\drivers\etc\hosts",
        r"C:\AI-Workspace-evil\x.txt",
        r"D:\AI-Workspace\x.txt",
    ],
)
def test_paths_outside_workspace_need_approval(gate, path):
    assert verdict(gate, "fs.read", path=path) is Verdict.ASK


def test_bulk_delete_needs_approval(gate):
    # fs.delete is LOCAL_WRITE: small deletes inside the workspace run, bulk ones ask.
    few = [rf"C:\AI-Workspace\working\f{i}.txt" for i in range(20)]
    many = [rf"C:\AI-Workspace\working\f{i}.txt" for i in range(21)]
    assert verdict(gate, "fs.delete", paths=few) is Verdict.ALLOW
    assert verdict(gate, "fs.delete", paths=many) is Verdict.ASK


def test_installers_and_downloaded_programs_need_approval(gate):
    assert verdict(gate, "app.launch", program="notepad.exe") is Verdict.ALLOW
    assert verdict(gate, "app.launch", program=r"C:\Program Files\Mozilla Firefox\firefox.exe") is Verdict.ALLOW
    assert verdict(gate, "app.launch", program=r"C:\Users\sunny-op\Downloads\tool.exe") is Verdict.ASK
    assert verdict(gate, "app.launch", program=r"C:\AI-Workspace\working\run.ps1") is Verdict.ASK
    assert verdict(gate, "app.launch", program="ChromeSetup.exe") is Verdict.ASK
    assert verdict(gate, "app.launch", program=r"C:\Temp\thing.msi") is Verdict.ASK


def test_banking_is_never_allowed(gate):
    assert verdict(gate, "browser.navigate", url="https://www.commbank.com.au/") is Verdict.DENY
    assert verdict(gate, "browser.navigate", url="netbank.example.com/login") is Verdict.DENY
    assert verdict(gate, "browser.navigate", url="https://www.paypal.com/signin") is Verdict.DENY
    assert verdict(gate, "browser.navigate", url="https://en.wikipedia.org/wiki/Sun") is Verdict.ALLOW


def test_always_ask_tools(gate):
    assert verdict(gate, "email.send", to="a@example.com", body="hi") is Verdict.ASK


def test_mira_requests_need_approval_beyond_reading(gate):
    assert verdict(gate, "fs.read", Origin.MIRA, path=r"C:\AI-Workspace\output\a.txt") is Verdict.ALLOW
    assert verdict(gate, "fs.write", Origin.MIRA, path=r"C:\AI-Workspace\output\a.txt") is Verdict.ASK


def test_emergency_stop_denies_everything(gate):
    gate.stop.set("hotkey")
    decision = gate.evaluate(ToolCall("fs.read", {"path": r"C:\AI-Workspace\a.txt"}))
    assert decision.verdict is Verdict.DENY
    assert "hotkey" in decision.reason
    gate.stop.clear()
    assert verdict(gate, "fs.read", path=r"C:\AI-Workspace\a.txt") is Verdict.ALLOW


def test_stop_file_from_another_process_is_seen(tmp_path):
    flag_path = tmp_path / "STOP"
    flag = StopFlag(flag_path)
    assert not flag.is_set()
    flag_path.write_text("watchdog")
    assert flag.is_set()
    assert flag.reason() == "watchdog"


def test_approval_is_single_use_and_bound_to_exact_arguments():
    book = ApprovalBook()
    call = ToolCall("email.send", {"to": "a@example.com", "body": "hi"})
    other = ToolCall("email.send", {"to": "b@example.com", "body": "hi"})
    book.grant(call)
    assert not book.consume(other)
    assert book.consume(call)
    assert not book.consume(call)


@pytest.mark.parametrize("url", [
    "https://www.commbank.com.au/", "https://my.westpac.com.au/login", "https://www.paypal.com/au", "https://ib.nab.com.au/",
])
def test_known_banking_sites_are_always_denied(gate, url):
    assert verdict(gate, "browser.navigate", url=url) is Verdict.DENY
