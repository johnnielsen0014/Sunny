"""Which shell commands Claude Code may run inside a job's worktree.

The worker's Claude session gets Read, Edit, Write, Glob and Grep, plus Bash
limited to this allowlist. Anything that could reach the network, change
remotes, push, install software system-wide or leave the worktree is refused.
Pushing and opening the PR are done by the worker itself, not by Claude.
"""

from __future__ import annotations

import re
import shlex

# First word(s) of commands that are allowed.
ALLOWED_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("git", "status"), ("git", "diff"), ("git", "log"), ("git", "show"), ("git", "add"),
    ("git", "commit"), ("git", "restore"), ("git", "rm"), ("git", "mv"), ("git", "branch", "--show-current"),
    ("git", "stash"), ("git", "ls-files"), ("git", "grep"),
    ("pytest",), ("python", "-m", "pytest"), ("python3", "-m", "pytest"), (".venv/bin/pytest",),
    ("python", "-m", "compileall"), ("python3", "-m", "compileall"), ("ruff",), ("mypy",),
    ("npm", "test"), ("npm", "run", "test"), ("npm", "run", "lint"), ("npm", "run", "build"),
    ("ls",), ("cat",), ("head",), ("tail",), ("wc",), ("pwd",), ("echo",), ("sort",), ("uniq",),
    ("mkdir",), ("touch",), ("diff",), ("find",), ("grep",),
)

# Refused anywhere in the command, even after an allowed prefix.
FORBIDDEN_PATTERNS = [
    r"[;&|`]", r"\$\(", r"\.\.", r"(^|[\s=>])/", r"~",
    r"\bsudo\b", r"\bcurl\b", r"\bwget\b", r"\bssh\b", r"\bscp\b", r"\bnc\b",
    r"\bgit\s+(push|remote|config|fetch|pull|clone|submodule|credential)\b",
    r"\b(rm\s+-rf|chmod|chown)\b", r"--exec\b", r"-exec\b", r"\benv\b", r"GITHUB_TOKEN|GH_TOKEN|ANTHROPIC",
]


def command_allowed(command: str) -> tuple[bool, str]:
    cmd = command.strip()
    if not cmd:
        return False, "Empty command"
    if "\n" in cmd:
        return False, "One command at a time"
    for pat in FORBIDDEN_PATTERNS:
        if re.search(pat, cmd):
            return False, f"Not allowed in the worker: matches {pat!r}"
    try:
        words = shlex.split(cmd)
    except ValueError:
        return False, "Could not parse the command"
    for prefix in ALLOWED_PREFIXES:
        if tuple(words[: len(prefix)]) == prefix:
            return True, "allowed"
    return False, f"{words[0]!r} is not on the worker's command allowlist"
