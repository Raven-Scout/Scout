from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.kb import live_run
from scout.replay import cli
from scout.replay.events import ReplayEvent, write_events
from scout.replay.render import play

runner = CliRunner()

EVENTS = [
    ReplayEvent(0.0, "run", {"mode": "morning-briefing", "date": "2026-12-18", "label": "demo"}),
    ReplayEvent(5.0, "read", {"connector": "linear", "what": "PROJ-1207"}),
    ReplayEvent(9.0, "end", {"duration_s": 9, "connectors": 1, "reads": 1, "claims": 0, "items": {}, "commits": 0}),
]


@pytest.fixture(autouse=True)
def _no_live_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests never depend on what runs on the machine they run on."""
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    monkeypatch.setattr(live_run, "commit_source_now", lambda _vault: None)


def _file(tmp_path: Path) -> Path:
    path = tmp_path / "replay.jsonl"
    write_events(path, EVENTS)
    return path


def test_play_into_a_pipe_is_plain_whole_and_immediate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict = {}
    monkeypatch.setattr("scout.replay.render.play", lambda _e, **options: seen.update(options) or play(_e, **options))
    path = tmp_path / "long.jsonl"
    write_events(path, [*EVENTS, ReplayEvent(9.0, "commit", {"sha": "a", "subject": "x" * 300})])
    result = runner.invoke(app, ["replay", "play", str(path)])
    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output and seen["seconds"] == 0.0
    assert "read   linear     PROJ-1207" in result.output and "x" * 300 in result.output


@pytest.mark.parametrize("no_color", [False, True])
def test_play_in_a_terminal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_color: bool) -> None:
    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    seen: dict = {}
    monkeypatch.setattr("scout.replay.render.play", lambda _events, **options: seen.update(options))
    monkeypatch.setattr(sys, "stdout", Terminal())
    monkeypatch.delenv("NO_COLOR", raising=False)
    if no_color:
        monkeypatch.setenv("NO_COLOR", "1")
    cli.play_file(_file(tmp_path), seconds=7.0, svg=None, force=False)
    assert (seen["color"], seen["seconds"]) == (not no_color, 7.0) and seen["width"] > 0


def test_a_closed_pipe_ends_quietly(tmp_path: Path) -> None:
    path = tmp_path / "long.jsonl"
    head = ReplayEvent(0.0, "run", {"label": "demo vault · invented data"})
    write_events(
        path, [head, *(ReplayEvent(float(i), "commit", {"sha": "a", "subject": "x" * 500}) for i in range(2000))]
    )
    command = [sys.executable, "-m", "scout", "replay", "play", str(path)]
    child = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=os.environ.copy())
    assert child.stdout is not None and child.stderr is not None
    child.stdout.read(10)
    child.stdout.close()
    errors = child.stderr.read()
    child.stderr.close()
    assert child.wait(timeout=60) == 0 and errors == b""


def test_play_writes_svg(tmp_path: Path) -> None:
    out = tmp_path / "a" / "replay.svg"
    result = runner.invoke(app, ["replay", "play", str(_file(tmp_path)), "--svg", str(out)])
    assert result.exit_code == 0, result.output
    assert out.read_text(encoding="utf-8").startswith("<svg")


def test_an_existing_file_is_kept_unless_forced(tmp_path: Path) -> None:
    out, link = tmp_path / "note.md", tmp_path / "link.svg"
    out.write_text("mine", encoding="utf-8")
    link.symlink_to(tmp_path / "nowhere")
    for path in (out, link):
        result = runner.invoke(app, ["replay", "play", str(_file(tmp_path)), "--svg", str(path)])
        assert result.exit_code == 1 and "--force" in result.output
    args = ["replay", "record", "--eval-result", str(tmp_path), "-o", str(out)]
    result = runner.invoke(app, args)
    assert result.exit_code == 1 and "--force" in result.output
    assert out.read_text(encoding="utf-8") == "mine" and link.is_symlink()
    assert runner.invoke(app, ["replay", "play", str(_file(tmp_path)), "--svg", str(out), "--force"]).exit_code == 0
    assert out.read_text(encoding="utf-8").startswith("<svg")


@pytest.mark.parametrize("how", ["mode", "process"])
def test_replay_does_not_write_files_during_a_scheduled_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    if how == "mode":
        monkeypatch.setenv("SCOUT_MODE", "research")
    else:
        source = live_run.CommitSource(True, "research", "ancestry")
        monkeypatch.setattr(live_run, "commit_source_now", lambda _vault: source)
    events, out = str(_file(tmp_path)), tmp_path / "out"
    for args in (
        ["play", events, "--svg", str(out)],
        ["play", events, "--svg", str(out), "--force"],
        ["record", "--eval-result", str(tmp_path), "-o", str(out)],
    ):
        result = runner.invoke(app, ["replay", *args])
        assert result.exit_code == 2 and "refused" in result.output, args
        assert not out.exists()
    assert runner.invoke(app, ["replay", "play", events]).exit_code == 0  # playing one is fine


def test_a_run_elsewhere_does_not_stop_the_owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run is live, but this terminal isn't part of it."""
    (tmp_path / "vault").mkdir()
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path / "vault"))
    monkeypatch.setattr(live_run, "commit_source_now", lambda _vault: live_run.CommitSource(False, "research", "host"))
    out = tmp_path / "out.svg"
    result = runner.invoke(app, ["replay", "play", str(_file(tmp_path)), "--svg", str(out)])
    assert result.exit_code == 0 and out.exists(), result.output


