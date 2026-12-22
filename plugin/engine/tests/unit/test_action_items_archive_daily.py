"""The action-items phase's Step 0, done by `scoutctl action-items materialize` (#931 part 2): daily files
dated more than 7 days back move into `action-items/archive/`, never overwriting, idempotently."""

from __future__ import annotations

import datetime as dt
import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.action_items import materialize as mat
from scout.action_items.cli import app
from scout.action_items.materialize import ARCHIVE_AFTER_DAYS, LOOKBACK_DAYS, archive_old_daily_files

TODAY = dt.date(2026, 12, 13)


def _vault(tmp_path: Path, *days: str) -> Path:
    folder = tmp_path / "action-items"
    folder.mkdir(parents=True)
    for day in days:
        (folder / f"action-items-{day}.md").write_text(f"# Action Items — {day}\n- [ ] [#T{day[-2:]}] **x**\n")
    return tmp_path


def _names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def test_moves_only_files_older_than_seven_days(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "2026-12-05", "2026-12-06", "2026-12-12", "2026-12-13", "2026-12-14", "2025-01-01")
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == ["action-items-2025-01-01.md", "action-items-2026-12-05.md"]
    assert result.kept == [] and result.error == ""
    folder = vault / "action-items"
    # 2026-12-06 is exactly 7 days old: it stays, and the carry-forward may still pick it.
    assert _names(folder) == [
        "action-items-2026-12-06.md",
        "action-items-2026-12-12.md",
        "action-items-2026-12-13.md",
        "action-items-2026-12-14.md",
        "archive",
    ]
    assert _names(folder / "archive") == ["action-items-2025-01-01.md", "action-items-2026-12-05.md"]
    assert (folder / "archive" / "action-items-2026-12-05.md").read_text().startswith("# Action Items — 2026-12-05")


def test_it_never_moves_what_the_carry_forward_could_pick() -> None:
    assert ARCHIVE_AFTER_DAYS >= LOOKBACK_DAYS


def test_running_it_again_moves_nothing(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "2026-11-01", "2026-12-12")
    first = archive_old_daily_files(vault, TODAY)
    before = {p: p.read_bytes() for p in (vault / "action-items").rglob("*") if p.is_file()}
    second = archive_old_daily_files(vault, TODAY)
    assert first.moved == ["action-items-2026-11-01.md"]
    assert second.moved == [] and second.kept == [] and second.error == ""
    assert {p: p.read_bytes() for p in (vault / "action-items").rglob("*") if p.is_file()} == before


def test_it_never_overwrites_an_archived_file(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "2026-11-01", "2026-11-02")
    archive = vault / "action-items" / "archive"
    archive.mkdir()
    (archive / "action-items-2026-11-01.md").write_text("the archived copy\n")
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == ["action-items-2026-11-02.md"]
    assert result.kept == ["action-items-2026-11-01.md"]
    assert (archive / "action-items-2026-11-01.md").read_text() == "the archived copy\n"
    assert (vault / "action-items" / "action-items-2026-11-01.md").exists()
    assert archive_old_daily_files(vault, TODAY).kept == ["action-items-2026-11-01.md"]  # still, every time


@pytest.mark.parametrize("trace", ["hard link", "same bytes"])
def test_a_move_cut_short_earlier_is_finished_not_warned_about(tmp_path: Path, trace: str) -> None:
    """A run that linked into archive/ and died before the unlink leaves the same file in both places:
    the next run removes the copy left behind instead of listing it as kept forever (review of #1066)."""
    vault = _vault(tmp_path, "2026-11-01")
    source = vault / "action-items" / "action-items-2026-11-01.md"
    archive = vault / "action-items" / "archive"
    archive.mkdir()
    if trace == "hard link":
        os.link(source, archive / source.name)
    else:
        (archive / source.name).write_bytes(source.read_bytes())
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == ["action-items-2026-11-01.md"] and result.kept == [] and result.error == ""
    assert not source.exists()
    assert (archive / source.name).read_text().startswith("# Action Items — 2026-11-01")
    assert archive_old_daily_files(vault, TODAY) == mat.DailyArchive()


