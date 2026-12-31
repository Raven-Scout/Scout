"""``scoutctl feedback``: the owner's useful and not useful marks, and what a run may read and write of them."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import item_feedback as fb
from scout.changes.store import read_signals
from scout.cli import app

DAY = "2026-11-20"
DAILY = """# Action items

## 🔴 Urgent
- [ ] [#A1A1] 🔴 **Send the [report](https://example.org/r) to Priya** — by noon
  - [ ] [#S1S1] Ask Sam for the figures
- [ ] [#B2B2] 🔴 **Call the lawyers** — see [[tulip-merger]]
  - [ ] [#S2S2] Find the number
"""


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    v = tmp_path / "Scout"
    for sub in ("action-items", "knowledge-base/topics", ".scout-logs"):
        (v / sub).mkdir(parents=True)
    (v / "scout-config.yaml").write_text("user:\n  name: Alex\n  timezone: UTC\n")
    (v / f"action-items/action-items-{DAY}.md").write_text(DAILY, encoding="utf-8")
    (v / "knowledge-base/topics/tulip-merger.md").write_text(
        "---\nvisibility: private\ntitle: Tulip Merger\n---\n# Tulip Merger\n", encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    monkeypatch.setenv("SCOUT_EVAL_TODAY", DAY)
    for name in ("SCOUT_MODE", "SCOUT_READER"):
        monkeypatch.delenv(name, raising=False)
    return v


def run(*args: str) -> tuple[int, str]:
    r = CliRunner().invoke(app, ["feedback", *args])
    return r.exit_code, r.output


def marks(*args: str) -> list[dict]:
    code, out = run("list", "--json", *args)
    assert code == 0, out
    return json.loads(out)["marks"]


def test_a_mark_is_kept_with_its_note_and_counts_as_engagement(vault: Path) -> None:
    before = (vault / f"action-items/action-items-{DAY}.md").read_bytes()
    code, out = run("not-useful", "--by-id", "[#a1a1]", "--note", "Priya\nalready has it")
    assert code == 0, out
    (mark,) = marks()
    assert (mark["item"], mark["date"], mark["verdict"]) == ("A1A1", DAY, "not-useful")
    assert mark["title"] == "Send the report to Priya"
    assert mark["note"] == "Priya already has it"
    assert mark["private"] is False and mark["handled"] is False
    path = fb.marks_path(vault, os.environ)
    assert path.stat().st_mode & 0o777 == 0o600
    (signal,) = read_signals(vault, os.environ)[0]
    assert (signal.kind, signal.surface, signal.ref) == ("item-feedback", "scoutctl", f"{DAY}/A1A1")
    assert (vault / f"action-items/action-items-{DAY}.md").read_bytes() == before  # the task is untouched


def test_the_same_press_twice_is_one_mark_and_another_verdict_replaces_it(vault: Path) -> None:
    run("useful", "--by-id", "A1A1", "--note", "good")
    assert run("useful", "--by-id", "A1A1") == (0, "already recorded\n")
    first = marks()[0]["id"]
    run("not-useful", "--by-id", "A1A1")
    (mark,) = marks()
    assert mark["verdict"] == "not-useful" and mark["id"] != first
    assert len(read_signals(vault, os.environ)[0]) == 1  # one signal per item and day


def test_clear_takes_the_mark_and_its_words_off_the_disk(vault: Path) -> None:
    run("not-useful", "--by-id", "A1A1", "--note", "a secret reason")
    run("useful", "--briefing")
    assert run("clear", "--by-id", "A1A1")[0] == 0
    assert [m["item"] for m in marks()] == [fb.BRIEFING]
    assert "a secret reason" not in fb.marks_path(vault, os.environ).read_text()
    assert run("clear", "--by-id", "A1A1") == (0, "nothing to clear\n")


@pytest.mark.parametrize(("tag", "private"), [("A1A1", False), ("S1S1", False), ("B2B2", True), ("S2S2", True)])
def test_a_mark_says_when_its_item_is_about_a_private_note(vault: Path, tag: str, private: bool) -> None:
    assert run("useful", "--by-id", tag)[0] == 0
    assert marks()[0]["private"] is private


def test_an_item_whose_privacy_cant_be_checked_is_private(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scout.item_privacy.all_labels", lambda *a, **k: 1 / 0)
    run("useful", "--by-id", "A1A1")
    assert marks()[0]["private"] is True


@pytest.mark.parametrize(
    "args",
    [
        ("useful",),
        ("useful", "--by-id", "A1A1", "--briefing"),
        ("useful", "--by-id", "ZZZZ"),
        ("useful", "--by-id", ""),
        ("useful", "--by-id", "A1A1", "--surface", "kb"),
        ("useful", "--by-id", "A1A1", "--note", "x" * 501),
        ("useful", "--by-id", "A1A1", "--date", "2026-11-19"),
        ("useful", "--by-id", "A1A1", "--date", "../x"),
    ],
)
def test_a_wrong_call_exits_2_and_writes_nothing(vault: Path, args: tuple[str, ...]) -> None:
    assert run(*args)[0] == 2
    assert not fb.marks_path(vault, os.environ).exists()


def test_a_run_reads_and_handles_marks_but_cant_make_one(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run("useful", "--by-id", "A1A1")
    run("not-useful", "--briefing")
    monkeypatch.setenv("SCOUT_MODE", "dreaming-nightly")
    assert run("useful", "--by-id", "S1S1")[0] == 2
    assert run("clear", "--by-id", "A1A1")[0] == 2
    first, second = marks("--new")
    assert run("handled", first["id"], first["id"]) == (0, "handled: 1\n")
    assert [m["id"] for m in marks("--new")] == [second["id"]]
    assert [m["handled"] for m in marks()] == [True, False]
    assert run("handled", "fb-000000000000", second["id"])[0] == 2  # one wrong id: none is recorded
    assert [m["id"] for m in marks("--new")] == [second["id"]]


def test_a_handled_mark_that_changes_is_new_again(vault: Path) -> None:
    run("useful", "--by-id", "A1A1")
    run("handled", marks()[0]["id"])
    run("useful", "--by-id", "A1A1", "--note", "because it named the time")
    assert [m["note"] for m in marks("--new")] == ["because it named the time"]


def test_an_agent_reader_sees_no_marks(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run("useful", "--by-id", "A1A1")
    monkeypatch.setenv("SCOUT_READER", "agent:other")
    code, out = run("list")
    assert code == 2 and "Priya" not in out


def test_old_rows_go_and_damaged_ones_are_skipped(vault: Path) -> None:
    now = dt.datetime(2026, 11, 20, 9, tzinfo=dt.UTC)

    def mark(item: str, at: dt.datetime) -> None:
        fb.record(
            vault, os.environ, date=at.date(), item=item, verdict="useful", title=item, private=False, now=at
        )  # fmt: skip

    mark("OLD1", now - dt.timedelta(days=fb.KEEP_DAYS + 1))
    path = fb.marks_path(vault, os.environ)
    with path.open("a") as f:
        f.write('not json\n{"id": "fb-1", "verdict": "useful"}\n')
    mark("NEW1", now)
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [r["item"] for r in rows] == ["NEW1"]


def test_marks_are_kept_apart_by_vault(vault: Path, tmp_path: Path) -> None:
    run("useful", "--by-id", "A1A1")
    since = dt.datetime(2000, 1, 1, tzinfo=dt.UTC)
    assert fb.standing(tmp_path / "Other", os.environ, since=since) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_a_file_that_cant_be_read_is_not_replaced(vault: Path) -> None:
    run("useful", "--by-id", "A1A1")
    path = fb.marks_path(vault, os.environ)
    path.chmod(0)
    assert run("useful", "--briefing")[0] == 2
    path.chmod(0o600)
    assert [m["item"] for m in marks()] == ["A1A1"]
