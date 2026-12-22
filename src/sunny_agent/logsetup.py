"""File logging for Sunny: C:\\AI-Workspace\\logs\\sunny.log, rotated, with credentials redacted."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

from sunny_common.redaction import redact

LOG_NAME = "sunny"


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup_logging(workspace: str | Path, level: int = logging.INFO) -> Path:
    """Send the ``sunny`` logger to a rotating file (5 x 2 MB) and to the console."""
    log_dir = Path(workspace) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "sunny.log"
    logger = logging.getLogger(LOG_NAME)
    logger.setLevel(level)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    fmt = RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    file_handler = logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.setLevel(logging.WARNING)
    logger.addHandler(file_handler)
    logger.addHandler(console)
    logger.propagate = False
    return path