def test_a_run_in_the_default_vault_counts_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    default = tmp_path / "home" / "Scout"
    default.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    run = live_run.CommitSource(True, "research", "ancestry")
    monkeypatch.setattr(live_run, "commit_source_now", lambda vault: run if vault == default.resolve() else None)
    out = tmp_path / "out.svg"
    result = runner.invoke(app, ["replay", "play", str(_file(tmp_path)), "--svg", str(out)])
    assert result.exit_code == 2 and not out.exists()


def test_the_svg_never_replaces_the_recording(tmp_path: Path) -> None:
    events, link = _file(tmp_path), tmp_path / "link.svg"
    before = events.read_bytes()
    link.symlink_to(events)
    for svg in (events, link):
        result = runner.invoke(app, ["replay", "play", str(events), "--svg", str(svg), "--force"])
        assert result.exit_code == 1 and "is the recording itself" in result.output
    assert events.read_bytes() == before


def test_an_output_that_cannot_be_written_is_an_error_not_a_crash(tmp_path: Path) -> None:
    events = _file(tmp_path)
    for path in (tmp_path, events / "x.svg"):
        result = runner.invoke(app, ["replay", "play", str(events), "--svg", str(path)])
        assert result.exit_code == 1 and result.output.startswith("scoutctl replay: "), result.output


@pytest.mark.parametrize("text", ["", "not a replay\n", '{"schema_version": 1}\n'])
def test_a_file_without_events_is_an_error(tmp_path: Path, text: str) -> None:
    path = tmp_path / "replay.jsonl"
    path.write_text(text, encoding="utf-8")
    result = runner.invoke(app, ["replay", "play", str(path)])
    assert result.exit_code == 1 and "holds no replay events" in result.output


def test_play_rejects_future_schema(tmp_path: Path) -> None:
    path = tmp_path / "replay.jsonl"
    path.write_text('{"schema_version": 9}\n', encoding="utf-8")
    result = runner.invoke(app, ["replay", "play", str(path)])
    assert result.exit_code == 1 and "schema_version 9" in result.output


@pytest.mark.parametrize("seconds", ["nan", "inf", "0"])
def test_seconds_must_be_a_length_of_time(tmp_path: Path, seconds: str) -> None:
    result = runner.invoke(app, ["replay", "play", str(_file(tmp_path)), "--seconds", seconds])
    assert result.exit_code == 2


def test_record_refuses_a_folder_the_harness_did_not_make(tmp_path: Path) -> None:
    (tmp_path / "vault").mkdir()
    out = tmp_path / "x.jsonl"
    result = runner.invoke(app, ["replay", "record", "--eval-result", str(tmp_path), "-o", str(out)])
    assert result.exit_code == 1 and "not a sample from the eval harness" in result.output and not out.exists()


