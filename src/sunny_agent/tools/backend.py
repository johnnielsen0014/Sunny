"""Desktop backends. The Windows backend drives the real desktop; tests use a fake.

Coordinates: Claude sees screenshots scaled down to at most ``max_width``
pixels wide. Tools take coordinates in that screenshot's space and the
backend scales them back to real screen pixels.
"""

from __future__ import annotations

import io
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class Screenshot:
    png: bytes
    width: int
    height: int
    scale: float  # real pixels per screenshot pixel


class DesktopBackend(Protocol):
    def screenshot(self, max_width: int) -> Screenshot: ...
    def click(self, x: int, y: int, button: str, double: bool) -> None: ...
    def type_text(self, text: str) -> None: ...
    def press(self, keys: list[str]) -> None: ...
    def scroll(self, x: int, y: int, clicks: int) -> None: ...
    def list_windows(self) -> list[dict[str, Any]]: ...
    def focus_window(self, handle: int) -> None: ...
    def find_controls(self, handle: int, name: str | None, control_type: str | None, limit: int) -> list[dict[str, Any]]: ...
    def invoke_control(self, control_id: str) -> None: ...
    def launch(self, program: str, args: list[str]) -> int: ...


# Keys the key tool accepts. Anything else is refused.
ALLOWED_KEYS = frozenset(
    {"ctrl", "alt", "shift", "win", "enter", "tab", "esc", "backspace", "delete", "space", "up", "down",
     "left", "right", "home", "end", "pageup", "pagedown", "insert"}
    | {f"f{i}" for i in range(1, 13)}
    | set("abcdefghijklmnopqrstuvwxyz0123456789")
)

