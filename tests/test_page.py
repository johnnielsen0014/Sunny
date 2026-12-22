"""Sunny's page in a real Chromium, clicked like the owner would. Skipped where no browser is available
(set SUNNY_TEST_CHROMIUM to a Chromium executable to run it)."""

import asyncio
import json
import contextlib
import os
import threading
import time
from datetime import datetime

import httpx
import pytest
import uvicorn

from claude_agent_sdk import AssistantMessage, ResultMessage, SystemMessage, TextBlock

from sunny_agent.approvals import ApprovalBroker
from sunny_agent.chat import BRIEF_REQUEST, ChatService
from sunny_agent.memory import MemoryStore
from sunny_agent.vault import Vault
from sunny_agent.coding import WorkerClient
from sunny_agent.coding_jobs import CodingJobs
from sunny_agent.dusk_status import DuskMonitor
from sunny_agent.permissions import PermissionBridge
from sunny_agent.policy import PolicyConfig, PolicyGate
from sunny_agent.runner import TaskRunner
from sunny_agent.session import SessionSettings, TaskOutcome
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store
from sunny_agent.tools.registry import SPECS
from sunny_agent.views import ScreenshotView
from sunny_agent.web import create_app
from sunny_common.states import TaskState
from sunny_worker.jobs import JobRunner, RepoPolicy, WorkerSettings
from sunny_worker.jobstore import JobStore
from sunny_worker.server import create_app as create_worker
from fake_embedder import FakeEmbedder

