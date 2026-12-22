"""Loads config.toml. Secrets never live here, only names of stored credentials."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class AgentConfig:
    workspace: str
    ui_bind: str
    ui_port: int
    model: str
    auth_mode: str
    agent_max_actions_per_task: int
    raw: dict[str, Any]

    @property
    def stop_file(self) -> Path:
        return Path(self.workspace) / "tasks" / "STOP"

    @property
    def database(self) -> Path:
        return Path(self.workspace) / "tasks" / "sunny.db"


def load(path: Path) -> AgentConfig:
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))  # tolerate a BOM from Notepad or PowerShell
    agent = raw.get("agent", {})
    claude = raw.get("claude", {})
    limits = raw.get("limits", {})
    bind = agent.get("ui_bind", "127.0.0.1")
    if bind not in ("127.0.0.1", "localhost"):
        raise ValueError("agent.ui_bind must be 127.0.0.1: the page must never be reachable from the network")
    auth = claude.get("auth", "subscription")
    if auth != "subscription":
        raise ValueError('claude.auth must be "subscription"; API keys are not allowed')
    return AgentConfig(
        workspace=agent.get("workspace", r"C:\AI-Workspace"),
        ui_bind=bind,
        ui_port=int(agent.get("ui_port", 8080)),
        model=claude.get("default_model", "claude-sonnet-5-5"),
        auth_mode=auth,
        agent_max_actions_per_task=int(limits.get("agent_max_actions_per_task", 0)),
        raw=raw,
    )
