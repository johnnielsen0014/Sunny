"""Workspace file tools. Paths must be absolute; the policy gate decides whether
a path outside the workspace needs approval before any of these run.
Deleted files are moved to ``<workspace>/.trash`` so a mistake can be undone."""

from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path, PureWindowsPath

MAX_READ_BYTES = 200_000


def _abs(path: str) -> Path:
    if not (os.path.isabs(path) or PureWindowsPath(path).is_absolute()):
        raise ValueError("Use an absolute path, for example C:\\AI-Workspace\\input\\notes.txt")
    return Path(path)


class FileTools:
    def __init__(self, workspace: Path) -> None:
        self.workspace = Path(workspace)

    def list(self, path: str) -> list[dict]:
        p = _abs(path)
        out = []
        for child in sorted(p.iterdir(), key=lambda c: c.name.lower())[:500]:
            st = child.stat()
            out.append({"name": child.name, "dir": child.is_dir(), "size": st.st_size})
        return out

    def read(self, path: str) -> str:
        p = _abs(path)
        data = p.read_bytes()[: MAX_READ_BYTES + 1]
        if b"\x00" in data[:4096]:
            raise ValueError("This looks like a binary file; fs_read only reads text")
        text = data[:MAX_READ_BYTES].decode("utf-8", errors="replace")
        if len(data) > MAX_READ_BYTES:
            text += f"\n[truncated at {MAX_READ_BYTES} bytes]"
        return text

    def write(self, path: str, content: str, overwrite: bool) -> int:
        p = _abs(path)
        if p.exists() and not overwrite:
            raise FileExistsError("File exists; pass overwrite=true to replace it")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return len(content.encode("utf-8"))

    def delete(self, paths: list[str]) -> Path:
        targets = [_abs(x) for x in paths]
        trash = self.workspace / ".trash" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        trash.mkdir(parents=True, exist_ok=True)
        for i, t in enumerate(targets):
            if not t.exists():
                raise FileNotFoundError(str(t))
            shutil.move(str(t), str(trash / f"{i:04d}-{t.name}"))
        return trash