CHROMIUM = os.environ.get("SUNNY_TEST_CHROMIUM") or ("/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None)
pytestmark = pytest.mark.skipif(not CHROMIUM, reason="needs Playwright and a Chromium")

REPO = "johnnielsen0014/sunny"
WORKSPACE = r"C:\AI-Workspace"
OLD_FILES = [rf"{WORKSPACE}\screens\2026-12-{10 + i // 5:02}-{i:02}.png" for i in range(23)]


class Talker:
    """Stands in for Claude in chat mode: answers each message after a short pause."""

    def __init__(self, options):
        self.options = options

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def query(self, prompt):
        self.prompt = prompt

    async def receive_response(self):
        yield SystemMessage("init", {"session_id": "chat-1", "apiKeySource": "none"})
        await asyncio.sleep(0.3)
        if self.prompt.startswith('Chat "'):  # the background summary
            text = json.dumps({"summary": "Talked about a habit tracker.", "facts": ["Owner wants reminders at dusk"]})
        elif self.prompt == BRIEF_REQUEST:
            text = "Build a habit tracker page\n\nGoal: a page that nudges the owner at dusk."
        else:
            text = "A <b>habit</b> tracker that nudges you at dusk.\n\nWant to sketch the screens?"
        yield AssistantMessage([TextBlock(text)], "claude-sonnet-5-5")
        yield ResultMessage("success", 10, 5, False, 1, "chat-1", result="ok")


class Sunny:
    """The real page, runner, policy gate and approvals; only Claude and the desktop are faked."""

    def __init__(self, tmp_path):
        self.shots = tmp_path / "shots"
        self.shots.mkdir()
        self.store = Store(tmp_path / "s.db")
        self.broker = ApprovalBroker()
        self.stop = StopFlag(tmp_path / "STOP")
        self.bridge = PermissionBridge(PolicyGate(PolicyConfig(workspace=WORKSPACE), SPECS, self.stop), self.broker, self.store)
        self.deleted = False
        self.wstore = JobStore(tmp_path / "jobs.db")
        worker = create_worker(self.wstore, JobRunner(self.wstore, None, None, None, WorkerSettings(repos={REPO: RepoPolicy()})),
                               "k" * 40, ("192.168.30.10",))
        client = WorkerClient("https://192.168.40.10:8443", lambda: "k" * 40, verify=True)
        client.transport = httpx.ASGITransport(app=worker, client=("192.168.30.10", 5000))
        self.jobs = CodingJobs(client, self.store, self.stop, [REPO], interval=0.2)
        self.runner = TaskRunner(self.store, self.broker, self.stop, self.execute)
        self.memory = MemoryStore(self.store)
        self.vault = Vault(self.store, tmp_path / "vault", self.stop, FakeEmbedder())
        self.vault.ensure()
        self.chat = ChatService(self.store, self.stop, SessionSettings(model="m", workspace=str(tmp_path)),
                                client_factory=Talker, suggest=self.memory.suggest)

    async def tool(self, task_id, origin, name, args):
        self.store.log(task_id, "tool_use", tool="mcp__sunny__" + name, data={"input": args})
        return (await self.bridge.check("mcp__sunny__" + name, args, origin, task_id)).allowed

    async def execute(self, task_id, prompt, origin, resume):
        if "screenshots" in prompt:
            await self.tool(task_id, origin, "fs_list", {"path": WORKSPACE + r"\screens"})
            self.store.log(task_id, "assistant_text", data={"text": "61 files, 23 of them older than seven days."})
            self.deleted = await self.tool(task_id, origin, "fs_delete", {"paths": OLD_FILES})
        elif "search" in prompt:
            await self.jobs.submit(task_id, REPO, prompt)
        else:
            self.store.log(task_id, "assistant_text", data={"text": "<img src=x onerror=\"document.title='owned'\">"})
        return TaskOutcome(TaskState.COMPLETED)

    def picture(self, png):
        (self.shots / f"{datetime.now():%Y%m%d-%H%M%S-%f}.png").write_bytes(png)

    async def online(self):
        return "online"

    def app(self):
        return create_app(self.store, self.broker, self.stop, self.runner, token="page-token", poll_seconds=0.05,
                          dusk=DuskMonitor(self.online), jobs=self.jobs, chat=self.chat, memory=self.memory, vault=self.vault, screenshots=ScreenshotView(self.shots))


@contextlib.contextmanager
def serving(sunny):
    server = uvicorn.Server(uvicorn.Config(sunny.app(), host="127.0.0.1", port=0, log_level="warning", timeout_graceful_shutdown=1))

    async def main():
        watching = asyncio.create_task(sunny.jobs.run())
        await server.serve()
        watching.cancel()

    thread = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/"
    finally:
        server.should_exit = True
        thread.join(10)


@pytest.fixture
def opened(tmp_path):
    from playwright.sync_api import sync_playwright

    sunny = Sunny(tmp_path)
    with serving(sunny) as url, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROMIUM)
        page = browser.new_page(viewport={"width": 1440, "height": 870},
                                device_scale_factor=2 if os.environ.get("SUNNY_SCREENSHOT_DIR") else 1)
        page.set_default_timeout(8000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        page.goto(url)
        yield sunny, page
        browser.close()
    assert errors == []


def start(page, text):
    page.fill("#prompt", text)
    page.press("#prompt", "Enter")


def test_approving_from_the_page(opened):
    sunny, page = opened
    start(page, "Clear out screenshots older than a week")
    page.wait_for_selector(".approval")
    card = page.inner_text(".approval")
    assert "Delete 23 items" in card and all(f in card for f in OLD_FILES)
    page.wait_for_selector("#dawn:has-text('Waiting for you')")
    steps = page.inner_text("#detail")
    assert "You asked: Clear out screenshots older than a week" in steps and rf"Listing {WORKSPACE}\screens" in steps
    assert "Paused to ask you" in steps and "{" not in steps
    assert not sunny.deleted
    page.click("#tabs >> text=Dusk")  # approvals stay in reach on every tab
    page.click("text=Approve once")
    page.wait_for_selector("#detail:has-text('You approved it')")
    page.wait_for_selector("#detail .step:has-text('Done')")
    assert sunny.deleted and page.locator(".approval").count() == 0


def test_denying_from_the_page(opened):
    sunny, page = opened
    start(page, "Clear out screenshots older than a week")
    page.click("text=Deny")
    page.wait_for_selector("#detail:has-text('You denied it')")
    assert not sunny.deleted


def test_text_is_never_run_as_html_and_raw_events_are_available(opened):
    _, page = opened
    start(page, "say something odd")
    page.wait_for_selector("#detail:has-text('<img src=x')")
    assert page.locator("#detail img").count() == 0 and page.title() == "Sunny"
    page.click("text=Technical details")
    page.wait_for_selector("#detail:has-text('task_created')")


def test_tabs_show_dawns_picture_and_dusks_log(opened):
    import io

    from PIL import Image

    sunny, page = opened
    assert page.is_visible("#shotempty")
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), "teal").save(buf, "PNG")
    sunny.picture(buf.getvalue())
    start(page, "Add a search function to Sunny")
    page.wait_for_selector("#shot")
    assert page.locator("#shot").evaluate("async e => { await e.decode(); return e.naturalWidth; }") == 60
    assert not page.is_visible("#log")

    page.wait_for_selector("#jobs .job")
    [job] = sunny.wstore.list()
    sunny.wstore.set_state(job["id"], TaskState.RUNNING)
    sunny.wstore.log(job["id"], "running tests")
    page.wait_for_selector("#jobs .tail:has-text('running tests')")
    page.click("#tabs >> text=All")
    page.wait_for_selector("#log:has-text('running tests')")
    assert page.is_visible("#shot")
    page.click("#dusk")
    assert not page.is_visible("#shot") and page.is_visible("#joblist .job") and not page.is_visible("#detail")
    page.click(".task")
    assert page.is_visible("#detail") and not page.is_visible("#joblist")


