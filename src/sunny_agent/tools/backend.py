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

# pywinauto send_keys spelling.
_PYWINAUTO_KEYS = {
    "enter": "{ENTER}", "tab": "{TAB}", "esc": "{ESC}", "backspace": "{BACKSPACE}", "delete": "{DELETE}",
    "space": "{SPACE}", "up": "{UP}", "down": "{DOWN}", "left": "{LEFT}", "right": "{RIGHT}", "home": "{HOME}",
    "end": "{END}", "pageup": "{PGUP}", "pagedown": "{PGDN}", "insert": "{INSERT}",
    **{f"f{i}": f"{{F{i}}}" for i in range(1, 13)},
}
_MODIFIERS = {"ctrl": "^", "alt": "%", "shift": "+"}


def pywinauto_combo(keys: list[str]) -> str:
    """["ctrl", "s"] -> "^s". The Windows key is sent separately by the backend."""
    mods = "".join(_MODIFIERS[k] for k in keys if k in _MODIFIERS)
    rest = [k for k in keys if k not in _MODIFIERS and k != "win"]
    body = "".join(_PYWINAUTO_KEYS.get(k, k) for k in rest)
    return mods + (f"({body})" if mods and len(rest) > 1 else body)


def escape_send_keys(text: str) -> str:
    """Types text literally with pywinauto (no key codes)."""
    out = []
    for ch in text:
        if ch in "{}[]()+^%~":
            out.append("{" + ch + "}")
        elif ch == "\n":
            out.append("{ENTER}")
        elif ch == "\t":
            out.append("{TAB}")
        else:
            out.append(ch)
    return "".join(out)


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


class WindowsBackend:  # pragma: no cover - needs a Windows desktop
    def __init__(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("WindowsBackend only runs on Windows")
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except OSError:
            ctypes.windll.user32.SetProcessDPIAware()
        import mss
        from pywinauto import Desktop

        self._mss = mss.mss()
        self._desktop = Desktop(backend="uia")
        self._scale = 1.0
        self._controls: dict[str, Any] = {}

    def _real(self, x: int, y: int) -> tuple[int, int]:
        return round(x * self._scale), round(y * self._scale)

    def screenshot(self, max_width: int) -> Screenshot:
        mon = self._mss.monitors[1]
        shot = self._mss.grab(mon)
        result = downscale_png(shot.rgb, shot.size, max_width)
        self._scale = result.scale
        return result

    def click(self, x: int, y: int, button: str, double: bool) -> None:
        from pywinauto import mouse

        coords = self._real(x, y)
        (mouse.double_click if double else mouse.click)(button=button, coords=coords)

    def type_text(self, text: str) -> None:
        from pywinauto.keyboard import send_keys

        send_keys(escape_send_keys(text), with_spaces=True, with_tabs=True, with_newlines=True, pause=0.01)

    def press(self, keys: list[str]) -> None:
        from pywinauto.keyboard import send_keys

        if "win" in keys:
            others = [k for k in keys if k != "win"]
            send_keys("{VK_LWIN down}" + pywinauto_combo(others) + "{VK_LWIN up}")
        else:
            send_keys(pywinauto_combo(keys))

    def scroll(self, x: int, y: int, clicks: int) -> None:
        from pywinauto import mouse

        mouse.scroll(coords=self._real(x, y), wheel_dist=clicks)

    def list_windows(self) -> list[dict[str, Any]]:
        out = []
        for w in self._desktop.windows():
            try:
                if not w.is_visible() or not w.window_text():
                    continue
                out.append({"handle": w.handle, "title": w.window_text(), "class": w.class_name()})
            except Exception:  # noqa: BLE001 - windows come and go
                continue
        return out

    def focus_window(self, handle: int) -> None:
        self._desktop.window(handle=handle).set_focus()

    def find_controls(self, handle: int, name: str | None, control_type: str | None, limit: int) -> list[dict[str, Any]]:
        win = self._desktop.window(handle=handle)
        self._controls.clear()
        found = []
        for i, el in enumerate(win.descendants()):
            info = el.element_info
            if name and name.lower() not in (info.name or "").lower():
                continue
            if control_type and (info.control_type or "").lower() != control_type.lower():
                continue
            cid = f"c{i}"
            self._controls[cid] = el
            r = info.rectangle
            s = self._scale or 1.0
            found.append({
                "id": cid, "name": info.name, "type": info.control_type,
                "center": [round((r.left + r.right) / 2 / s), round((r.top + r.bottom) / 2 / s)],
            })
            if len(found) >= limit:
                break
        return found

    def invoke_control(self, control_id: str) -> None:
        el = self._controls.get(control_id)
        if el is None:
            raise KeyError("Unknown control id; call ui_find again")
        try:
            el.invoke()
        except Exception:  # noqa: BLE001 - not every control supports Invoke
            el.click_input()

    def launch(self, program: str, args: list[str]) -> int:
        exe = shutil.which(program) or program
        proc = subprocess.Popen([exe, *args], shell=False, close_fds=True)
        return proc.pid
