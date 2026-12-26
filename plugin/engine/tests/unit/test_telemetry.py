"""The optional weekly usage count (scout.telemetry): off by default, two facts sent, weekly, never in the way."""

from __future__ import annotations

import datetime as dt
import json
import re
import urllib.error
import uuid
from pathlib import Path

import pytest

from scout import __version__, telemetry
from scout.kb import hook_paths

REPO = Path(__file__).resolve().parents[4]
NOW = dt.datetime(2027, 1, 11, 9, 0, tzinfo=dt.UTC)
DAY = dt.timedelta(days=1)
REAL_SHELL = telemetry.shell_opts_out


@pytest.fixture
def store(tmp_path):
    return tmp_path / "state" / hook_paths.TELEMETRY_NAME


@pytest.fixture(autouse=True)
def shell(monkeypatch):
    """The owner's shell says nothing about tracking. The real check is ``REAL_SHELL``."""
    monkeypatch.setattr(telemetry, "shell_opts_out", lambda: False)


class Post:
    def __init__(self, error: Exception | None = None):
        self.bodies: list[dict] = []
        self.error = error

    def __call__(self, body: bytes) -> None:
        self.bodies.append(json.loads(body))
        if self.error:
            raise self.error


def test_off_until_turned_on(store):
    post = Post()
    assert telemetry.load(store) == telemetry.OFF
    assert not telemetry.due(NOW, path=store, env={})
    assert not telemetry.send(NOW, path=store, env={}, post=post)
    assert post.bodies == [] and not store.exists()


def test_the_whole_message_is_a_random_id_and_the_version(store):
    """A new field here needs PRIVACY.md and docs/privacy.html to say so first."""
    state = telemetry.turn_on(store)
    post = Post()
    assert telemetry.send(NOW, path=store, env={}, post=post)
    assert uuid.UUID(state.install_id).version == 4
    assert post.bodies == [
        {
            "api_key": telemetry.KEY,
            "event": "scout_active_week",
            "distinct_id": state.install_id,
            "properties": {"version": __version__, "$process_person_profile": False, "$geoip_disable": True},
        }
    ]


def test_once_a_week(store):
    telemetry.turn_on(store)
    post = Post()
    sent = [telemetry.send(NOW + n * DAY, path=store, env={}, post=post) for n in range(15)]
    assert [n for n, ok in enumerate(sent) if ok] == [0, 7, 14]
    assert len(post.bodies) == 3


@pytest.mark.parametrize("error", [urllib.error.URLError("offline"), TimeoutError(), ConnectionResetError()])
def test_a_failed_send_is_quiet_and_waits_a_day(store, error):
    telemetry.turn_on(store)
    post = Post(error)
    assert not telemetry.send(NOW, path=store, env={}, post=post)
    assert not telemetry.due(NOW + DAY / 2, path=store, env={})
    assert telemetry.due(NOW + DAY, path=store, env={})
    assert telemetry.load(store).last_sent is None and len(post.bodies) == 1


@pytest.mark.parametrize(("value", "stops"), [("1", True), ("true", True), ("yes", True), ("0", False), ("", False)])
def test_do_not_track_wins_over_the_file(store, value, stops):
    telemetry.turn_on(store)
    assert telemetry.due(NOW, path=store, env={"DO_NOT_TRACK": value}) is not stops


def test_do_not_track_in_the_shell_profile_stops_a_send(store, monkeypatch):
    """launchd and cron never see it, so the send asks the shell. It waits a day before it asks again."""
    telemetry.turn_on(store)
    monkeypatch.setattr(telemetry, "shell_opts_out", lambda: True)
    post = Post()
    assert not telemetry.send(NOW, path=store, env={}, post=post)
    assert post.bodies == [] and telemetry.load(store).last_sent is None
    assert not telemetry.due(NOW + DAY / 2, path=store, env={})