def test_stop_and_resume_buttons(opened):
    sunny, page = opened
    start(page, "Clear out screenshots older than a week")
    page.wait_for_selector(".approval")
    page.click("#stop")
    page.wait_for_selector("#stopped")
    page.wait_for_selector("#dawn:has-text('Stopped')")
    assert sunny.stop.is_set() and not sunny.deleted and page.locator(".approval").count() == 0
    page.click("#resume")
    page.wait_for_selector("#stopped", state="hidden")
    assert not sunny.stop.is_set()


@pytest.mark.parametrize("width", [1440, 1000, 390])
def test_no_sideways_scrolling(opened, width):
    _, page = opened
    page.set_viewport_size({"width": width, "height": 800})
    start(page, "Clear out screenshots older than a week")
    page.wait_for_selector(".approval")
    page.click("#tabs >> text=All")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_chatting_runs_nothing_until_the_owner_starts_the_brief(opened):
    sunny, page = opened
    page.click("#mode-chat")
    assert page.text_content("#send") == "Send"
    start(page, "Ideas for a small app?")
    page.wait_for_selector(".msg.assistant")
    reply = page.text_content(".msg.assistant")
    assert "A <b>habit</b> tracker" in reply  # shown as text, never as HTML
    assert page.locator(".msg.assistant b").count() == 0
    assert page.text_content("#chats").startswith("Ideas for a small app?")
    assert page.is_visible("#stage")  # the chat sits under Dawn and Dusk, not over them
    assert sunny.store.list_tasks() == []

    page.click(".msgs .next >> text=Make this a task")
    brief = page.wait_for_selector(".brief textarea")
    assert brief.input_value().startswith("Build a habit tracker page")
    assert sunny.store.list_tasks() == []
    brief.fill("Build a habit tracker page\n\nGoal: nudge me at 8 pm.")
    page.click(".brief >> text=Start task")
    page.wait_for_selector(".step")
    [task] = sunny.store.list_tasks()
    prompt = json.loads(next(e for e in sunny.store.events(task["id"]) if e["kind"] == "prompt")["data"])["text"]
    assert prompt.startswith("Build a habit tracker page\n\nGoal: nudge me at 8 pm.")
    assert "Owner: Ideas for a small app?" in prompt
    assert BRIEF_REQUEST not in prompt
    assert page.text_content("#send") == "Start task"

    page.click("#mode-chat")
    page.wait_for_selector(".started")
    assert page.locator(".brief textarea").count() == 0  # a used brief cannot start a second task


def test_memory_from_the_page_and_from_a_chat(opened):
    import re

    from playwright.sync_api import expect

    sunny, page = opened
    page.click("#memorybtn")
    page.wait_for_selector("#memoryview textarea")
    page.fill("#memoryview textarea", "I'm in Sydney. Short answers please.")
    page.click("#memoryview >> text=Add note")
    page.wait_for_selector(".note >> text=I'm in Sydney. Short answers please.")
    assert page.text_content("#memorycount") == "1 note kept"

    page.click(".note >> text=Edit")
    page.fill(".note textarea", "I'm in Sydney.")
    page.click(".note >> text=Save")
    page.wait_for_selector(".note .text >> text=I'm in Sydney.")
    assert sunny.memory.list()[0]["text"] == "I'm in Sydney."

    page.click("#mode-chat")
    start(page, "Ideas for a small app?")
    page.wait_for_selector(".msg.assistant")
    page.click(".msg.assistant .remember")
    expect(page.locator("#memoryview textarea")).to_have_value(re.compile("habit"))
    page.fill("#memoryview textarea", "Idea: habit tracker that nudges at dusk")
    page.click("#memoryview >> text=Remember this")
    page.wait_for_selector(".note >> text=Idea: habit tracker that nudges at dusk")
    assert sunny.memory.list()[0]["source"] == "chat"
    assert page.text_content("#memorycount").startswith("2 notes kept")

    page.click(".note:not(.suggested) >> nth=1 >> text=Delete")
    page.click(".note:not(.suggested) >> nth=1 >> text=Delete")
    expect(page.locator(".note:not(.suggested)")).to_have_count(1)
    assert len(sunny.memory.list()) == 1


def test_make_this_a_task_stays_in_view_in_a_long_chat(opened):
    from playwright.sync_api import expect

    sunny, page = opened
    cid = sunny.chat.db.create("A long talk")
    for i in range(30):
        sunny.chat.db.add(cid, "user" if i % 2 == 0 else "assistant", f"Message {i}\n" + "More detail. " * 60)
    sunny.chat.db.update(cid, session_id="s1")
    page.reload()
    page.click("#chats >> text=A long talk")
    page.wait_for_selector("text=Message 29")
    expect(page.locator("#chatview > .head >> text=Make this a task")).to_be_in_viewport()
    expect(page.locator(".msgs .next >> text=Make this a task")).to_be_in_viewport()


