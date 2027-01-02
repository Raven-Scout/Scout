"""`scoutctl telemetry status | on | off | send`, and the request itself, against a server on this machine."""

from __future__ import annotations

import datetime as dt
import json
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from typer.testing import CliRunner

from scout import setup_wizard, telemetry
from scout.cli import app

SENT = dt.datetime(2026, 12, 7, 9, 0, tzinfo=dt.UTC)


@pytest.fixture(autouse=True)
def store(tmp_path, monkeypatch):
    """A store of the test's own, a shell that says nothing, and no real request."""
    path = tmp_path / "state" / "scout-telemetry.json"
    monkeypatch.setattr(telemetry, "store_path", lambda: path)
    monkeypatch.setattr(telemetry, "shell_opts_out", lambda: False)
    monkeypatch.setattr(telemetry, "URL", "http://127.0.0.1:9/never")
    monkeypatch.setattr("scout.scripts.privacy_migrate.headless_reason", lambda env: None)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    return path


def _run(*args: str, code: int = 0) -> str:
    result = CliRunner().invoke(app, ["telemetry", *args])
    assert result.exit_code == code, result.output
    return result.output


def test_on_status_off(store):
    assert "is off" in _run("status") and not store.exists()
    assert telemetry.EXPLAIN in _run("on")
    state = telemetry.load(store)
    assert state.enabled
    out = _run("status")
    assert "is on. Last sent: never" in out and state.install_id in out
    assert "random ID is deleted" in _run("off")
    assert "is off" in _run("off")
    assert telemetry.answered(store) and not telemetry.load(store).enabled


def test_status_says_when_it_last_went_and_when_it_is_held_back(store, monkeypatch):
    telemetry.turn_on(store)
    telemetry._save(telemetry.State(True, telemetry.load(store).install_id, SENT, SENT), store)
    assert "Last sent: 2026-12-07" in _run("status")
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    assert "DO_NOT_TRACK is set" in _run("status")


def test_status_json_is_the_report(store):
    assert json.loads(_run("status", "--json")) == telemetry.report()
    assert json.loads(_run("status", "--json"))["may_ask"] is True


def test_a_run_and_do_not_track_cannot_turn_it_on(store, monkeypatch):
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    _run("on", code=1)
    monkeypatch.setattr("scout.scripts.privacy_migrate.headless_reason", lambda env: "a scheduled run")
    _run("on", code=2)
    assert not store.exists()


def test_setup_asks_only_an_owner_who_has_not_answered(store):
    may_ask = setup_wizard.default_deps().may_ask_telemetry
    assert may_ask()
    telemetry.turn_off(store)
    assert not may_ask()


@pytest.fixture
def server():
    """Records what arrives. ``/moved`` redirects to ``/elsewhere``."""
    seen: list[tuple[str, dict | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(302 if self.path == "/moved" else 200)
            if self.path == "/moved":
                self.send_header("Location", "/elsewhere")
            self.end_headers()

        def do_GET(self):  # what a followed redirect would turn into
            seen.append((self.path, None))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}", seen
    httpd.shutdown()
    thread.join()
    httpd.server_close()


def test_send_posts_the_message_shown_and_only_when_due(store, server, monkeypatch):
    base, seen = server
    monkeypatch.setattr(telemetry, "URL", base + "/e/")
    _run("send")
    assert seen == []  # off
    install_id = telemetry.turn_on(store).install_id
    _run("send")
    _run("send")
    assert seen == [("/e/", telemetry.message(install_id))]
    assert telemetry.load(store).last_sent is not None


def test_a_redirect_is_not_followed(store, server, monkeypatch):
    base, seen = server
    monkeypatch.setattr(telemetry, "URL", base + "/moved")
    with pytest.raises(urllib.error.HTTPError):
        telemetry._post(b"{}")
    assert [path for path, _ in seen] == ["/moved"]


def test_an_account_without_a_shell_and_a_bad_time(monkeypatch):
    def unknown(uid: int):
        raise KeyError(uid)

    monkeypatch.setattr(telemetry.pwd, "getpwuid", unknown)
    assert telemetry._owner_shell() == ""
    assert telemetry._time("yesterday") is None
