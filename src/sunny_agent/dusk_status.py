"""Keeps one up-to-date answer to "is Dusk ready for coding jobs?" for the page.

One background loop checks the worker every 10 seconds, however many browser
tabs are open; tabs only read the last answer. A tab coming back into view can
ask for a fresh check, but checks never overlap and are rate limited. If the
loop stops or falls behind, the answer turns to "unknown" rather than staying
green.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable

log = logging.getLogger("sunny.dusk")

STATUSES = ("checking", "online", "unreachable", "credentials", "forbidden", "certificate", "not_configured", "unknown")


class DuskMonitor:
    def __init__(
        self,
        check: Callable[[], Awaitable[str]] | None,
        interval: float = 10.0,
        stale_after: float = 35.0,
        min_refresh_gap: float = 3.0,
        clock: Callable[[], float] = time.monotonic,
        initial: str = "checking",
    ) -> None:
        self._check = check
        self.interval = interval
        self.stale_after = stale_after
        self.min_refresh_gap = min_refresh_gap
        self._clock = clock
        self._status = initial if check is not None else "not_configured"
        self._checked_at: float | None = None
        self._inflight: asyncio.Task[str] | None = None

    @property
    def configured(self) -> bool:
        return self._check is not None

    def status(self) -> str:
        if self._check is None:
            return self._status
        if self._checked_at is None:
            return self._status
        if self._clock() - self._checked_at > self.stale_after:
            return "unknown"
        return self._status

    async def _do_check(self) -> str:
        assert self._check is not None
        try:
            result = await self._check()
        except Exception:  # noqa: BLE001 - a broken check must never leave a stale green
            log.exception("Dusk health check failed unexpectedly")
            result = "unknown"
        if result not in STATUSES:
            result = "unknown"
        if result != self._status:
            log.info("Dusk status: %s -> %s", self._status, result)
        self._status = result
        self._checked_at = self._clock()
        return result

    async def refresh(self) -> str:
        """Run a check now, or join the one already running."""
        if self._check is None:
            return self._status
        if self._inflight is None or self._inflight.done():
            self._inflight = asyncio.ensure_future(self._do_check())
        return await asyncio.shield(self._inflight)

    async def refresh_if_old(self) -> str:
        if self._check is not None and (
            self._checked_at is None or self._clock() - self._checked_at >= self.min_refresh_gap
        ):
            await self.refresh()
        return self.status()

    async def run(self) -> None:
        if self._check is None:
            return
        while True:
            await self.refresh()
            await asyncio.sleep(self.interval)

    async def stop(self) -> None:
        if self._inflight is not None and not self._inflight.done():
            self._inflight.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._inflight


LABELS = {
    "checking": "Checking", "online": "Online", "unreachable": "Unreachable", "credentials": "Check credentials",
    "forbidden": "Access denied", "certificate": "Certificate error", "not_configured": "Not configured",
    "unknown": "Status unknown",
}


def main(argv: list[str] | None = None) -> int:
    """One check from the command line:  python -m sunny_agent.dusk_status --config config.toml"""
    import argparse
    from pathlib import Path

    from .coding import worker_from_config
    from .config import load

    parser = argparse.ArgumentParser(description="Check the Dusk coding worker once, the same way Sunny's header does")
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    args = parser.parse_args(argv)
    worker = load(args.config).raw.get("worker", {})
    client, state = worker_from_config(worker)
    status = asyncio.run(client.health()) if client is not None else state
    print(f"Dusk · {LABELS.get(status, 'Status unknown')} ({status})")
    if status == "not_configured":
        cert = str(worker.get("tls_cert_file", "")).strip()
        if not worker:
            print("  config.toml has no [worker] section")
        elif not str(worker.get("url", "")).strip():
            print("  [worker] has no url")
        elif not cert:
            print("  [worker] has no tls_cert_file" + (" (it still has the old tls_pin_sha256)" if "tls_pin_sha256" in worker else ""))
        else:
            print(f"  the certificate file {cert} does not exist")
    return 0 if status == "online" else 1


if __name__ == "__main__":
    raise SystemExit(main())
