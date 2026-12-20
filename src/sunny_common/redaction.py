"""Remove credentials from text before it is logged or shown.

This is a backstop for logs and tool output. It is not the primary control:
secrets should never reach those places in the first place (SEC-004).
"""

from __future__ import annotations

import re

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("anthropic-key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{16,}")),
    ("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}")),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}")),
    ("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("tavily-key", re.compile(r"\btvly-[A-Za-z0-9_\-]{16,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
    ("bearer", re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-~+/]{16,}=*")),
    (
        "assignment",
        re.compile(
            r"(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|APIKEY)[A-Z0-9_]*\s*[=:]\s*)"
            r"(['\"]?)[^\s'\"]{6,}\2"
        ),
    ),
)


def redact(text: str) -> str:
    """Return ``text`` with anything that looks like a credential replaced."""
    for name, pattern in _PATTERNS:
        if name == "bearer":
            text = pattern.sub(lambda m: f"{m.group(1)}[REDACTED:{name}]", text)
        elif name == "assignment":
            text = pattern.sub(lambda m: f"{m.group(1)}[REDACTED]", text)
        else:
            text = pattern.sub(f"[REDACTED:{name}]", text)
    return text
