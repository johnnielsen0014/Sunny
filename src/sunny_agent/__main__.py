"""Starts Sunny:  python -m sunny_agent --config C:\\Sunny\\config.toml"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import webbrowser
from pathlib import Path

import uvicorn
from claude_agent_sdk import create_sdk_mcp_server

from sunny_common.claude_auth import scrub_environment

from .approvals import ApprovalBroker
from .awareness import SPECS as AWARENESS_SPECS
from .awareness import Awareness, build_chat_tools
from .memory import SPECS as MEMORY_SPECS
from .memory import MemoryStore, build_memory_tools
from .vault import DEFAULT_MODEL, IDLE_UNLOAD_SECONDS, SYNC_SECONDS, FastEmbedder, Vault, build_vault_tools, chat_note, task_note
from .vault import SPECS as VAULT_SPECS
from .coding import SPECS as CODING_SPECS
from .chat import ChatService, ChatStore
from .coding import worker_from_config
from .coding_jobs import CodingJobs, build_coding_tools
from .config import load
from .dusk_status import DuskMonitor
from .doctor import report, run_checks
from .logsetup import setup_logging
from .permissions import SDK_SERVER, PermissionBridge
from .policy import Origin, PolicyConfig, PolicyGate
from .runner import TaskRunner
from .session import SessionSettings, build_options, run_task
from .stopflag import StopFlag
from .store import Store
from .tools.backend import WindowsBackend
from .tools.browser import SPECS as BROWSER_SPECS
from .tools.browser import BrowserSession, build_browser_tools
from .tools.files import FileTools
from .tools.registry import SPECS, DesktopThread, build_tools
from .mira_listener import create_mira_app
from .views import ScreenshotView
from .web import create_app

log = logging.getLogger("sunny")


async def watch_stop_file(stop: StopFlag, runner: TaskRunner, every: float = 0.25) -> None:
    """Turns the watchdog's stop file into an emergency stop inside Sunny."""
    was_set = stop.is_set()
    while True:
        now_set = stop.path.exists() or stop.is_set()
        if now_set and not was_set:
            runner.emergency_stop(stop.reason() or "Emergency stop hotkey")
        was_set = now_set
        await asyncio.sleep(every)


def vault_from_config(cfg, store: Store, stop: StopFlag) -> Vault:
    """[memory] vault = folder (default <workspace>\\vault); semantic = false turns the local model off."""
    section = cfg.raw.get("memory", {})
    root = Path(section.get("vault") or Path(cfg.workspace) / "vault")
    embedder = None
    if section.get("semantic", True):
        embedder = FastEmbedder(section.get("embedding_model") or DEFAULT_MODEL, Path(cfg.workspace) / "models")
    vault = Vault(store, root, stop, embedder)
    vault.ensure()
    return vault


async def keep_vault_indexed(vault: Vault, every: float = SYNC_SECONDS, tick: float = 60, first: float = 30) -> None:
    """Index the vault shortly after startup (the first run downloads the model), then pick up edits every few
    minutes, and unload the model when it has been idle, so it holds no memory while unused."""
    await asyncio.sleep(first)  # let Sunny finish starting before the heavy first index
    waited = every
    while True:
        if waited >= every:
            waited = 0.0
            try:
                counts = await asyncio.to_thread(vault.sync)
                if counts["indexed"] or counts["removed"]:
                    log.info("Vault indexed: %s", counts)
            except Exception:  # noqa: BLE001 - indexing never stops Sunny
                log.exception("Vault indexing failed")
        release = getattr(vault.embedder, "release_if_idle", None)
        if release is not None and release(IDLE_UNLOAD_SECONDS):
            log.info("Vault model unloaded after being idle")
        await asyncio.sleep(tick)
        waited += tick