def test_chat_width_can_be_dragged_and_is_kept(opened):
    sunny, page = opened
    cid = sunny.chat.db.create("Width check")
    sunny.chat.db.add(cid, "user", "hello")
    page.reload()
    page.click("#chats >> text=Width check")
    page.wait_for_selector("#chatview .grip")
    box = page.locator("#chatview").bounding_box()
    grip = page.locator("#chatview .grip").bounding_box()
    lower = page.locator("#lower").bounding_box()
    y = lower["y"] + lower["height"] / 2  # the part of the bar that is on screen
    hit = page.evaluate("(p) => document.elementFromPoint(p[0], p[1]).className", [grip["x"] + 6, y])
    assert hit == "grip"  # not hidden under the scroll bar
    page.mouse.move(grip["x"] + 6, y)
    page.mouse.down()
    page.mouse.move(box["x"] + 450 - (box["x"] + box["width"] - grip["x"] - 6), y, steps=5)
    page.mouse.up()
    assert abs(page.locator("#chatview").bounding_box()["width"] - 450) < 3
    page.focus("#chatview .grip")
    page.keyboard.press("ArrowRight")
    assert abs(page.locator("#chatview").bounding_box()["width"] - 490) < 3
    page.reload()
    page.click("#chats >> text=Width check")
    page.wait_for_selector("#chatview .grip")
    assert abs(page.locator("#chatview").bounding_box()["width"] - 490) < 3  # remembered
    page.mouse.move(0, 0)
    page.locator("#chatview .grip").dblclick()
    assert page.locator("#chatview").bounding_box()["width"] > 700  # back to the default


def test_chat_summary_suggests_a_note_that_is_kept_with_one_click(opened):
    from playwright.sync_api import expect

    sunny, page = opened
    page.click("#mode-chat")
    start(page, "Ideas for a small app?")
    page.wait_for_selector(".msg.assistant")
    expect(page.locator("#memorycount")).to_contain_text("1 suggestion")
    [chat] = sunny.chat.db.list()
    assert sunny.chat.db.get(chat["id"])["summary"] == "Talked about a habit tracker."
    assert sunny.memory.list() == []  # not used until kept
    page.click("#memorybtn")
    page.click(".suggestions button:text-is('Keep')")
    page.wait_for_selector(".note:not(.suggested) >> text=Owner wants reminders at dusk")
    assert [n["text"] for n in sunny.memory.list()] == ["Owner wants reminders at dusk"]
    expect(page.locator("#memorycount")).to_have_text("1 note kept")


def test_vault_status_and_search_in_the_memory_panel(opened):
    from playwright.sync_api import expect

    sunny, page = opened
    ideas = sunny.vault.root / "Ideas"
    ideas.mkdir()
    (ideas / "Habit tracker.md").write_text(
        "# Habit tracker\n\n## Storage\n\nKeep habits in SQLite on Dawn; one table per habit log.\n\n"
        "## Look\n\nDark theme with the Dawn and Dusk colours.", encoding="utf-8")
    (sunny.vault.root / "Shopping.md").write_text("# Shopping\n\nBread, milk, bananas.", encoding="utf-8")
    sunny.vault.sync()
    page.click("#memorybtn")
    box = page.locator("#memoryview .vault")
    expect(box).to_contain_text("3 Markdown notes")
    expect(box).to_contain_text("by meaning on Dawn (fake-bow)")
    page.fill(".vault input", "which database for the habit tracker")
    page.press(".vault input", "Enter")
    first = page.locator(".vault .hit").first
    expect(first.locator(".path")).to_have_text("Ideas/Habit tracker.md")
    expect(first).to_contain_text("Habit tracker > Storage")
    expect(page.locator(".vault .hit", has_text="bananas")).to_have_count(0)
    # A memory redraw (a new note) keeps the search and its results.
    page.fill("#memoryview textarea", "Short answers please.")
    page.click("#memoryview >> text=Add note")
    page.wait_for_selector(".note >> text=Short answers please.")
    expect(page.locator(".vault input")).to_have_value("which database for the habit tracker")
    expect(page.locator(".vault .hit .path").first).to_have_text("Ideas/Habit tracker.md")
    if os.environ.get("SUNNY_SCREENSHOT_DIR"):
        box.screenshot(path=os.path.join(os.environ["SUNNY_SCREENSHOT_DIR"], "vault.png"))
