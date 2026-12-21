"""Starts Sunny:  python -m sunny_agent --config C:\\Sunny\\config.toml"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import webbrowser
from pathlib import Path

import uvicorn
from claude_agent_sdk import create_sdk_mcp_server

from sunny_common.claude_auth import scrub_environment

from .approvals import ApprovalBroker
from .config import load
from .permissions import SDK_SERVER, PermissionBridge
from .policy import Origin, PolicyConfig, PolicyGate
from .runner import TaskRunner
from .session import SessionSettings, build_options, run_task
from .stopflag import StopFlag
from .store import Store
from .web import create_app

# Desktop, browser and coding tools are added in later milestones (M4, M6).
TOOL_SPECS: dict = {}
SDK_TOOLS: list = []


async def watch_stop_file(stop: StopFlag, runner: TaskRunner, every: float = 0.25) -> None:
    """Turns the watchdog's stop file into an emergency stop inside Sunny."""
    was_set = stop.is_set()
    while True:
        now_set = stop.path.exists() or stop.is_set()
        if now_set and not was_set:
            runner.emergency_stop(stop.reason() or "Emergency stop hotkey")
        was_set = now_set
        await asyncio.sleep(every)


async def serve(config_path: Path, open_browser: bool) -> None:
    scrub_environment()
    cfg = load(config_path)
    Path(cfg.workspace, "tasks").mkdir(parents=True, exist_ok=True)
    store = Store(cfg.database)
    for task_id in store.recover_after_restart():
        print(f"Task {task_id} was interrupted by a restart and is marked failed")

    stop = StopFlag(cfg.stop_file)
    gate = PolicyGate(PolicyConfig(workspace=cfg.workspace), TOOL_SPECS, stop)
    broker = ApprovalBroker()
    bridge = PermissionBridge(gate, broker, store)
    settings = SessionSettings(model=cfg.model, workspace=cfg.workspace, auth_mode=cfg.auth_mode)
    tool_server = create_sdk_mcp_server(SDK_SERVER, tools=SDK_TOOLS)

    async def execute(task_id: str, prompt: str, origin: Origin, resume: str | None):
        options = build_options(settings, bridge, tool_server, origin, task_id, resume=resume)
        return await run_task(prompt, task_id, store, options, settings)

    runner = TaskRunner(store, broker, stop, execute)
    app = create_app(store, broker, stop, runner)
    server = uvicorn.Server(uvicorn.Config(app, host=cfg.ui_bind, port=cfg.ui_port, log_level="warning"))
    watcher = asyncio.create_task(watch_stop_file(stop, runner))
    url = f"http://127.0.0.1:{cfg.ui_port}/"
    print(f"Sunny is running at {url}")
    if open_browser:
        webbrowser.open(url)
    try:
        await server.serve()
    finally:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sunny agent")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)
    asyncio.run(serve(args.config, open_browser=not args.no_browser))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
