"""Dusk worker status: health check, monitor and the page's /api/dusk endpoint."""

import asyncio
import shutil
import socket
import ssl
import subprocess
import threading
import time

import httpx
import pytest
import uvicorn
from starlette.testclient import TestClient

from sunny_agent.approvals import ApprovalBroker
from sunny_agent.coding import WorkerClient, pinned_context, worker_from_config
from sunny_agent.dusk_status import STATUSES, DuskMonitor
from sunny_agent.runner import TaskRunner
from sunny_agent.session import TaskOutcome
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store
from sunny_agent.web import create_app as create_page
from sunny_common.states import TaskState
from sunny_worker.jobs import JobRunner, RepoPolicy, WorkerSettings
from sunny_worker.jobstore import JobStore
from sunny_worker.server import create_app as create_worker

TOKEN = "k" * 40
PAGE_TOKEN = "page-token"


@pytest.fixture
def worker_app(tmp_path):
    store = JobStore(tmp_path / "jobs.db")
    runner = JobRunner(store, None, None, None, WorkerSettings(repos={"o/r": RepoPolicy()}))
    return create_worker(store, runner, TOKEN, ("127.0.0.1",))


def client_for(app=None, token=TOKEN, handler=None, client_ip="127.0.0.1"):
    c = WorkerClient("http://worker", (lambda: token) if not callable(token) else token, verify=True)
    c.transport = httpx.MockTransport(handler) if handler else httpx.ASGITransport(app=app, client=(client_ip, 5000))
    return c


def health(c):
    return asyncio.run(c.health())


# -- WorkerClient.health against the real worker app -------------------------

def test_online_needs_the_right_token(worker_app):
    assert health(client_for(worker_app)) == "online"


def test_wrong_token_is_a_credentials_problem(worker_app):
    assert health(client_for(worker_app, token="x" * 40)) == "credentials"


def test_missing_token_is_a_credentials_problem(worker_app):
    assert health(client_for(worker_app, token=None)) == "credentials"
    assert health(client_for(worker_app, token="")) == "credentials"


def test_broken_credential_store_is_a_credentials_problem(worker_app):
    def boom():
        raise RuntimeError("keyring backend failed")

    assert health(client_for(worker_app, token=boom)) == "credentials"


def test_wrong_source_ip_is_access_denied(worker_app):
    assert health(client_for(worker_app, client_ip="192.168.1.222")) == "forbidden"


def test_health_check_does_not_block_the_event_loop(worker_app):
    def slow_token():
        time.sleep(0.3)
        return TOKEN

    async def both():
        ticks = 0

        async def ticker():
            nonlocal ticks
            for _ in range(5):
                await asyncio.sleep(0.03)
                ticks += 1

        result, _ = await asyncio.gather(client_for(worker_app, token=slow_token).health(), ticker())
        return result, ticks

    result, ticks = asyncio.run(both())
    assert result == "online" and ticks == 5


# -- mocked responses ---------------------------------------------------------

@pytest.mark.parametrize("status,body,expected", [
    (401, b'{"error":"unauthorised"}', "credentials"),
    (403, b'{"error":"client not allowed"}', "forbidden"),
    (500, b"oops", "unknown"),
    (302, b"", "unknown"),
    (200, b"not json", "unknown"),
    (200, b'{"ok": false}', "unknown"),
    (200, b'{"ok": "yes"}', "unknown"),
    (200, b"[true]", "unknown"),
    (200, b'{"ok": true}', "online"),
])
def test_responses_map_to_fixed_statuses(status, body, expected):
    def handler(request):
        assert request.url.path == "/health" and request.method == "GET"
        assert request.headers["authorization"] == f"Bearer {TOKEN}"
        return httpx.Response(status, content=body, headers={"content-type": "application/json"})

    assert health(client_for(handler=handler)) == expected


def test_refused_connection_is_unreachable():
    def handler(request):
        raise httpx.ConnectError("Connection refused")

    assert health(client_for(handler=handler)) == "unreachable"


def test_timeout_is_unreachable():
    def handler(request):
        raise httpx.ConnectTimeout("timed out")

    assert health(client_for(handler=handler)) == "unreachable"
    with socket.socket() as s:  # a real listener that never answers
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        c = WorkerClient(f"http://127.0.0.1:{s.getsockname()[1]}", lambda: TOKEN, verify=True)
        start = time.monotonic()
        assert asyncio.run(c.health(timeout=0.5)) == "unreachable"
        assert time.monotonic() - start < 3


