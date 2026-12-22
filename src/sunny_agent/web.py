"""Sunny's local web page (FR-001), served on 127.0.0.1 only.

Protection against other web pages and programs on the Surface:
* The server binds to 127.0.0.1, so nothing on the network can reach it.
* The Host header must be 127.0.0.1 or localhost (blocks DNS rebinding).
* Every API call needs a random token that is created at start-up and only
  appears inside the page itself, so another site cannot send requests.
* The page sets every piece of text with textContent, never as HTML.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from importlib import resources
from typing import Any

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from starlette.routing import Route

from .approvals import ApprovalBroker
from .dusk_status import DuskMonitor
from .policy import Origin
from .runner import TaskRunner
from .stopflag import StopFlag
from .store import Store

TOKEN_HEADER = "x-sunny-token"
ALLOWED_HOSTS = ("127.0.0.1", "localhost")
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class Guard(BaseHTTPMiddleware):
    def __init__(self, app, token: str) -> None:
        super().__init__(app)
        self.token = token

    async def dispatch(self, request: Request, call_next):
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in ALLOWED_HOSTS:
            return PlainTextResponse("Forbidden host", status_code=403)
        if request.url.path.startswith("/api/"):
            supplied = request.headers.get(TOKEN_HEADER) or request.query_params.get("token") or ""
            if not secrets.compare_digest(supplied, self.token):
                return JSONResponse({"error": "missing or wrong token"}, status_code=403)
        response: Response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response


def create_app(
    store: Store,
    broker: ApprovalBroker,
    stop: StopFlag,
    runner: TaskRunner,
    token: str | None = None,
    poll_seconds: float = 0.5,
    dusk: DuskMonitor | None = None,
) -> Starlette:
    token = token or secrets.token_urlsafe(32)
    dusk = dusk or DuskMonitor(None)
    page = resources.files("sunny_agent.static").joinpath("index.html").read_text(encoding="utf-8")
    page = page.replace("__SUNNY_TOKEN__", token)

    async def index(request: Request) -> Response:
        return HTMLResponse(page)

    async def list_tasks(request: Request) -> Response:
        return JSONResponse({"tasks": store.list_tasks(limit=100), "running": runner.running_ids()})

    async def create_task(request: Request) -> Response:
        body = await _json(request)
        prompt = str(body.get("prompt", "")).strip()
        if not prompt:
            return JSONResponse({"error": "prompt is empty"}, status_code=400)
        try:
            task_id = runner.submit(prompt, Origin.USER)
        except RuntimeError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse({"id": task_id}, status_code=201)

    async def task_detail(request: Request) -> Response:
        task_id = request.path_params["task_id"]
        task = store.get_task(task_id)
        if task is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse({"task": task, "events": store.events(task_id)})

    async def cancel_task(request: Request) -> Response:
        return JSONResponse({"cancelled": runner.cancel(request.path_params["task_id"])})

    async def continue_task(request: Request) -> Response:
        try:
            runner.continue_task(request.path_params["task_id"])
        except (ValueError, RuntimeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse({"continued": True})

    async def approvals(request: Request) -> Response:
        return JSONResponse({"pending": broker.pending()})

    async def answer_approval(request: Request) -> Response:
        body = await _json(request)
        approve = body.get("approve") is True
        ok = broker.resolve(request.path_params["approval_id"], approve, by="owner", reason=str(body.get("reason", "")))
        return JSONResponse({"ok": ok}, status_code=200 if ok else 404)

    async def stop_status(request: Request) -> Response:
        return JSONResponse({"stopped": stop.is_set(), "reason": stop.reason()})

    async def press_stop(request: Request) -> Response:
        runner.emergency_stop("Stop button in Sunny's page")
        return JSONResponse({"stopped": True})

    async def resume(request: Request) -> Response:
        stop.clear()
        store.log(None, "resume", data={"by": "owner"})
        return JSONResponse({"stopped": False})

    async def dusk_status(request: Request) -> Response:
        # Only a fixed status word leaves this endpoint: no token, URL, certificate path or error text.
        if request.query_params.get("refresh") == "1":
            try:
                status = await asyncio.wait_for(dusk.refresh_if_old(), timeout=5)
            except asyncio.TimeoutError:
                status = dusk.status()
        else:
            status = dusk.status()
        return JSONResponse({"status": status}, headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"})

    async def stream(request: Request) -> Response:
        after = int(request.query_params.get("after", "0") or 0)

        async def events():
            nonlocal after
            while not await request.is_disconnected():
                batch = store.events(after=after, limit=200)
                for e in batch:
                    after = max(after, e["seq"])
                    yield f"id: {e['seq']}\ndata: {json.dumps(e, default=str)}\n\n"
                state = {"pending": broker.pending(), "stopped": stop.is_set(), "running": runner.running_ids()}
                yield f"event: state\ndata: {json.dumps(state, default=str)}\n\n"
                await asyncio.sleep(poll_seconds)

        return StreamingResponse(events(), media_type="text/event-stream")

    routes = [
        Route("/", index),
        Route("/api/tasks", list_tasks, methods=["GET"]),
        Route("/api/tasks", create_task, methods=["POST"]),
        Route("/api/tasks/{task_id}", task_detail, methods=["GET"]),
        Route("/api/tasks/{task_id}/cancel", cancel_task, methods=["POST"]),
        Route("/api/tasks/{task_id}/continue", continue_task, methods=["POST"]),
        Route("/api/approvals", approvals, methods=["GET"]),
        Route("/api/approvals/{approval_id}", answer_approval, methods=["POST"]),
        Route("/api/stop", stop_status, methods=["GET"]),
        Route("/api/stop", press_stop, methods=["POST"]),
        Route("/api/resume", resume, methods=["POST"]),
        Route("/api/stream", stream, methods=["GET"]),
        Route("/api/dusk", dusk_status, methods=["GET"]),
    ]
    return Starlette(routes=routes, middleware=[Middleware(Guard, token=token)])


async def _json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}