def test_same_size_other_bytes_and_symlinks_are_still_kept(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "2026-11-01", "2026-11-02")
    folder = vault / "action-items"
    archive = folder / "archive"
    archive.mkdir()
    first = folder / "action-items-2026-11-01.md"
    (archive / first.name).write_bytes(bytes(b ^ 1 for b in first.read_bytes()))  # same size, other bytes
    (archive / "action-items-2026-11-02.md").symlink_to(folder / "action-items-2026-11-02.md")
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == [] and result.kept == ["action-items-2026-11-01.md", "action-items-2026-11-02.md"]
    assert first.exists() and (folder / "action-items-2026-11-02.md").exists()


def test_a_same_file_check_that_fails_keeps_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, "2026-11-01")
    source = vault / "action-items" / "action-items-2026-11-01.md"
    (vault / "action-items" / "archive").mkdir()
    (vault / "action-items" / "archive" / source.name).write_bytes(source.read_bytes())

    def refuse(*args: object, **kwargs: object) -> bool:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(mat.filecmp, "cmp", refuse)
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == [] and result.kept == ["action-items-2026-11-01.md"] and result.error == ""
    assert source.exists()


def test_only_daily_files_move(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "2026-11-01")
    folder = vault / "action-items"
    for name in ("backlog.md", "action-items-2026-11-01.md.bak", "notes-2026-11-01.md", "action-items-2026-13-01.md"):
        (folder / name).write_text("x\n")
    (folder / "context").mkdir()
    (folder / "action-items-2026-10-01.md").mkdir()  # a folder with a daily file's name
    target = tmp_path / "elsewhere.md"
    target.write_text("not ours\n")
    (folder / "action-items-2026-10-02.md").symlink_to(target)
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == ["action-items-2026-11-01.md"]
    assert (folder / "action-items-2026-10-02.md").is_symlink()
    assert (folder / "action-items-2026-10-01.md").is_dir()
    assert (folder / "action-items-2026-13-01.md").exists()


def test_nothing_due_creates_no_archive_folder(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "2026-12-12")
    assert archive_old_daily_files(vault, TODAY).moved == []
    assert not (vault / "action-items" / "archive").exists()


def test_no_action_items_folder_is_a_no_op(tmp_path: Path) -> None:
    assert archive_old_daily_files(tmp_path, TODAY) == mat.DailyArchive()


def test_a_symlinked_action_items_folder_is_left_alone(tmp_path: Path) -> None:
    real = _vault(tmp_path / "real", "2026-11-01")
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "action-items").symlink_to(real / "action-items")
    assert archive_old_daily_files(vault, TODAY) == mat.DailyArchive()
    assert (real / "action-items" / "action-items-2026-11-01.md").exists()


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_an_archive_that_is_not_a_folder_moves_nothing(tmp_path: Path, kind: str) -> None:
    vault = _vault(tmp_path, "2026-11-01")
    archive = vault / "action-items" / "archive"
    if kind == "file":
        archive.write_text("x\n")
    else:
        (tmp_path / "other").mkdir()
        archive.symlink_to(tmp_path / "other")
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == [] and result.kept == ["action-items-2026-11-01.md"]
    assert "is not a folder" in result.error
    assert (vault / "action-items" / "action-items-2026-11-01.md").exists()
    assert not list((tmp_path / "other").iterdir()) if kind == "symlink" else True


def test_without_hard_links_it_still_never_overwrites(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, "2026-11-01", "2026-11-02")
    archive = vault / "action-items" / "archive"
    archive.mkdir()
    (archive / "action-items-2026-11-01.md").write_text("the archived copy\n")

    def no_links(src: object, dst: object) -> None:
        raise OSError(45, "Operation not supported")

    monkeypatch.setattr(mat.os, "link", no_links)
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == ["action-items-2026-11-02.md"] and result.kept == ["action-items-2026-11-01.md"]
    assert (archive / "action-items-2026-11-01.md").read_text() == "the archived copy\n"
    assert (archive / "action-items-2026-11-02.md").exists()
    assert not (vault / "action-items" / "action-items-2026-11-02.md").exists()


def test_a_failed_rename_keeps_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, "2026-11-01")

    def refuse(*args: object) -> None:
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr(mat.os, "link", refuse)
    monkeypatch.setattr(mat.os, "rename", refuse)
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == [] and result.kept == ["action-items-2026-11-01.md"]
    assert (vault / "action-items" / "action-items-2026-11-01.md").exists()