def test_certificate_failure_from_transport():
    def handler(request):
        try:
            raise ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
        except ssl.SSLError as exc:
            raise httpx.ConnectError("certificate verify failed") from exc

    assert health(client_for(handler=handler)) == "certificate"


def test_unexpected_error_is_unknown_not_a_crash():
    def handler(request):
        raise ValueError("something odd")

    assert health(client_for(handler=handler)) == "unknown"


# -- real TLS -----------------------------------------------------------------

def _cert(tmp_path, name):
    key, crt = tmp_path / f"{name}.key", tmp_path / f"{name}.crt"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-days", "1",
         "-subj", f"/CN={name}", "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key), "-out", str(crt)],
        check=True, capture_output=True,
    )
    return key, crt


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_real_tls_online_and_certificate_error(worker_app, tmp_path):
    key, crt = _cert(tmp_path, "worker")
    _, other = _cert(tmp_path, "impostor")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(worker_app, host="127.0.0.1", port=port, log_level="error",
                                           ssl_keyfile=str(key), ssl_certfile=str(crt)))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        url = f"https://127.0.0.1:{port}"
        assert asyncio.run(WorkerClient(url, lambda: TOKEN, pinned_context(crt)).health()) == "online"
        assert asyncio.run(WorkerClient(url, lambda: TOKEN, pinned_context(other)).health()) == "certificate"
    finally:
        server.should_exit = True
        t.join(timeout=5)
    # Server gone: same client now reports unreachable.
    assert asyncio.run(WorkerClient(url, lambda: TOKEN, pinned_context(crt)).health(timeout=1)) == "unreachable"


# -- configuration ------------------------------------------------------------

def test_missing_worker_configuration(tmp_path):
    assert worker_from_config({}) == (None, "not_configured")
    assert worker_from_config({"url": "https://192.168.40.10:8443"}) == (None, "not_configured")
    assert worker_from_config({"url": "https://192.168.40.10:8443", "tls_cert_file": str(tmp_path / "nope.crt")}) == (None, "not_configured")


def test_unreadable_certificate_is_a_certificate_problem(tmp_path):
    bad = tmp_path / "worker.crt"
    bad.write_text("not a certificate")
    assert worker_from_config({"url": "https://192.168.40.10:8443", "tls_cert_file": str(bad)}) == (None, "certificate")


@pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")
def test_configured_worker_reads_the_named_credential(tmp_path):
    _, crt = _cert(tmp_path, "worker")
    asked = []
    client, state = worker_from_config(
        {"url": "https://192.168.40.10:8443/", "tls_cert_file": str(crt), "token_credential": "sunny/worker-token"},
        token_reader=lambda service, name: asked.append((service, name)) or "t",
    )
    assert state == "ok" and client.base_url == "https://192.168.40.10:8443"
    assert client.token() == "t" and asked == [("sunny", "worker-token")]


# -- monitor --------------------------------------------------------------------

class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_monitor_recovers_after_failure():
    results = iter(["online", "unreachable", "unreachable", "online"])

    async def check():
        return next(results)

    m = DuskMonitor(check, clock=Clock())
    assert m.status() == "checking"
    seen = [asyncio.run(m.refresh()) for _ in range(4)]
    assert seen == ["online", "unreachable", "unreachable", "online"] and m.status() == "online"


def test_monitor_never_leaves_a_stale_green():
    clock = Clock()

    async def check():
        return "online"

    m = DuskMonitor(check, clock=clock, stale_after=35)
    asyncio.run(m.refresh())
    assert m.status() == "online"
    clock.t += 36
    assert m.status() == "unknown"


def test_monitor_turns_crashes_and_odd_values_into_unknown():
    async def crash():
        raise RuntimeError("boom")

    async def odd():
        return "token=secret"

    assert asyncio.run(DuskMonitor(crash).refresh()) == "unknown"
    assert asyncio.run(DuskMonitor(odd).refresh()) == "unknown"


def test_monitor_checks_never_overlap_and_are_rate_limited():
    clock = Clock()
    calls = 0

    async def check():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return "online"

    m = DuskMonitor(check, clock=clock, min_refresh_gap=3)

    async def many():
        return await asyncio.gather(*(m.refresh() for _ in range(5)))

    assert asyncio.run(many()) == ["online"] * 5 and calls == 1
    asyncio.run(m.refresh_if_old())
    assert calls == 1
    clock.t += 4
    asyncio.run(m.refresh_if_old())
    assert calls == 2


