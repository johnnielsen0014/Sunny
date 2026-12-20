"""Keep Sunny on the owner's Claude subscription login (DECISIONS ADR-002).

Sunny never reads or stores the Claude login token. It only makes sure that
no API-key style credential reaches the Claude Code process, and refuses to
run if Claude Code reports that it is using one anyway.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, MutableMapping

# Variables that would switch Claude Code away from the subscription login.
CREDENTIAL_ENV_VARS = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS",
)

# What Claude Code reports as apiKeySource when it uses a claude.ai login.
SUBSCRIPTION_SOURCE = "none"


class ApiKeyLoginRefused(RuntimeError):
    """Claude Code is using an API key, which Sunny is configured to refuse."""


def scrub_environment(env: MutableMapping[str, str] | None = None) -> list[str]:
    """Remove API-key variables in place and return the names removed.

    Call it on ``os.environ`` at process start, before any Claude Code child
    process is created, so the child cannot inherit them.
    """
    target = os.environ if env is None else env
    removed = [name for name in CREDENTIAL_ENV_VARS if name in target]
    for name in removed:
        del target[name]
    return removed


def check_init_message(init_data: Mapping[str, object], auth_mode: str = "subscription") -> None:
    """Check the ``system/init`` message Claude Code sends when a session starts.

    ``auth_mode`` comes from configuration; only ``"subscription"`` is enforced
    today. An unknown mode is refused rather than silently allowed.
    """
    if auth_mode != "subscription":
        raise ApiKeyLoginRefused(f"Unsupported auth mode {auth_mode!r}; only 'subscription' is enabled")
    source = init_data.get("apiKeySource")
    if source != SUBSCRIPTION_SOURCE:
        raise ApiKeyLoginRefused(
            f"Claude Code reports credential source {source!r}; expected the claude.ai login "
            "('none'). Sign in with `claude` as this user and remove any API key."
        )
