"""Policy gate: the code that decides whether a tool action may run (SEC-005).

Every Sunny tool asks the gate before acting, so approval rules hold even if
the model is manipulated by a web page, document or screen content. The gate
answers ALLOW, ASK (only with the owner's approval of these exact arguments)
or DENY.

Paths are judged with Windows rules (``ntpath``) because the agent runs on
Windows. The tool that executes an action passes the real, resolved path
(``os.path.realpath``) so junctions and links cannot escape the workspace.
"""

from __future__ import annotations

import enum
import hashlib
import json
import ntpath
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from .stopflag import StopFlag


class Risk(enum.IntEnum):
    READ = 0
    LOCAL_WRITE = 1
    EXTERNAL = 2
    DESTRUCTIVE = 3


class Verdict(str, enum.Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class Origin(str, enum.Enum):
    USER = "user"
    MIRA = "mira"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    risk: Risk
    always_ask: bool = False
    """Owner approval every time, whatever the arguments (sending email, purchases...)."""


@dataclass(frozen=True)
class ToolCall:
    tool: str
    args: Mapping[str, Any]
    origin: Origin = Origin.USER
    task_id: str | None = None

    def fingerprint(self) -> str:
        """Identifies these exact arguments, so an approval cannot be reused for others."""
        payload = json.dumps({"tool": self.tool, "args": self.args}, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    reason: str
    risk: Risk | None = None


# Banking and payment sites, always blocked (owner rule: never banking).
# Add the owner's own bank in config if it is not here and has no "bank" in its name.
DEFAULT_BANKING_DOMAINS = (
    "commbank.com.au", "netbank.com.au", "westpac.com.au", "anz.com", "anz.com.au", "nab.com.au",
    "stgeorge.com.au", "banksa.com.au", "bankofmelbourne.com.au", "ing.com.au", "macquarie.com.au",
    "macquarie.com", "suncorp.com.au", "bendigobank.com.au", "ubank.com.au", "hsbc.com.au", "citibank.com.au",
    "amp.com.au", "boq.com.au", "mebank.com.au", "greaterbank.com.au", "newcastlepermanent.com.au",
    "paypal.com", "afterpay.com", "zip.co", "wise.com", "revolut.com", "up.com.au",
)

# Argument names that carry file-system paths.
PATH_ARGS = ("path", "paths", "source", "destination", "src", "dst", "target_path", "file", "files")
# Argument names that carry web addresses.
URL_ARGS = ("url", "urls", "href")
# Tools that delete files; their path arguments are counted.
DELETE_TOOLS = frozenset({"fs.delete"})
INSTALLER_SUFFIXES = (".msi", ".msix", ".msixbundle", ".appx", ".appxbundle")
INSTALLER_NAME_HINTS = ("setup", "install", "installer", "update")
EXECUTABLE_SUFFIXES = (".exe", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".scr", ".com") + INSTALLER_SUFFIXES


@dataclass
class PolicyConfig:
    workspace: str
    """Workspace root, for example ``C:\\AI-Workspace``."""
    user_writable_roots: tuple[str, ...] = ()
    """Folders where new programs land (Downloads, Temp...). Programs there need approval."""
    bulk_delete_threshold: int = 20
    denied_domains: tuple[str, ...] = ()
    """Extra blocked sites. Banking sites are always blocked (DEFAULT_BANKING_DOMAINS plus "bank" in the name)."""
    denied_domain_keywords: tuple[str, ...] = ("bank",)
    extra_ask_domains: tuple[str, ...] = ()


# Stopping work must stay possible while the emergency stop is active.
ALLOWED_DURING_STOP = frozenset({"coding.cancel_task"})


@dataclass
class PolicyGate:
    config: PolicyConfig
    specs: Mapping[str, ToolSpec]
    stop: StopFlag
    normalize: Callable[[str], str] = field(default=lambda p: ntpath.normcase(ntpath.normpath(p)))

    def evaluate(self, call: ToolCall) -> Decision:
        if self.stop.is_set() and call.tool not in ALLOWED_DURING_STOP:
            return Decision(Verdict.DENY, f"Emergency stop is active: {self.stop.reason()}")

        spec = self.specs.get(call.tool)
        if spec is None:
            return Decision(Verdict.DENY, f"Unknown tool {call.tool!r}")

        for url in _values(call.args, URL_ARGS):
            denied = self._denied_url(url)
            if denied:
                return Decision(Verdict.DENY, denied, spec.risk)

        if spec.always_ask:
            return Decision(Verdict.ASK, f"{call.tool} always needs your approval", spec.risk)

        paths = list(_values(call.args, PATH_ARGS))
        outside = [p for p in paths if not self._in_workspace(p)]
        if outside:
            return Decision(Verdict.ASK, f"Outside the workspace: {', '.join(outside[:3])}", spec.risk)

        if call.tool in DELETE_TOOLS and len(paths) > self.config.bulk_delete_threshold:
            return Decision(
                Verdict.ASK,
                f"Deleting {len(paths)} items (more than {self.config.bulk_delete_threshold})",
                spec.risk,
            )

        if call.tool == "app.launch":
            reason = self._launch_needs_approval(call.args)
            if reason:
                return Decision(Verdict.ASK, reason, spec.risk)

        for url in _values(call.args, URL_ARGS):
            if self._host_matches(url, self.config.extra_ask_domains):
                return Decision(Verdict.ASK, f"{_host(url)} is on the ask-first list", spec.risk)

        if call.origin is Origin.MIRA and spec.risk > Risk.READ:
            return Decision(Verdict.ASK, "Requested by Mira; actions beyond reading need your approval", spec.risk)

        if spec.risk >= Risk.EXTERNAL:
            return Decision(Verdict.ASK, f"{call.tool} affects things outside this computer", spec.risk)

        return Decision(Verdict.ALLOW, "Within policy", spec.risk)

    # -- helpers ---------------------------------------------------------

    def _in_workspace(self, path: str) -> bool:
        return _is_within(self.normalize(path), self.normalize(self.config.workspace))

    def _launch_needs_approval(self, args: Mapping[str, Any]) -> str | None:
        program = str(args.get("program") or args.get("executable") or "")
        if not program:
            return None
        name = ntpath.basename(program).lower()
        if name.endswith(INSTALLER_SUFFIXES) or any(h in name for h in INSTALLER_NAME_HINTS):
            return f"{name} looks like an installer"
        is_path = "\\" in program or "/" in program
        if is_path and name.endswith(EXECUTABLE_SUFFIXES):
            norm = self.normalize(program)
            roots = (self.config.workspace, *self.config.user_writable_roots)
            if any(_is_within(norm, self.normalize(r)) for r in roots):
                return f"{name} is a downloaded or newly created program"
        return None

    def url_denied(self, url: str) -> str | None:
        """Used by the browser to refuse banking and blocked sites on every request, not just the first."""
        return self._denied_url(url)

    def _denied_url(self, url: str) -> str | None:
        host = _host(url)
        if not host:
            return None
        if self._host_matches(url, DEFAULT_BANKING_DOMAINS):
            return f"{host} is a banking or payment site; banking is never allowed"
        if self._host_matches(url, self.config.denied_domains):
            return f"{host} is blocked"
        if any(k in host for k in self.config.denied_domain_keywords):
            return f"{host} looks like a banking site; banking is never allowed"
        return None

    @staticmethod
    def _host_matches(url: str, domains: Iterable[str]) -> bool:
        host = _host(url)
        return any(host == d.lower() or host.endswith("." + d.lower()) for d in domains)


def _is_within(path: str, root: str) -> bool:
    root = root.rstrip("\\/")
    return path == root or path.startswith(root + "\\") or path.startswith(root + "/")


def _host(url: str) -> str:
    try:
        return (urlsplit(url if "://" in url else "https://" + url).hostname or "").lower()
    except ValueError:
        return ""


def _values(args: Mapping[str, Any], names: Iterable[str]) -> Iterable[str]:
    for name in names:
        value = args.get(name)
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            yield from (str(v) for v in value)
        else:
            yield str(value)


@dataclass
class ApprovalBook:
    """Owner approvals, each valid once for one exact tool call."""

    _granted: dict[str, str] = field(default_factory=dict)

    def grant(self, call: ToolCall, approver: str = "owner") -> str:
        fp = call.fingerprint()
        self._granted[fp] = approver
        return fp

    def consume(self, call: ToolCall) -> bool:
        return self._granted.pop(call.fingerprint(), None) is not None
