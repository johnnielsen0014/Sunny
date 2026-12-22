"""Lets production Mira on the Legion send requests to Sunny (M8).

* Listens on the Surface's own address over HTTPS, port 8444.
* Only the Legion (192.168.1.222) may connect (also enforced by the firewall).
* Every request needs the Mira token, kept in Windows Credential Manager.
* Requests run as origin "mira": anything beyond reading needs the owner's
  approval in Sunny's page, enforced by the policy gate.
* At most a few Mira tasks may wait at once, and at most N per hour.
"""

from __future__ import annotations

import json
import secrets
import time
from collections import deque
from typing import Any, Callable

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from sunny_common.states import TaskState

from .policy import Origin
from .runner import TaskRunner
from .store import Store

MAX_PROMPT_CHARS = 4000


class MiraGuard(BaseHTTPMiddleware):
    def __init__(self, app, token: Callable[[], str | None], allowed_clients: tuple[str, ...]) -> None:
        super().__init__(app)
        self.token = token
        self.allowed_clients = allowed_clients

    async def dispatch(self, request: Request, call_next):
        client = request.client.host if request.client else ""
        if client not in self.allowed_clients:
            return JSONResponse({"error": "client not allowed"}, status_code=403)
        expected = self.token()
        if not expected or len(expected) < 32:
            return JSONResponse({"error": "listener token not configured"}, status_code=503)
        if not secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {expected}"):
            return JSONResponse({"error": "unauthorised"}, status_code=401)
        return await call_next(request)


def create_mira_app(
    store: Store,
    runner: TaskRunner,
    token: Callable[[], str | None],
    allowed_clients: tuple[str, ...],
    max_waiting: int = 3,
    max_per_hour: int = 20,
    clock: Callable[[], float] = time.monotonic,
) -> Starlette:
    recent: deque[float] = deque()

    def mira_task(task_id: str) -> dict[str, Any] | None:
        task = store.get_task(task_id)
        if task is None or task["origin"] != Origin.MIRA.value:
            return None  # Mira can only see its own tasks
        return task

    async def submit(request: Request) -> Response:
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object expected"}, status_code=400)
        prompt = str(body.get("prompt", "")).strip()
        if not prompt or len(prompt) > MAX_PROMPT_CHARS:
            return JSONResponse({"error": f"prompt must be 1 to {MAX_PROMPT_CHARS} characters"}, status_code=400)
        waiting = [t for t in store.list_tasks(include_final=False, limit=1000) if t["origin"] == Origin.MIRA.value]
        if len(waiting) >= max_waiting:
            return JSONResponse({"error": "too many Mira tasks are already waiting"}, status_code=429)
        now = clock()
        while recent and now - recent[0] > 3600:
            recent.popleft()
        if len(recent) >= max_per_hour:
            return JSONResponse({"error": "hourly limit for Mira requests reached"}, status_code=429)
        try:
            task_id = runner.submit(prompt, Origin.MIRA)
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        recent.append(now)
        return JSONResponse({"id": task_id}, status_code=202)

    async def status(request: Request) -> Response:
        task = mira_task(request.path_params["task_id"])
        if task is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        answer = None
        if task["state"] == TaskState.COMPLETED.value:
            final = store.last_event(task["id"], "final_text")
            if final and final["data"]:
                answer = json.loads(final["data"]).get("text")
        return JSONResponse({"id": task["id"], "state": task["state"], "detail": task["detail"], "answer": answer})

    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True})

    routes = [
        Route("/health", health, methods=["GET"]),
        Route("/mira/tasks", submit, methods=["POST"]),
        Route("/mira/tasks/{task_id}", status, methods=["GET"]),
    ]
    return Starlette(routes=routes, middleware=[Middleware(MiraGuard, token=token, allowed_clients=allowed_clients)])
