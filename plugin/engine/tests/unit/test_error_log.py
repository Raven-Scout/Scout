"""The engine error log (scout/error_log.py) and its doctor note, #941.

A row keeps where an exception was raised, never what it said, and names no folder of the owner's.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scout import error_log, jsonl_log
from scout import run_id as run_ids
from scout.scripts import bootstrap_doctor

SECRET = "Alex told Priya the launch slips"
RUN_ID = "01KCRUNIDFORTHETESTS00000A"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    (v / ".scout-logs").mkdir(parents=True)
    return v


def _rows(vault: Path) -> list[dict[str, Any]]:
    return list(jsonl_log.read(error_log.errors_path(vault)))


def _raise_in(vault: Path) -> None:
    note = vault / "projects" / "launch.md"
    raise ValueError(f"{SECRET} ({note})")


def test_a_caught_error_is_kept_without_its_text(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(run_ids.ENV, RUN_ID)
    try:
        _raise_in(vault)
    except ValueError:
        assert error_log.record("hook:connector-log", vault=vault) is True

    (row,) = _rows(vault)
    assert (row["where"], row["type"], row["run_id"]) == ("hook:connector-log", "ValueError", RUN_ID)
    assert isinstance(row["pid"], int) and row["engine"]
    assert row["traceback"][-1].endswith(" in _raise_in")
    text = json.dumps(row)
    assert SECRET not in text and "launch.md" not in text


def test_frames_name_the_engine_relative_file_and_no_outside_folder(vault: Path) -> None:
    try:
        _raise_in(vault)
    except ValueError as e:
        error_log.record("x", e, vault=vault)

    frames = _rows(vault)[0]["traceback"]
    assert all(not f.startswith("/") for f in frames), frames
    # This test file lives outside the scout package: its path becomes <path>, never the folder it is in.
    assert frames[-1].startswith("<path>:") or frames[-1].startswith("tests/"), frames[-1]
    assert str(Path.home()) not in json.dumps(frames)


def test_an_oserror_keeps_its_errno_name_and_the_chain_its_types(vault: Path) -> None:
    try:
        try:
            raise KeyError("k")
        except KeyError as inner:
            raise FileNotFoundError(2, "gone", str(vault / "secret.md")) from inner
    except OSError as e:
        error_log.record("sessions.index:head", e, vault=vault)

    (row,) = _rows(vault)
    assert row["errno"] == "ENOENT" and row["chain"] == ["KeyError"]
    assert "secret.md" not in json.dumps(row)


def _frame_for(filename: str, vault: Path) -> str:
    try:
        exec(compile("raise KeyError('k')", filename, "exec"))  # noqa: S102 - a frame with this file name
    except KeyError as e:
        error_log.record("x", e, vault=vault)
    return _rows(vault)[-1]["traceback"][-1]


@pytest.mark.parametrize(
    ("relative", "shown"),
    [
        ("scripts/run.py", "scripts/run.py:1 in <module>"),
        ("scout/scripts/run.py", "scout/scripts/run.py:1 in <module>"),  # layout v2
        ("scout/brain/run.py", "<vault file>:1 in <module>"),
        ("projects/client launch/plan.py", "<vault file>:1 in <module>"),
        ("scripts/old/launch notes.py", "<vault file>:1 in <module>"),
    ],
)
def test_a_vault_frame_names_a_helper_and_never_a_note(vault: Path, relative: str, shown: str) -> None:
    assert _frame_for(f"{vault}/{relative}", vault) == shown


def test_a_frame_path_with_spaces_is_hidden_whole(vault: Path, tmp_path: Path) -> None:
    frame = _frame_for(str(tmp_path / "My Projects" / "client" / "tool.py"), vault)
    assert frame == "<path>:1 in <module>"
    assert _frame_for("<string>", vault) == "<string>:1 in <module>"


def test_a_frame_path_is_judged_after_dot_dots_are_resolved(vault: Path) -> None:
    sneaky = f"{error_log._engine_root()}/scout/../../../../{vault.name}/notes/plan.py"
    assert _frame_for(sneaky, vault) == "<path>:1 in <module>"


@pytest.mark.parametrize("name", ["<stdin>", "<client launch plan>", "<frozen ../../x>"])
def test_only_frozen_and_string_pseudo_files_are_kept(vault: Path, name: str) -> None:
    assert _frame_for(name, vault) == "<path>:1 in <module>"


def test_a_frame_file_that_isnt_utf8_is_still_recorded(vault: Path) -> None:
    try:
        # an engine file keeps its name, so the surrogate reaches the row
        exec(compile("raise KeyError('k')", f"{error_log._engine_root()}/scout/\udc80.py", "exec"))  # noqa: S102
    except KeyError as e:
        assert error_log.record("x", e, vault=vault) is True
    assert _rows(vault)[-1]["traceback"][-1] == "scout/\udc80.py:1 in <module>"


@pytest.mark.parametrize(
    ("text", "kept", "gone"),
    [
        ("\x1b[31mred\x1b[0m done", "red done", "\x1b"),
        ("open ~/private/notes.md failed", "<path>", "~/private"),
        ("see /opt/elsewhere/thing.py:3", "<path>", "/opt/elsewhere"),
        ("up ../../outside/x.py", "<path>", "../../outside"),
        ("at file:///opt/x.py", "<path>", "file://"),
    ],
)
def test_scrub(text: str, kept: str, gone: str) -> None:
    out = error_log.scrub(text)
    assert kept in out and gone not in out


def test_scrub_cuts_the_vault_and_the_engine_folders(vault: Path) -> None:
    inside = f"{vault}/scripts/run.py:4 in main"
    assert error_log.scrub(inside, vault=vault).startswith("scripts/run.py:4")
    engine = f"{error_log._engine_root()}/scout/hooks/pre_tool.py:9 in run"
    assert error_log.scrub(engine) == "scout/hooks/pre_tool.py:9 in run"


def test_record_outside_a_vault_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing = tmp_path / "no-vault"
    monkeypatch.setenv("SCOUT_DATA_DIR", str(missing))
    try:
        raise RuntimeError("x")
    except RuntimeError:
        assert error_log.record("x") is False
        assert error_log.record("x", vault=missing) is False
    assert not missing.exists()


def test_record_with_nothing_caught_writes_nothing(vault: Path) -> None:
    assert error_log.record("x", vault=vault) is False
    assert _rows(vault) == []


def test_record_never_raises(vault: Path) -> None:
    (vault / ".scout-logs").rmdir()
    (vault / ".scout-logs").write_text("not a folder")
    try:
        raise RuntimeError("x")
    except RuntimeError:
        assert error_log.record("x", vault=vault) is False


def test_an_odd_where_is_recorded_as_unknown(vault: Path) -> None:
    error_log.record("has space\nand a newline", RuntimeError("x"), vault=vault)
    assert _rows(vault)[0]["where"] == "unknown"


def test_the_log_is_capped(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(error_log, "MAX_BYTES", 600)
    for _ in range(20):
        error_log.record("x", RuntimeError("x"), vault=vault)
    path = error_log.errors_path(vault)
    assert jsonl_log.rotated(path).exists()
    assert path.stat().st_size + jsonl_log.rotated(path).stat().st_size < 2000


# ----- the doctor note --------------------------------------------------------------------------------------


NOW = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)


def _write(vault: Path, *rows: dict[str, Any]) -> None:
    path = error_log.errors_path(vault)
    with path.open("a", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")


def _at(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).isoformat(timespec="seconds").replace("+00:00", "Z")


def test_the_doctor_says_nothing_without_recent_errors(vault: Path) -> None:
    assert bootstrap_doctor._check_engine_errors(vault=vault, now=NOW) == []
    _write(vault, {"ts": _at(30), "where": "old", "type": "KeyError"})
    assert bootstrap_doctor._check_engine_errors(vault=vault, now=NOW) == []


def test_the_doctor_counts_recent_errors_and_names_the_newest(vault: Path) -> None:
    _write(
        vault,
        {"ts": _at(30), "where": "old", "type": "KeyError"},
        {"ts": _at(2), "where": "hook:pre-tool", "type": "OSError"},
        {"ts": "not a time", "where": "x", "type": "x"},
        {"ts": _at(1), "where": "sessions.index:head", "type": "UnicodeDecodeError"},
        {"ts": _at(3), "where": "written late", "type": "ValueError"},  # older than the newest: counted only
    )
    (note,) = bootstrap_doctor._check_engine_errors(vault=vault, now=NOW)
    assert note.startswith("engine: 3 caught errors in the last 7 days")
    assert f"the newest at {_at(1)}, a UnicodeDecodeError in sessions.index:head" in note


def test_the_doctor_scrubs_a_forged_row(vault: Path) -> None:
    """A run can write .scout-logs: what the doctor shows from a row is scrubbed and clipped again."""
    _write(vault, {"ts": _at(1), "where": "\x1b[2J/opt/private/notes.md " + "x" * 200, "type": "KeyError"})
    (note,) = bootstrap_doctor._check_engine_errors(vault=vault, now=NOW)
    assert "\x1b" not in note and "/opt/private" not in note
    assert len(note) < 300
