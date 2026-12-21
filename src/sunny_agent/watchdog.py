"""Emergency stop watchdog (SEC-008).

A separate small program, started at sunny-op login before Sunny. It
registers the global hotkey Ctrl+Alt+Shift+Esc and writes the stop file when
it is pressed. Sunny checks the stop file before every action and cancels
everything when it appears. Nothing here uses the model or the network.

Run it with:  python -m sunny_agent.watchdog --stop-file C:\\AI-Workspace\\tasks\\STOP
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .stopflag import StopFlag

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_ESCAPE = 0x1B
WM_HOTKEY = 0x0312
HOTKEY_ID = 0x5355  # "SU"


def hotkey_modifiers() -> int:
    return MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_NOREPEAT


def run(stop_file: Path) -> int:
    if sys.platform != "win32":
        print("The hotkey watchdog only runs on Windows.", file=sys.stderr)
        return 2

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    flag = StopFlag(stop_file)
    if not user32.RegisterHotKey(None, HOTKEY_ID, hotkey_modifiers(), VK_ESCAPE):
        err = ctypes.get_last_error()
        print(f"Could not register Ctrl+Alt+Shift+Esc (Windows error {err}). Is another watchdog running?", file=sys.stderr)
        return 1
    print(f"Watchdog ready. Ctrl+Alt+Shift+Esc writes {stop_file}")
    msg = wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                flag.set("Emergency stop hotkey")
                print("STOP pressed")
    finally:
        user32.UnregisterHotKey(None, HOTKEY_ID)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sunny emergency stop watchdog")
    parser.add_argument("--stop-file", type=Path, default=Path(r"C:\AI-Workspace\tasks\STOP"))
    args = parser.parse_args(argv)
    return run(args.stop_file)


if __name__ == "__main__":
    raise SystemExit(main())
