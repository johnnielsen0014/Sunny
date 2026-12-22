"""What the viewer in Sunny's page may show of Dawn's screen.

The page shows the newest screenshot that Sunny took for its own work. It
never triggers a capture: the page itself is usually open on Dawn, so a fresh
capture would mostly show the page.
"""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path

# The names the desktop tools give their screenshots. Nothing else is served.
SCREENSHOT_NAME = re.compile(r"\d{8}-\d{6}-\d{6}\.png")


class ScreenshotView:
    def __init__(self, folder: Path) -> None:
        self.folder = Path(folder)

    def latest(self) -> dict[str, str] | None:
        """Name and time (UTC) of the newest screenshot, or None."""
        try:
            with os.scandir(self.folder) as entries:
                name = max((e.name for e in entries if SCREENSHOT_NAME.fullmatch(e.name)), default=None)
            if name is None:
                return None
            taken = (self.folder / name).stat().st_mtime
        except OSError:
            return None  # no folder yet, or the file was purged just now
        return {"name": name, "at": datetime.fromtimestamp(taken, timezone.utc).isoformat(timespec="seconds")}

    def read(self, name: str) -> bytes | None:
        if not SCREENSHOT_NAME.fullmatch(name):
            return None
        try:
            return (self.folder / name).read_bytes()
        except OSError:
            return None
