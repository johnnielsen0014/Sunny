"""Runs only on Windows (the CI windows-latest job and the Surface)."""

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")


def test_screenshot_and_window_list():
    from sunny_agent.tools.backend import WindowsBackend

    backend = WindowsBackend()
    shot = backend.screenshot(800)
    assert shot.png.startswith(b"\x89PNG")
    assert 0 < shot.width <= 800
    assert isinstance(backend.list_windows(), list)
