"""The viewer's screenshot endpoints on Sunny's page."""

import os

import pytest
from starlette.testclient import TestClient

from sunny_agent.approvals import ApprovalBroker
from sunny_agent.runner import TaskRunner
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store
from sunny_agent.views import ScreenshotView
from sunny_agent.web import create_app

H = {"X-Sunny-Token": "t"}
OLD, NEW = "20261221-090000-000001.png", "20261222-144900-123456.png"


@pytest.fixture
def client(tmp_path):
    store, broker, stop = Store(tmp_path / "s.db"), ApprovalBroker(), StopFlag(tmp_path / "STOP")
    app = create_app(store, broker, stop, TaskRunner(store, broker, stop, None), token="t",
                     screenshots=ScreenshotView(tmp_path / "shots"))
    return TestClient(app, base_url="http://127.0.0.1:8080")


def test_newest_screenshot_is_served(client, tmp_path):
    assert client.get("/api/views/dawn", headers=H).json() == {"latest": None}  # no folder yet
    shots = tmp_path / "shots"
    shots.mkdir()
    (shots / NEW).write_bytes(b"new")
    (shots / OLD).write_bytes(b"old")
    (shots / "zzz.png").write_bytes(b"not a Sunny screenshot")
    (shots / "20270101-000000-000000.part").write_bytes(b"half written")
    os.utime(shots / NEW, (1_797_911_340, 1_797_911_340))
    assert client.get("/api/views/dawn", headers=H).json() == {"latest": {"name": NEW, "at": "2026-12-22T03:49:00+00:00"}}
    r = client.get(f"/api/views/dawn/{NEW}?token=t")
    assert r.content == b"new" and r.headers["content-type"] == "image/png" and r.headers["cache-control"] == "no-store"


def test_screenshots_need_the_token(client, tmp_path):
    (tmp_path / "shots").mkdir()
    (tmp_path / "shots" / NEW).write_bytes(b"new")
    assert client.get("/api/views/dawn").status_code == 403
    assert client.get(f"/api/views/dawn/{NEW}").status_code == 403
    assert client.get(f"/api/views/dawn/{NEW}?token=wrong").status_code == 403


@pytest.mark.parametrize("name", ["s.db", "..%2Fs.db", "..%5Cs.db", "zzz.png", NEW + "%0A", OLD])
def test_only_existing_sunny_screenshots_can_be_read(client, tmp_path, name):
    (tmp_path / "shots").mkdir()
    (tmp_path / "shots" / "zzz.png").write_bytes(b"x")
    assert client.get(f"/api/views/dawn/{name}", headers=H).status_code == 404


def test_page_without_a_screenshot_folder(tmp_path):
    store, broker, stop = Store(tmp_path / "s.db"), ApprovalBroker(), StopFlag(tmp_path / "STOP")
    c = TestClient(create_app(store, broker, stop, TaskRunner(store, broker, stop, None), token="t"), base_url="http://127.0.0.1:8080")
    assert c.get("/api/views/dawn", headers=H).json() == {"latest": None}
    assert c.get(f"/api/views/dawn/{NEW}", headers=H).status_code == 404
