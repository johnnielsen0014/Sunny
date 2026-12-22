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
from .chat import ChatService
from .memory import MemoryStore
from .coding_jobs import NOT_SENT, CodingJobs, public
from .dusk_status import DuskMonitor
from .policy import Origin
from .runner import TaskRunner
from .stopflag import StopFlag
from .store import Store
from .views import ScreenshotView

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
    jobs: CodingJobs | None = None,
    chat: ChatService | None = None,
    memory: MemoryStore | None = None,
    vault: Any = None,
    screenshots: ScreenshotView | None = None,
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
        return JSONResponse({"task": task, "events": store.events(task_id, limit=5000)})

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
        body: dict[str, Any] = {"status": status}
        if jobs is not None and status == "online":
            # Real counts from Dusk's own job list (None when the last listing failed).
            body["running"] = jobs.activity.get("running")
            body["queued"] = jobs.activity.get("queued")
        body["attention"] = bool(jobs and jobs.attention())
        return JSONResponse(body, headers={"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"})

    # -- chat mode: conversations without tools ------------------------------------------

    def _no_chat() -> Response:
        return JSONResponse({"error": "Chat is not available"}, status_code=404)

    async def chats(request: Request) -> Response:
        if chat is None:
            return JSONResponse({"chats": []})
        return JSONResponse({"chats": chat.db.list()})

    async def chat_detail(request: Request) -> Response:
        if chat is None:
            return _no_chat()
        c = chat.db.get(request.path_params["chat_id"])
        if c is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        c = {k: c[k] for k in ("id", "created_at", "updated_at", "title", "state", "detail")}
        return JSONResponse({"chat": c, "messages": chat.db.messages(c["id"])})

    async def chat_send(request: Request) -> Response:
        if chat is None:
            return _no_chat()
        body = await _json(request)
        chat_id = request.path_params.get("chat_id")
        try:
            chat_id = chat.send(chat_id, str(body.get("text", "")))
        except KeyError:
            return JSONResponse({"error": "not found"}, status_code=404)
        except (ValueError, RuntimeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse({"id": chat_id}, status_code=201)

    async def chat_brief(request: Request) -> Response:
        if chat is None:
            return _no_chat()
        try:
            chat.draft_task(request.path_params["chat_id"])
        except KeyError:
            return JSONResponse({"error": "not found"}, status_code=404)
        except (ValueError, RuntimeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        return JSONResponse({"drafting": True}, status_code=202)

    async def chat_task(request: Request) -> Response:
        """The owner pressed Start task under a brief: a normal task, with tools and approvals."""
        if chat is None:
            return _no_chat()
        chat_id = request.path_params["chat_id"]
        body = await _json(request)
        try:
            prompt = chat.task_prompt(chat_id, str(body.get("brief", "")))
            task_id = runner.submit(prompt, Origin.USER)
        except KeyError:
            return JSONResponse({"error": "not found"}, status_code=404)
        except (ValueError, RuntimeError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        chat.task_started(chat_id, task_id)
        return JSONResponse({"id": task_id}, status_code=201)

    # -- memory: notes the owner keeps ------------------------------------------------------

    def _no_memory() -> Response:
        return JSONResponse({"error": "Memory is not available"}, status_code=404)

    async def memory_list(request: Request) -> Response:
        return JSONResponse({"notes": memory.list(status=None) if memory else []})

    async def memory_add(request: Request) -> Response:
        if memory is None:
            return _no_memory()
        body = await _json(request)
        source = "chat" if body.get("chat_id") else "owner"
        try:
            note_id = memory.add(str(body.get("text", "")), source, str(body["chat_id"]) if source == "chat" else None)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        store.log(None, "memory", data={"note": note_id})
        return JSONResponse({"id": note_id}, status_code=201)

    async def memory_edit(request: Request) -> Response:
        if memory is None:
            return _no_memory()
        body = await _json(request)
        try:
            ok = memory.update(request.path_params["note_id"], str(body.get("text", "")))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        if not ok:
            return JSONResponse({"error": "not found"}, status_code=404)
        store.log(None, "memory", data={"note": request.path_params["note_id"]})
        return JSONResponse({"ok": True})

    async def memory_keep(request: Request) -> Response:
        if memory is None:
            return _no_memory()
        if not memory.keep(request.path_params["note_id"]):
            return JSONResponse({"error": "not found"}, status_code=404)
        store.log(None, "memory", data={"note": request.path_params["note_id"]})
        return JSONResponse({"ok": True})

    async def memory_delete(request: Request) -> Response:
        if memory is None:
            return _no_memory()
        deleted = memory.delete(request.path_params["note_id"])
        store.log(None, "memory", data={"note": request.path_params["note_id"]})
        return JSONResponse({"deleted": deleted})

    # -- vault: Markdown notes Sunny learns from (read only here) ------------------------------

    async def vault_status(request: Request) -> Response:
        if vault is None:
            return JSONResponse({"error": "The vault is not available"}, status_code=404)
        return JSONResponse(await asyncio.to_thread(vault.status))

    async def vault_search(request: Request) -> Response:
        if vault is None:
            return JSONResponse({"error": "The vault is not available"}, status_code=404)
        hits, mode = await asyncio.to_thread(vault.search, request.query_params.get("q", "")[:500], 8)
        return JSONResponse({"mode": mode, "hits": [
            {"path": h.path, "heading": h.heading, "text": h.text[:600], "score": h.score} for h in hits]})

    async def chat_stop(request: Request) -> Response:
        if chat is None:
            return _no_chat()
        return JSONResponse({"stopped": chat.cancel(request.path_params["chat_id"])})

    async def chat_delete(request: Request) -> Response:
        if chat is None:
            return _no_chat()
        chat.cancel(request.path_params["chat_id"])
        return JSONResponse({"deleted": chat.db.delete(request.path_params["chat_id"])})

    def _no_jobs() -> Response:
        return JSONResponse({"error": "Dusk is not configured"}, status_code=404)

    async def coding_jobs(request: Request) -> Response:
        if jobs is None:
            return JSONResponse({"jobs": [], "configured": False})
        task = request.query_params.get("task") or None
        return JSONResponse({"jobs": [public(j) for j in jobs.db.list(limit=50, task_id=task)], "configured": True})

    async def coding_logs(request: Request) -> Response:
        if jobs is None:
            return _no_jobs()
        try:
            lines = await asyncio.wait_for(jobs.logs(request.path_params["job_id"]), timeout=10)
        except KeyError:
            return JSONResponse({"error": "unknown job"}, status_code=404)
        except Exception as exc:  # noqa: BLE001
            from .coding import explain

            return JSONResponse({"error": explain(exc)}, status_code=502)
        return JSONResponse({"logs": lines})

    async def coding_cancel(request: Request) -> Response:
        # Allowed during emergency stop on purpose: stopping work must always be possible.
        if jobs is None:
            return _no_jobs()
        try:
            job = await jobs.cancel(request.path_params["job_id"])
        except KeyError:
            return JSONResponse({"error": "unknown job"}, status_code=404)
        return JSONResponse({"job": public(job), "confirmed": job["state"] == "cancelled"})

    async def coding_ack(request: Request) -> Response:
        if jobs is None:
            return _no_jobs()
        return JSONResponse({"ok": jobs.acknowledge(request.path_params["job_id"])})

    async def coding_retry(request: Request) -> Response:
        if jobs is None:
            return _no_jobs()
        job = jobs.db.get(request.path_params["job_id"])
        if job is None or job["state"] != NOT_SENT:
            return JSONResponse({"error": "only a job that never reached Dusk can be sent again"}, status_code=409)
        try:
            sent = await jobs.submit(job["task_id"], job["repo"], job["instructions"], job["base_branch"], retry_of=job["job_id"])
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except ConnectionError as exc:
            return JSONResponse({"error": str(exc)}, status_code=502)
        return JSONResponse({"job": public(sent)})

    async def dawn_view(request: Request) -> Response:
        latest = await asyncio.to_thread(screenshots.latest) if screenshots else None
        return JSONResponse({"latest": latest})

    async def dawn_image(request: Request) -> Response:
        # An <img> cannot send the token header, so the page puts the token in the query (as for the event stream).
        png = await asyncio.to_thread(screenshots.read, request.path_params["name"]) if screenshots else None
        if png is None:
            return JSONResponse({"error": "not found"}, status_code=404)
        return Response(png, media_type="image/png")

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
        Route("/api/views/dawn", dawn_view, methods=["GET"]),
        Route("/api/views/dawn/{name}", dawn_image, methods=["GET"]),
        Route("/api/dusk", dusk_status, methods=["GET"]),
        Route("/api/memory", memory_list, methods=["GET"]),
        Route("/api/memory", memory_add, methods=["POST"]),
        Route("/api/memory/{note_id}", memory_edit, methods=["PUT"]),
        Route("/api/memory/{note_id}", memory_delete, methods=["DELETE"]),
        Route("/api/memory/{note_id}/keep", memory_keep, methods=["POST"]),
        Route("/api/vault", vault_status, methods=["GET"]),
        Route("/api/vault/search", vault_search, methods=["GET"]),
        Route("/api/chats", chats, methods=["GET"]),
        Route("/api/chats", chat_send, methods=["POST"]),
        Route("/api/chats/{chat_id}", chat_detail, methods=["GET"]),
        Route("/api/chats/{chat_id}", chat_delete, methods=["DELETE"]),
        Route("/api/chats/{chat_id}/messages", chat_send, methods=["POST"]),
        Route("/api/chats/{chat_id}/stop", chat_stop, methods=["POST"]),
        Route("/api/chats/{chat_id}/brief", chat_brief, methods=["POST"]),
        Route("/api/chats/{chat_id}/task", chat_task, methods=["POST"]),
        Route("/api/coding/jobs", coding_jobs, methods=["GET"]),
        Route("/api/coding/jobs/{job_id}/logs", coding_logs, methods=["GET"]),
        Route("/api/coding/jobs/{job_id}/cancel", coding_cancel, methods=["POST"]),
        Route("/api/coding/jobs/{job_id}/ack", coding_ack, methods=["POST"]),
        Route("/api/coding/jobs/{job_id}/retry", coding_retry, methods=["POST"]),
    ]
    return Starlette(routes=routes, middleware=[Middleware(Guard, token=token)])


async def _json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}