def downscale_png(raw_rgb: bytes, size: tuple[int, int], max_width: int) -> Screenshot:
    from PIL import Image

    img = Image.frombytes("RGB", size, raw_rgb)
    scale = 1.0
    if img.width > max_width:
        scale = img.width / max_width
        img = img.resize((max_width, round(img.height / scale)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Screenshot(buf.getvalue(), img.width, img.height, scale)


VK = {
    "ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B, "enter": 0x0D, "tab": 0x09, "esc": 0x1B,
    "backspace": 0x08, "delete": 0x2E, "space": 0x20, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "insert": 0x2D,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"},
}
EXTENDED_KEYS = frozenset({"delete", "up", "down", "left", "right", "home", "end", "pageup", "pagedown", "insert", "win"})
MODIFIER_ORDER = ("ctrl", "alt", "shift", "win")


def key_sequence(keys: list[str]) -> list[tuple[str, bool]]:
    """["ctrl", "s"] -> press ctrl, press s, release s, release ctrl. Modifiers go first."""
    mods = [k for k in MODIFIER_ORDER if k in keys]
    rest = [k for k in keys if k not in MODIFIER_ORDER]
    order = mods + rest
    return [(k, True) for k in order] + [(k, False) for k in reversed(order)]


class WindowsBackend:  # pragma: no cover - exercised by the Windows-only tests
    """Drives the real desktop with plain Windows calls (ctypes), mss and UI Automation.

    No pywin32 or MFC is needed, so it works on fresh and preview Windows builds.
    Create it on the thread that will use it (UI Automation is COM and thread-bound).
    """

    INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
    KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
    MOUSE_FLAGS = {"left": (0x2, 0x4), "right": (0x8, 0x10), "middle": (0x20, 0x40)}
    MOUSEEVENTF_WHEEL = 0x800

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WindowsBackend only runs on Windows")
        import ctypes
        from ctypes import wintypes

        self.ctypes, self.wintypes = ctypes, wintypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (OSError, AttributeError):
            ctypes.windll.user32.SetProcessDPIAware()
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._define_input_types()

        import mss
        import uiautomation

        self.uia = uiautomation
        self._uia_thread = uiautomation.UIAutomationInitializerInThread()
        self._mss = mss.mss()
        self._scale = 1.0
        self._controls: dict[str, Any] = {}

    # -- low-level input ---------------------------------------------------

    def _define_input_types(self) -> None:
        ctypes, wt = self.ctypes, self.wintypes
        ULONG_PTR = ctypes.c_size_t

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                        ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                        ("dwExtraInfo", ULONG_PTR)]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]

        class _U(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wt.DWORD), ("u", _U)]

        self.INPUT, self.MOUSEINPUT, self.KEYBDINPUT = INPUT, MOUSEINPUT, KEYBDINPUT
        self.user32.SendInput.argtypes = (wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
        self.user32.SendInput.restype = wt.UINT

    def _send(self, inputs: list[Any]) -> None:
        arr = (self.INPUT * len(inputs))(*inputs)
        sent = self.user32.SendInput(len(inputs), arr, self.ctypes.sizeof(self.INPUT))
        if sent != len(inputs):
            raise OSError(f"Windows accepted {sent} of {len(inputs)} inputs (error {self.ctypes.get_last_error()}). "
                          "Is the screen locked or a higher-privilege window in front?")

    def _key(self, vk: int = 0, scan: int = 0, flags: int = 0) -> Any:
        inp = self.INPUT(type=self.INPUT_KEYBOARD)
        inp.u.ki = self.KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
        return inp

    def _mouse(self, flags: int, data: int = 0) -> Any:
        inp = self.INPUT(type=self.INPUT_MOUSE)
        inp.u.mi = self.MOUSEINPUT(dx=0, dy=0, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0, dwExtraInfo=0)
        return inp

    def _real(self, x: int, y: int) -> tuple[int, int]:
        mon = self._mss.monitors[1]
        return mon["left"] + round(x * self._scale), mon["top"] + round(y * self._scale)

    # -- DesktopBackend ----------------------------------------------------

    def screenshot(self, max_width: int) -> Screenshot:
        shot = self._mss.grab(self._mss.monitors[1])
        result = downscale_png(shot.rgb, shot.size, max_width)
        self._scale = result.scale
        return result

    def click(self, x: int, y: int, button: str, double: bool) -> None:
        rx, ry = self._real(x, y)
        if not self.user32.SetCursorPos(rx, ry):
            raise OSError(f"Could not move the mouse (error {self.ctypes.get_last_error()})")
        down, up = self.MOUSE_FLAGS[button]
        events = [self._mouse(down), self._mouse(up)]
        self._send(events * (2 if double else 1))

    def type_text(self, text: str) -> None:
        inputs = []
        for ch in text:
            if ch == "\n":
                inputs += [self._key(VK["enter"]), self._key(VK["enter"], flags=self.KEYEVENTF_KEYUP)]
                continue
            if ch == "\t":
                inputs += [self._key(VK["tab"]), self._key(VK["tab"], flags=self.KEYEVENTF_KEYUP)]
                continue
            data = ch.encode("utf-16-le")
            for unit in (int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)):
                inputs += [self._key(scan=unit, flags=self.KEYEVENTF_UNICODE),
                           self._key(scan=unit, flags=self.KEYEVENTF_UNICODE | self.KEYEVENTF_KEYUP)]
        for i in range(0, len(inputs), 200):
            self._send(inputs[i:i + 200])

    def press(self, keys: list[str]) -> None:
        inputs = []
        for name, down in key_sequence(keys):
            flags = (0 if down else self.KEYEVENTF_KEYUP) | (self.KEYEVENTF_EXTENDEDKEY if name in EXTENDED_KEYS else 0)
            inputs.append(self._key(VK[name], flags=flags))
        self._send(inputs)

    def scroll(self, x: int, y: int, clicks: int) -> None:
        rx, ry = self._real(x, y)
        self.user32.SetCursorPos(rx, ry)
        self._send([self._mouse(self.MOUSEEVENTF_WHEEL, data=clicks * 120)])

    def list_windows(self) -> list[dict[str, Any]]:
        ctypes, wt = self.ctypes, self.wintypes
        out: list[dict[str, Any]] = []
        proto = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        def cb(hwnd, _):
            if not self.user32.IsWindowVisible(hwnd):
                return True
            n = self.user32.GetWindowTextLengthW(hwnd)
            if n == 0:
                return True
            title = ctypes.create_unicode_buffer(n + 1)
            self.user32.GetWindowTextW(hwnd, title, n + 1)
            cls = ctypes.create_unicode_buffer(256)
            self.user32.GetClassNameW(hwnd, cls, 256)
            out.append({"handle": int(hwnd), "title": title.value, "class": cls.value})
            return True

        self.user32.EnumWindows(proto(cb), 0)
        return out

    def focus_window(self, handle: int) -> None:
        if self.user32.IsIconic(handle):
            self.user32.ShowWindow(handle, 9)  # SW_RESTORE
        # Windows only lets the foreground app hand over focus; a tap of Alt counts as user input.
        self._send([self._key(VK["alt"]), self._key(VK["alt"], flags=self.KEYEVENTF_KEYUP)])
        if not self.user32.SetForegroundWindow(handle):
            raise OSError("Windows refused to bring that window to the front")

    def find_controls(self, handle: int, name: str | None, control_type: str | None, limit: int) -> list[dict[str, Any]]:
        root = self.uia.ControlFromHandle(handle)
        if root is None:
            raise KeyError("No window with that handle")
        want_type = (control_type or "").lower().removesuffix("control")
        self._controls.clear()
        found: list[dict[str, Any]] = []
        for i, (ctl, _depth) in enumerate(self.uia.WalkControl(root, includeTop=False, maxDepth=25)):
            if i > 5000:
                break
            ctl_name = ctl.Name or ""
            ctl_type = (ctl.ControlTypeName or "").removesuffix("Control")
            if name and name.lower() not in ctl_name.lower():
                continue
            if want_type and ctl_type.lower() != want_type:
                continue
            r = ctl.BoundingRectangle
            mon = self._mss.monitors[1]
            s = self._scale or 1.0
            cid = f"c{len(found) + 1}"
            self._controls[cid] = ctl
            found.append({
                "id": cid, "name": ctl_name, "type": ctl_type,
                "center": [round(((r.left + r.right) / 2 - mon["left"]) / s), round(((r.top + r.bottom) / 2 - mon["top"]) / s)],
            })
            if len(found) >= limit:
                break
        return found

    def invoke_control(self, control_id: str) -> None:
        ctl = self._controls.get(control_id)
        if ctl is None:
            raise KeyError("Unknown control id; call ui_find again")
        pattern = ctl.GetPattern(self.uia.PatternId.InvokePattern)
        if pattern is not None:
            pattern.Invoke()
            return
        r = ctl.BoundingRectangle
        mon = self._mss.monitors[1]
        s = self._scale or 1.0
        self.click(round(((r.left + r.right) / 2 - mon["left"]) / s), round(((r.top + r.bottom) / 2 - mon["top"]) / s), "left", False)

    def launch(self, program: str, args: list[str]) -> int:
        exe = shutil.which(program) or program
        proc = subprocess.Popen([exe, *args], shell=False, close_fds=True)
        return proc.pid
