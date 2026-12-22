"""Runs only on Windows (the CI windows-latest job and the Surface)."""

import subprocess
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def test_backend_does_not_need_pywin32():
    import sunny_agent.tools.backend  # noqa: F401

    assert "win32ui" not in sys.modules and "pywinauto" not in sys.modules


def test_screenshot_windows_and_ui_automation():
    from sunny_agent.tools.backend import WindowsBackend

    backend = WindowsBackend()
    shot = backend.screenshot(800)
    assert shot.png.startswith(b"\x89PNG")
    assert 0 < shot.width <= 800
    proc = subprocess.Popen(["notepad.exe"])
    try:
        notepad = None
        for _ in range(40):
            notepad = next((w for w in backend.list_windows() if "notepad" in (w["title"] + w["class"]).lower()), None)
            if notepad:
                break
            time.sleep(0.5)
        assert notepad, backend.list_windows()
        controls = backend.find_controls(notepad["handle"], None, None, 50)
        assert controls and all({"id", "name", "type", "center"} <= set(c) for c in controls)
        assert "win32ui" not in sys.modules
    finally:
        subprocess.run(["taskkill", "/F", "/IM", "notepad.exe"], capture_output=True)
        proc.kill()


def test_doctor_passes():
    from sunny_agent.doctor import report, run_checks

    checks = run_checks()
    assert all(c.ok for c in checks), report(checks)
