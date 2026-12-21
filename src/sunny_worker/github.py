"""Opens draft pull requests with the fine-grained token. Never merges."""

from __future__ import annotations

from typing import Callable

import httpx


class GitHub:
    def __init__(self, token: Callable[[], str | None], api: str = "https://api.github.com") -> None:
        self.token = token
        self.api = api

    async def open_draft_pr(self, repo: str, branch: str, base: str, title: str, body: str) -> str:
        tok = self.token()
        if not tok:
            raise RuntimeError("No GitHub token configured for the worker")
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(
                f"{self.api}/repos/{repo}/pulls",
                headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
                json={"title": title[:200], "head": branch, "base": base, "body": body, "draft": True},
            )
        if r.status_code >= 300:
            raise RuntimeError(f"GitHub refused the pull request: {r.status_code} {r.text[:300]}")
        return r.json()["html_url"]
