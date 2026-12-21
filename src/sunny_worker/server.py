"""The worker's HTTPS API, used only by Sunny on the Surface.

* Only the Surface's address may connect (also enforced by the firewall).
* Every request needs the bearer token (compared in constant time).
* TLS is set up by uvicorn with the worker's own certificate; Sunny pins it.
"""

from __future__ import annotations

import json
import secrets
from typing import Any

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .jobs import JobRejected, JobRunner
from .jobstore import JobStore


class Guard(BaseHTTPMiddleware):
    def __init__(self, app, token: str, allowed_clients: tuple[str, ...]) -> None:
        super().__init__(app)
        self.expected = f"Bearer {token}"
        self.allowed_clients = allowed_clients

    async def dispatch(self, request: Request, call_next):
        client = request.client.host if request.client else ""
        if self.allowed_clients and client not in self.allowed_clients:
            return JSONResponse({"error": "client not allowed"}, status_code=403)
        if not secrets.compare_digest(request.headers.get("authorization", ""), self.expected):
            return JSONResponse({"error": "unauthorised"}, status_code=401)
        return await call_next(request)


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    return {k: job.get(k) for k in ("id", "created_at", "updated_at", "repo", "base_branch", "state", "branch", "pr_url", "detail", "result")}


def create_app(store: JobStore, runner: JobRunner, token: str, allowed_clients: tuple[str, ...]) -> Starlette:
    if len(token) < 32:
        raise ValueError("The worker token must be at least 32 characters")

    async def submit(request: Request) -> Response:
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "JSON object expected"}, status_code=400)
        try:
            job_id, created = runner.submit(
                str(body.get("idempotency_key", "")), str(body.get("repo", "")),
                str(body.get("base_branch", "main")), str(body.get("instructions", "")),
            )
        except JobRejected as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        return JSONResponse({"id": job_id, "created": created}, status_code=202 if created else 200)

    async def list_jobs(request: Request) -> Response:
        return JSONResponse({"jobs": store.list()})

    async def get_job(request: Request) -> Response:
        job = store.get(request.path_params["job_id"])
        if not job:
            return JSONResponse({"error": "not found"}, status_code=404)
        return JSONResponse(public_job(job))

    async def get_logs(request: Request) -> Response:
        after = int(request.query_params.get("after", "0") or 0)
        return JSONResponse({"logs": store.logs(request.path_params["job_id"], after=after)})

    async def cancel(request: Request) -> Response:
        return JSONResponse({"cancelled": runner.cancel(request.path_params["job_id"])})

    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True})

    routes = [
        Route("/health", health, methods=["GET"]),
        Route("/jobs", submit, methods=["POST"]),
        Route("/jobs", list_jobs, methods=["GET"]),
        Route("/jobs/{job_id}", get_job, methods=["GET"]),
        Route("/jobs/{job_id}/logs", get_logs, methods=["GET"]),
        Route("/jobs/{job_id}/cancel", cancel, methods=["POST"]),
    ]
    return Starlette(routes=routes, middleware=[Middleware(Guard, token=token, allowed_clients=allowed_clients)])
