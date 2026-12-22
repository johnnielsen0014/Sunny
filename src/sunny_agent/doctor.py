"""Preflight check for the Surface:  python -m sunny_agent.doctor

Checks each part the desktop tools need, one at a time, and says plainly
which part works and which does not. Sunny also runs it at startup and
writes the result to the log.
"""

from __future__ import annotations

import importlib
import platform
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass
class Check:
    name: str
    ok: bool
    detail: str


def _try(name: str, fn: Callable[[], str]) -> Check:
    try:
        return Check(name, True, fn())
    except Exception as exc:  # noqa: BLE001 - the point is to report every failure
        return Check(name, False, f"{type(exc).__name__}: {exc}")


def run_checks(backend_factory: Callable[[], Any] | None = None) -> list[Check]:
    checks = [Check("python", sys.version_info >= (3, 11), f"{platform.python_version()} on {platform.platform()}")]
    for module in ("mss", "PIL", "comtypes", "uiautomation", "claude_agent_sdk", "keyring"):
        checks.append(_try(f"import {module}", lambda m=module: getattr(importlib.import_module(m), "__version__", "ok")))
    if backend_factory is None:
        if sys.platform != "win32":
            checks.append(Check("desktop backend", False, "Only runs on Windows"))
            return checks
        from .tools.backend import WindowsBackend

        backend_factory = WindowsBackend
    holder: dict[str, Any] = {}

    def make() -> str:
        holder["b"] = backend_factory()
        return "started"

    checks.append(_try("desktop backend", make))
    backend = holder.get("b")
    if backend is None:
        return checks
    checks.append(_try("screenshot", lambda: "{0.width}x{0.height}, scale {0.scale:.2f}".format(backend.screenshot(1280))))
    windows: list[dict[str, Any]] = []

    def win() -> str:
        windows.extend(backend.list_windows())
        return f"{len(windows)} visible windows"

    checks.append(_try("window list", win))
    if windows:
        checks.append(_try(
            "ui automation",
            lambda: f"{len(backend.find_controls(windows[0]['handle'], None, None, 20))} controls in '{windows[0]['title'][:40]}'",
        ))
    return checks


def report(checks: list[Check]) -> str:
    lines = [f"[{'OK  ' if c.ok else 'FAIL'}] {c.name}: {c.detail}" for c in checks]
    failed = [c.name for c in checks if not c.ok]
    lines.append("All desktop checks passed." if not failed else f"{len(failed)} check(s) failed: {', '.join(failed)}")
    return "\n".join(lines)


def main() -> int:
    try:
        checks = run_checks()
    except Exception:  # noqa: BLE001
        print(traceback.format_exc())
        return 2
    print(report(checks))
    return 0 if all(c.ok for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
