"""Emergency stop flag (SEC-008).

The stop is a file plus an in-process event. The watchdog process (a separate
program) creates the file when the hotkey is pressed; every input action and
the policy gate check ``is_set()`` first. Nothing here depends on the model or
the network, so a stop works even when both are down.
"""

from __future__ import annotations

import threading
from pathlib import Path


class StopFlag:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._event = threading.Event()

    def set(self, reason: str = "stop requested") -> None:
        self._event.set()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(reason, encoding="utf-8")

    def is_set(self) -> bool:
        if self._event.is_set():
            return True
        if self.path.exists():
            self._event.set()
            return True
        return False

    def reason(self) -> str | None:
        if not self.is_set():
            return None
        try:
            return self.path.read_text(encoding="utf-8").strip() or "stop requested"
        except OSError:
            return "stop requested"

    def clear(self) -> None:
        """Clear the stop. Only the owner's explicit 'resume' in the UI calls this."""
        self._event.clear()
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