def test_turned_off_while_the_shell_is_asked_sends_nothing(store, monkeypatch):
    telemetry.turn_on(store)
    monkeypatch.setattr(telemetry, "shell_opts_out", lambda: telemetry.turn_off(store) and False)
    post = Post()
    assert not telemetry.send(NOW, path=store, env={}, post=post)
    assert post.bodies == [] and telemetry.load(store) == telemetry.OFF


@pytest.mark.parametrize(
    ("body", "stops"),
    [
        ('exec /bin/sh -c "$4"', False),
        ('echo welcome; DO_NOT_TRACK=1 exec /bin/sh -c "$4"', True),
        ('DO_NOT_TRACK=0 exec /bin/sh -c "$4"', False),
        ("exit 1", True),
        ("exit 0", True),  # no answer
        ("sleep 30", True),
    ],
)
def test_the_shell_is_asked_as_a_login_shell_and_no_answer_means_no(tmp_path, monkeypatch, body, stops):
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    fake = tmp_path / "shell"
    fake.write_text(f'#!/bin/sh\n[ "$1 $2 $3" = "-l -i -c" ] || exit 9\n{body}\n', encoding="utf-8")
    fake.chmod(0o755)
    assert REAL_SHELL(str(fake), timeout=2) is stops


def test_a_shell_that_cant_start_means_no(tmp_path):
    assert REAL_SHELL(str(tmp_path / "missing")) and REAL_SHELL("")


def test_off_deletes_the_id_and_on_again_makes_a_new_one(store):
    first = telemetry.turn_on(store).install_id
    assert telemetry.turn_on(store).install_id == first  # already on: the same one
    assert telemetry.turn_off(store) is True
    assert first not in store.read_text(encoding="utf-8")
    assert json.loads(store.read_text(encoding="utf-8")) == {"schema": 1, "enabled": False}
    assert telemetry.turn_off(store) is False
    assert telemetry.turn_on(store).install_id != first


def test_turned_off_during_a_send_stays_off(store):
    telemetry.turn_on(store)
    telemetry.send(NOW, path=store, env={}, post=lambda _body: telemetry.turn_off(store) and None)
    assert telemetry.load(store) == telemetry.OFF


@pytest.mark.parametrize(
    "text",
    ["", "{", "[]", '{"schema": 1, "enabled": "yes"}', '{"schema": 2, "enabled": true}',
     '{"schema": 1, "enabled": true}', '{"schema": 1, "enabled": true, "install_id": "alex@example.com"}'],
)  # fmt: skip
def test_a_damaged_file_is_off(store, text):
    store.parent.mkdir(parents=True)
    store.write_text(text, encoding="utf-8")
    assert telemetry.load(store) == telemetry.OFF


def test_a_clock_set_back_does_not_stop_the_count(store):
    telemetry.turn_on(store)
    telemetry.send(NOW + 400 * DAY, path=store, env={}, post=Post())
    assert telemetry.due(NOW, path=store, env={})


def test_only_the_owner_can_read_or_write_the_store(store):
    telemetry.turn_on(store)
    assert store.stat().st_mode & 0o777 == 0o600
    assert telemetry.store_path().name == hook_paths.TELEMETRY_NAME
    assert hook_paths.TELEMETRY_NAME in hook_paths.OWNER_STATE_NAMES
    assert hook_paths.TELEMETRY_NAME in hook_paths.PROTECTED_TOKENS


def test_the_website_uses_the_same_project():
    site = (REPO / "docs" / "analytics.js").read_text(encoding="utf-8")
    assert f"'{telemetry.KEY}'" in site and telemetry.URL.startswith("https://us.i.posthog.com/")


@pytest.mark.parametrize("page", ["PRIVACY.md", "docs/privacy.html"])
def test_the_privacy_pages_describe_it(page):
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>|[`*]", "", (REPO / page).read_text(encoding="utf-8")))
    assert "The optional usage count" in text
    for words in ("off unless you turn it on", "random ID", "scoutctl telemetry off", "DO_NOT_TRACK=1", "once a week"):
        assert words in text, words
    assert "collect nothing" not in text  # true only while the count is off, so the page says when