def test_a_failed_unlink_leaves_one_copy_where_it_was(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, "2026-11-01")
    real_unlink = os.unlink
    calls: list[str] = []

    def unlink_once_fails(path: object) -> None:
        calls.append(str(path))
        if len(calls) == 1:
            raise OSError(1, "Operation not permitted")
        real_unlink(path)  # type: ignore[arg-type]

    monkeypatch.setattr(mat.os, "unlink", unlink_once_fails)
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == [] and result.kept == ["action-items-2026-11-01.md"]
    assert (vault / "action-items" / "action-items-2026-11-01.md").exists()
    assert not (vault / "action-items" / "archive" / "action-items-2026-11-01.md").exists()


def test_an_unlistable_folder_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, "2026-11-01")

    def refuse(self: Path) -> object:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "iterdir", refuse)
    result = archive_old_daily_files(vault, TODAY)
    assert result.moved == [] and result.error.startswith("PermissionError")


# ----- through `scoutctl action-items materialize` -----------------------------------------------------


def test_materialize_archives_before_it_carries_forward(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "2026-11-01", "2026-12-12")
    out = CliRunner().invoke(app, ["materialize", "--date", "2026-12-13", "--data-dir", str(vault)])
    assert out.exit_code == 0, out.output
    assert "materialize: archived action-items/action-items-2026-11-01.md -> action-items/archive/" in out.stdout
    assert "materialize: created" in out.stdout
    assert (vault / "action-items" / "archive" / "action-items-2026-11-01.md").exists()
    assert (vault / "action-items" / "action-items-2026-12-13.md").exists()


def test_materialize_archives_even_when_todays_file_exists(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "2026-11-01", "2026-12-13")
    out = CliRunner().invoke(app, ["materialize", "--date", "2026-12-13", "--data-dir", str(vault)])
    assert out.exit_code == 0, out.output
    assert "archived action-items/action-items-2026-11-01.md" in out.stdout
    assert "nothing to do" in out.stdout
    again = CliRunner().invoke(app, ["materialize", "--date", "2026-12-13", "--data-dir", str(vault)])
    assert "archived" not in again.stdout


def test_materialize_says_what_it_left_in_place(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "2026-11-01")
    (vault / "action-items" / "archive").mkdir()
    (vault / "action-items" / "archive" / "action-items-2026-11-01.md").write_text("kept\n")
    out = CliRunner().invoke(app, ["materialize", "--date", "2026-12-13", "--data-dir", str(vault)])
    assert out.exit_code == 0
    assert "left action-items/action-items-2026-11-01.md in place" in out.stderr


def test_materialize_reports_an_archive_error(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "2026-11-01")
    (vault / "action-items" / "archive").write_text("x\n")
    out = CliRunner().invoke(app, ["materialize", "--date", "2026-12-13", "--data-dir", str(vault)])
    assert out.exit_code == 0
    assert "archiving old daily files failed:" in out.stderr


def test_a_future_date_never_archives_this_weeks_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``--date`` in the future still counts the archive back from today (review of #1066)."""
    vault = _vault(tmp_path, "2026-11-01", "2026-12-10", "2026-12-13")
    monkeypatch.setenv("SCOUT_EVAL_TODAY", "2026-12-13")  # stands in for the real today
    out = CliRunner().invoke(app, ["materialize", "--date", "2027-01-15", "--data-dir", str(vault)])
    assert out.exit_code == 0, out.output
    assert "archived action-items/action-items-2026-11-01.md" in out.stdout
    folder = vault / "action-items"
    assert (folder / "action-items-2026-12-10.md").exists() and (folder / "action-items-2026-12-13.md").exists()
    assert _names(folder / "archive") == ["action-items-2026-11-01.md"]


def test_materialize_uses_the_eval_pinned_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, "2026-11-20", "2026-11-28")
    monkeypatch.setenv("SCOUT_EVAL_TODAY", "2026-11-28")
    out = CliRunner().invoke(app, ["materialize", "--data-dir", str(vault)])
    assert out.exit_code == 0, out.output
    assert "archived action-items/action-items-2026-11-20.md" in out.stdout
    assert (vault / "action-items" / "action-items-2026-11-28.md").exists()