async def serve(config_path: Path, open_browser: bool) -> None:
    scrub_environment()
    cfg = load(config_path)
    Path(cfg.workspace, "tasks").mkdir(parents=True, exist_ok=True)
    log_path = setup_logging(cfg.workspace)
    log.info("Sunny starting")
    store = Store(cfg.database)
    for task_id in store.recover_after_restart():
        print(f"Task {task_id} was interrupted by a restart and is marked failed")

    stop = StopFlag(cfg.stop_file)
    home = Path.home()
    policy = PolicyConfig(
        workspace=cfg.workspace,
        user_writable_roots=(str(home / "Downloads"), str(home / "AppData" / "Local" / "Temp"), str(home / "Desktop")),
        denied_domains=tuple(cfg.raw.get("browser", {}).get("denied_domains", [])),
    )
    specs = {**SPECS, **BROWSER_SPECS, **AWARENESS_SPECS, **MEMORY_SPECS, **VAULT_SPECS}
    memory = MemoryStore(store)
    vault = vault_from_config(cfg, store, stop)
    jobs: CodingJobs | None = None
    worker = cfg.raw.get("worker", {})
    client, worker_state = worker_from_config(worker)
    if client is not None:
        jobs = CodingJobs(client, store, stop, list(worker.get("repos", [])), interval=float(worker.get("poll_seconds", 10)))
        specs.update(CODING_SPECS)
        dusk = DuskMonitor(client.health)
    elif worker_state == "certificate":
        log.warning("The worker certificate file could not be loaded; coding tools are off")
        print("The worker certificate (worker.tls_cert_file) could not be loaded; coding tools are off")

        async def bad_cert() -> str:
            return "certificate"

        dusk = DuskMonitor(bad_cert)
    else:
        print("Coding worker not configured (worker.url / worker.tls_cert_file); coding tools are off")
        dusk = DuskMonitor(None)
    gate = PolicyGate(policy, specs, stop)
    broker = ApprovalBroker()
    bridge = PermissionBridge(gate, broker, store)
    settings = SessionSettings(model=cfg.model, workspace=cfg.workspace, auth_mode=cfg.auth_mode,
                               summary_model=cfg.raw.get("claude", {}).get("summary_model") or None,
                               coding_repos=jobs.repos if jobs else None)
    desktop = DesktopThread(WindowsBackend)
    # Preflight on the desktop thread itself, so the backend it builds is the one the tools reuse.
    checks = await desktop.run(lambda: run_checks(desktop._get))
    summary = report(checks)
    log.info("Desktop preflight:\n%s", summary)
    if not all(c.ok for c in checks):
        print(f"WARNING: some desktop checks failed; desktop tools may not work. Details in {log_path}")
        print(summary)
    screenshot_dir = Path(cfg.workspace) / "screenshots"
    tools = build_tools(desktop, FileTools(Path(cfg.workspace)), stop, screenshot_dir)
    browser_cfg = cfg.raw.get("browser", {})
    browser = BrowserSession(
        Path(cfg.workspace) / "browser-profile", gate.url_denied, channel=browser_cfg.get("channel", "msedge")
    )
    tools += build_browser_tools(browser, stop)
    tools += build_chat_tools(ChatStore(store))

    async def execute(task_id: str, prompt: str, origin: Origin, resume: str | None):
        # The coding tools are bound to this task, so every Dusk job is tracked against it.
        coding_tools = build_coding_tools(jobs, task_id) if jobs else []
        memory_tools = build_memory_tools(memory, stop, task_id) + build_vault_tools(vault, stop, task_id)
        tool_server = create_sdk_mcp_server(SDK_SERVER, tools=tools + coding_tools + memory_tools)
        try:
            context = awareness.snapshot(task_id=task_id)
        except Exception:  # noqa: BLE001 - a broken snapshot never stops a task
            log.exception("Status snapshot failed")
            context = None
        if resume is None:  # a continued task already has its recall in the session
            try:
                recalled = await asyncio.to_thread(vault.recall, prompt[:4000])
            except Exception:  # noqa: BLE001 - recall never stops a task
                log.exception("Vault recall failed")
                recalled = None
            if recalled:
                context = f"{context}\n\n{recalled}" if context else recalled
        options = build_options(settings, bridge, tool_server, origin, task_id, resume=resume, context=context)
        outcome = await run_task(prompt, task_id, store, options, settings)
        task = store.get_task(task_id)
        if task is not None and not stop.is_set():
            try:  # what was asked and how it ended, so later chats and tasks can learn from it
                await asyncio.to_thread(task_note, vault, task, prompt, outcome.text, outcome.state.value)
                await asyncio.to_thread(vault.sync)
            except Exception:  # noqa: BLE001 - the vault note never changes the task's result
                log.exception("Task note for the vault failed")
        return outcome

    runner = TaskRunner(store, broker, stop, execute)
    # Chat and task modes see each other through one read-only snapshot.
    awareness = Awareness(store, stop, specs, dusk=dusk, jobs=jobs, broker=broker, running=runner.running_ids,
                          desktop_checks=checks, memory=memory, vault=vault)

    def archive_chat(chat: dict, summary: str, facts: list[str]) -> None:
        chat_note(vault, chat, summary, facts)
        vault.sync()

    chat = ChatService(store, stop, settings, repos=jobs.repos if jobs else None,
                       status=lambda chat_id: awareness.snapshot(chat_id=chat_id), suggest=memory.suggest,
                       recall=lambda text, chat_id: vault.recall(text, exclude=chat_id), archive=archive_chat)

    def on_cancel(task_id: str | None):
        if task_id is None:  # emergency stop: stop chat replies and cancel Dusk jobs
            chat.cancel_all()
            return jobs.cancel_all() if jobs else None
        return jobs.cancel_for_task(task_id) if jobs else None

    runner.on_cancel = on_cancel
    app = create_app(store, broker, stop, runner, dusk=dusk, jobs=jobs, chat=chat, memory=memory, vault=vault, screenshots=ScreenshotView(screenshot_dir))
    server = uvicorn.Server(uvicorn.Config(app, host=cfg.ui_bind, port=cfg.ui_port, log_level="warning"))
    servers = [server]
    mira = cfg.raw.get("mira_listener", {})
    tls_dir = Path(mira.get("tls_dir", r"C:\ProgramData\Sunny\tls"))
    if mira.get("enabled") and (tls_dir / "listener.crt").is_file():
        import keyring

        service, _, name = mira.get("token_credential", "sunny/mira-listener-token").partition("/")
        mira_app = create_mira_app(
            store, runner, lambda: keyring.get_password(service, name), (mira.get("allowed_client", "192.168.1.222"),)
        )
        servers.append(uvicorn.Server(uvicorn.Config(
            mira_app, host=mira.get("bind", "192.168.30.10"), port=int(mira.get("port", 8444)), log_level="warning",
            ssl_certfile=str(tls_dir / "listener.crt"), ssl_keyfile=str(tls_dir / "listener.key"),
        )))
        print(f"Mira listener on https://{mira.get('bind', '192.168.30.10')}:{mira.get('port', 8444)}/")
    else:
        print("Mira listener is off (mira_listener.enabled or its certificate is missing)")
    watcher = asyncio.create_task(watch_stop_file(stop, runner))
    dusk_loop = asyncio.create_task(dusk.run())
    jobs_loop = asyncio.create_task(jobs.run()) if jobs else None
    vault_loop = asyncio.create_task(keep_vault_indexed(vault))
    url = f"http://127.0.0.1:{cfg.ui_port}/"
    print(f"Sunny is running at {url} (log: {log_path})")
    if open_browser:
        webbrowser.open(url)
    try:
        await asyncio.gather(*(s.serve() for s in servers))
    finally:
        watcher.cancel()
        dusk_loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher
        with contextlib.suppress(asyncio.CancelledError):
            await dusk_loop
        await dusk.stop()
        vault_loop.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await vault_loop
        if jobs_loop is not None:
            jobs_loop.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await jobs_loop


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sunny agent")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    asyncio.run(serve(args.config, open_browser=not args.no_browser))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
