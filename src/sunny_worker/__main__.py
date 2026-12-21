"""Starts the worker:  python -m sunny_worker --config /etc/sunny-worker/config.toml

Secrets come from systemd credentials ($CREDENTIALS_DIRECTORY): files
``worker-token`` (shared with Sunny) and ``github-token`` (fine-grained PAT).
"""

from __future__ import annotations

import argparse
import asyncio
import os
import tomllib
from functools import partial
from pathlib import Path

import uvicorn

from sunny_common.claude_auth import scrub_environment

from .claude_job import run_claude
from .github import GitHub
from .gitops import GitOps
from .jobs import JobRunner, RepoPolicy, WorkerSettings
from .jobstore import JobStore
from .server import create_app


def read_credential(name: str) -> str | None:
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if not directory:
        return None
    path = Path(directory) / name
    return path.read_text(encoding="utf-8").strip() if path.exists() else None


async def serve(config_path: Path) -> None:
    scrub_environment()
    raw = tomllib.loads(config_path.read_text(encoding="utf-8"))
    ws = raw["worker_service"]
    claude = raw.get("claude", {})
    token = read_credential("worker-token")
    if not token:
        raise SystemExit("worker-token credential missing (see docs/INSTALL-LINUX.md)")
    github_token = partial(read_credential, "github-token")

    base_dir = Path(ws.get("base_dir", "/srv/sunny-worker"))
    store = JobStore(base_dir / "jobs.db")
    for job_id in store.recover_after_restart():
        print(f"Job {job_id} was interrupted by a restart and is marked failed")

    repos = {name: RepoPolicy(**(ws.get("repo_settings", {}).get(name, {}))) for name in ws.get("repos", [])}
    model = claude.get("default_model", "claude-sonnet-5-5")
    max_turns = int(raw.get("limits", {}).get("worker_max_turns_per_job", 0)) or None

    runner = JobRunner(
        store,
        GitOps(base_dir, token=github_token),
        lambda work, text, log: run_claude(work, text, model, log, max_turns=max_turns),
        GitHub(github_token).open_draft_pr,
        WorkerSettings(repos=repos),
    )
    app = create_app(store, runner, token, (ws.get("allowed_client", "192.168.30.10"),))
    config = uvicorn.Config(
        app, host=ws.get("bind", "192.168.40.10"), port=int(ws.get("port", 8443)), log_level="warning",
        ssl_certfile=ws.get("tls_cert", str(base_dir / "tls" / "worker.crt")),
        ssl_keyfile=ws.get("tls_key", str(base_dir / "tls" / "worker.key")),
    )
    loop_task = asyncio.create_task(runner.loop())
    try:
        await uvicorn.Server(config).serve()
    finally:
        runner.stop()
        loop_task.cancel()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sunny coding worker")
    parser.add_argument("--config", type=Path, default=Path("/etc/sunny-worker/config.toml"))
    args = parser.parse_args(argv)
    asyncio.run(serve(args.config))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