def test_unconfigured_monitor():
    m = DuskMonitor(None)
    assert m.status() == "not_configured" and asyncio.run(m.refresh()) == "not_configured"
    asyncio.run(m.run())  # returns at once, no loop


def test_monitor_loop_keeps_checking():
    calls = 0

    async def check():
        nonlocal calls
        calls += 1
        return "online"

    async def go():
        m = DuskMonitor(check, interval=0.01)
        task = asyncio.create_task(m.run())
        await asyncio.sleep(0.1)
        task.cancel()

    asyncio.run(go())
    assert calls >= 3


# -- /api/dusk on Sunny's page -------------------------------------------------

def page(tmp_path, dusk):
    store = Store(tmp_path / "s.db")
    broker = ApprovalBroker(timeout_seconds=5)
    stop = StopFlag(tmp_path / "STOP")

    async def execute(task_id, prompt, origin, resume):
        return TaskOutcome(TaskState.COMPLETED, text="ok")

    runner = TaskRunner(store, broker, stop, execute)
    app = create_page(store, broker, stop, runner, token=PAGE_TOKEN, dusk=dusk)
    return TestClient(app, base_url="http://127.0.0.1:8080")


H = {"X-Sunny-Token": PAGE_TOKEN}


def test_api_dusk_needs_the_page_token_and_host(tmp_path):
    c = page(tmp_path, DuskMonitor(None))
    assert c.get("/api/dusk").status_code == 403
    assert c.get("/api/dusk", headers={"X-Sunny-Token": "wrong"}).status_code == 403
    assert c.get("/api/dusk", headers={**H, "Host": "evil.example"}).status_code == 403
    r = c.get("/api/dusk", headers=H)
    assert r.status_code == 200 and r.json() == {"status": "not_configured", "attention": False}
    assert "no-store" in r.headers["cache-control"]


def test_api_dusk_reports_live_worker_without_leaking_anything(tmp_path, worker_app):
    wc = client_for(worker_app)
    c = page(tmp_path, DuskMonitor(wc.health))
    assert c.get("/api/dusk", headers=H).json()["status"] == "checking"
    r = c.get("/api/dusk?refresh=1", headers=H)
    assert r.json()["status"] == "online"
    assert TOKEN not in r.text and "worker" not in r.text and "Bearer" not in r.text


def test_api_dusk_hides_error_text(tmp_path):
    def handler(request):
        raise httpx.ConnectError(f"refused, token {TOKEN} at https://192.168.40.10:8443")

    c = page(tmp_path, DuskMonitor(client_for(handler=handler).health))
    r = c.get("/api/dusk?refresh=1", headers=H)
    assert r.json()["status"] == "unreachable"
    assert TOKEN not in r.text and "192.168" not in r.text


def test_every_status_has_a_label_in_the_page(tmp_path):
    html = page(tmp_path, DuskMonitor(None)).get("/").text
    for s in STATUSES:
        assert f"  {s}:" in html
    for label in ("Checking", "Online", "Unreachable", "Check credentials", "Access denied", "Certificate error",
                  "Not configured", "Status unknown"):
        assert f'"{label}"' in html
    assert 'id="dusk"' in html and 'role="status"' in html and "position:sticky" in html


def test_other_page_features_still_work_with_dusk(tmp_path):
    c = page(tmp_path, DuskMonitor(None))
    assert c.post("/api/tasks", json={"prompt": "hi"}, headers=H).status_code == 201
    assert c.post("/api/stop", headers=H).json() == {"stopped": True}
    assert c.get("/api/dusk", headers=H).json()["status"] == "not_configured"


def test_command_line_check_without_worker_config(tmp_path, capsys):
    from sunny_agent.dusk_status import main

    cfg = tmp_path / "config.toml"
    cfg.write_text('[agent]\nworkspace = "%s"\n' % str(tmp_path).replace("\\", "/"))
    assert main(["--config", str(cfg)]) == 1
    assert "Dusk · Not configured (not_configured)" in capsys.readouterr().out


def test_command_line_explains_an_old_config(tmp_path, capsys):
    from sunny_agent.dusk_status import main

    cfg = tmp_path / "config.toml"
    cfg.write_text('\ufeff[agent]\nworkspace = "%s"\n[worker]\nurl = "https://192.168.40.10:8443"\ntls_pin_sha256 = "X"\n'
                   % str(tmp_path).replace("\\", "/"), encoding="utf-8")
    assert main(["--config", str(cfg)]) == 1
    assert "no tls_cert_file (it still has the old tls_pin_sha256)" in capsys.readouterr().out