@pytest.fixture
def own(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A vault whose latest run replays as EVENTS."""
    seen = [ReplayEvent(0.0, "run", {**EVENTS[0].data, "label": "your vault"}), *EVENTS[1:]]
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr("scout.replay.own.derive_own_run", lambda given, run_id: seen if given == vault else [])
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    return vault


def test_replay_plays_the_vaults_latest_run(own: Path) -> None:
    for args in ([], ["--data-dir", str(own)], ["--run", "RUN1"]):
        result = runner.invoke(app, ["replay", *args])
        assert result.exit_code == 0 and "PROJ-1207" in result.output, result.output


def test_what_comes_from_a_vault_goes_out_with_the_notice(own: Path, tmp_path: Path) -> None:
    """Whichever way the replay leaves the terminal; the harness's invented data needs none."""
    events, svg = str(tmp_path / "x.jsonl"), str(tmp_path / "x.svg")
    for args in (["--svg", svg], ["record", "-o", events], ["play", events, "--svg", svg, "--force"], ["play", events]):
        result = runner.invoke(app, ["replay", *args])
        assert result.exit_code == 0 and "Read it all before you share it" in result.stderr, args
        assert "Read it all" not in result.stdout
    for named in ("channel names and ids", "repo names", "issue keys", "thread ids"):
        assert named in result.stderr
    write_events(
        tmp_path / "demo.jsonl", [ReplayEvent(0.0, "run", {"label": "demo vault · invented data"}), *EVENTS[1:]]
    )
    assert "Read it all" not in runner.invoke(app, ["replay", "play", str(tmp_path / "demo.jsonl")]).stderr


def test_a_scheduled_run_does_not_replay_the_vault(own: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_MODE", "research")
    for args in ([], ["--svg", str(own / "x.svg")], ["record", "-o", str(own / "x.jsonl")]):
        result = runner.invoke(app, ["replay", *args])
        assert result.exit_code == 2 and "try again after the run" in result.output
    assert not list(own.iterdir())


def test_options_in_the_wrong_place_are_not_ignored(own: Path) -> None:
    result = runner.invoke(app, ["replay", "--run", "RUN1", "record", "-o", str(own / "x.jsonl")])
    assert result.exit_code == 2 and "put the options after `record`" in result.output
    args = ["record", "--eval-result", str(own), "--run", "RUN1", "-o", str(own / "x.jsonl")]
    assert runner.invoke(app, ["replay", *args]).exit_code == 2


def test_a_folder_that_is_no_vault_is_an_error(tmp_path: Path) -> None:
    result = runner.invoke(app, ["replay", "--data-dir", str(tmp_path)])
    assert result.exit_code == 1 and "is not a Scout vault" in result.output


def test_no_replay_is_written_into_the_vault(own: Path, tmp_path: Path) -> None:
    (tmp_path / "link").symlink_to(own)
    (own / "note.md").write_text("mine", encoding="utf-8")
    recording = str(_file(tmp_path))
    folders = [own, own / "knowledge-base/new", own / "x/..", tmp_path / "link"]
    if own.with_name("VAULT").exists():  # a disk where the two names are one folder
        folders.append(own.with_name("VAULT"))
    for folder in folders:
        out = str(folder / "x.svg")
        for args in (["--svg", out], ["record", "-o", out], ["play", recording, "--svg", out]):
            result = runner.invoke(app, ["replay", *args])
            assert result.exit_code == 1 and "inside your vault" in result.output, (args, result.output)
    result = runner.invoke(app, ["replay", "record", "-o", str(own / "note.md"), "--force"])
    assert result.exit_code == 1 and [p.name for p in own.iterdir()] == ["note.md"]
    assert (own / "note.md").read_text(encoding="utf-8") == "mine"


def test_replay_files_are_the_owners_alone(own: Path, tmp_path: Path) -> None:
    events, svg = tmp_path / "x.jsonl", tmp_path / "x.svg"
    for path in (events, svg):
        path.write_text("old", encoding="utf-8")
        path.chmod(0o644)
    assert runner.invoke(app, ["replay", "record", "-o", str(events), "--force"]).exit_code == 0
    assert runner.invoke(app, ["replay", "--svg", str(svg), "--force"]).exit_code == 0
    assert [p.stat().st_mode & 0o777 for p in (events, svg)] == [0o600, 0o600]
