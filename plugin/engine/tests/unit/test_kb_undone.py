"""``scoutctl kb undone``: what a later run is told about the changes the owner took back."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.cli import app, delegate_write_refusal
from scout.kb import undo as ku
from scout.kb import undone as kd
from scout.repo_sync import RepoSyncError
from scout.sandbox import kb_broker
from scout.scripts import pre_session_data as psd
from scout.scripts import session_context_kb as kbs

from .privacy_vault_helpers import git
from .test_kb_undo import TEXT, A, B, commit, save, vault  # noqa: F401 - the vault fixture

KB = "knowledge-base/"
WRONG = TEXT.replace("Two.", "Priya owns it.")


@pytest.fixture
def undo(vault: Path) -> Callable[..., str]:  # noqa: F811
    def run(*shas: str, notes: tuple[str, ...] = (), reason: str | None = None) -> str:
        out = ku.undo(vault, shas, notes, env={}, reason=reason)
        assert out.commit is not None, out.refused
        return git(vault, "rev-parse", "HEAD").strip()

    return run


def rows(vault: Path, *paths: str, reader: str = "autonomous") -> list[dict[str, Any]]:  # noqa: F811
    return [r.to_json() for r in kd.undone(vault, reader, paths)]


# ----- the record --------------------------------------------------------------------------------


def test_an_undo_is_recorded_with_its_reason_and_the_change(vault, undo) -> None:  # noqa: F811
    sha = save(vault, "dreaming [21:04]: owner", {A: WRONG})
    made = undo(sha, reason="  Priya only covered\nfor a week. ")
    (row,) = rows(vault)
    assert row["path"] == A and row["change"] == "edited" and row["moved_to"] is None
    assert row["commit"] == made[:12] and row["undone_at"][:4].isdigit()
    assert row["reason"] == "Priya only covered for a week."
    assert "+Priya owns it." in row["diff"] and "-Two." in row["diff"]  # as the run had made it
    assert row["visibility"] == "normal" and row["reason_visibility"] == "normal"
    assert git(vault, "log", "-1", "--format=%s").strip() == f"undo: took back changes to 1 note (save {sha[:7]})"


def test_no_reason_is_no_reason(vault, undo) -> None:  # noqa: F811
    undo(save(vault, "work: x", {A: WRONG}), reason=" \n ")
    (row,) = rows(vault)
    assert row["reason"] is None and row["reason_visibility"] is None
    assert "Scout-Undo-Reason" not in git(vault, "log", "-1", "--format=%B")


def test_a_reason_cannot_add_trailers_and_a_long_one_is_refused(vault, undo) -> None:  # noqa: F811
    sha = save(vault, "work: x", {A: WRONG})
    before = git(vault, "rev-parse", "HEAD")
    with pytest.raises(RepoSyncError, match="301 characters"):
        ku.undo(vault, [sha], env={}, reason="x" * 301)
    assert git(vault, "rev-parse", "HEAD") == before and (vault / A).read_text() == WRONG
    undo(sha, reason="no\nScout-Undo: put-back")
    (row,) = rows(vault)
    assert row["reason"] == "no Scout-Undo: put-back"


def test_a_vault_with_no_undo_or_no_save_has_none(vault, tmp_path) -> None:  # noqa: F811
    assert rows(vault) == []
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q")
    assert rows(empty) == []


def test_only_an_undos_own_commit_counts(vault) -> None:  # noqa: F811
    save(vault, "dreaming [21:04]: x\n\nScout-Undo: taken-back", {A: WRONG})
    assert rows(vault) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({f"{KB}topics/new.md": "# New\n\nText.\n"}, (f"{KB}topics/new.md", "added", None)),
        ({B: None}, (B, "deleted", None)),
        ({A: None, f"{KB}archive/demo.md": TEXT}, (A, "moved", f"{KB}archive/demo.md")),
    ],
)
def test_added_deleted_and_moved_notes(vault, undo, change, expected) -> None:  # noqa: F811
    undo(save(vault, "work: files", change))
    (row,) = rows(vault)
    assert (row["path"], row["change"], row["moved_to"]) == expected
    # and made again, by anyone, it no longer stands
    save(vault, "work: again", change)
    assert rows(vault) == []


# ----- what no longer stands ---------------------------------------------------------------------


def test_a_change_the_owner_put_back_is_settled(vault, undo) -> None:  # noqa: F811
    first = undo(save(vault, "work: x", {A: WRONG}))
    second = undo(first)
    assert f"Scout-Undo: put-back\nScout-Undo-Of: {first}" in git(vault, "log", "-1", "--format=%B")
    assert rows(vault) == []
    save(vault, "work: later", {A: WRONG.replace("Priya owns it.", "Sam owns it.")})
    assert rows(vault) == []  # the undo was undone: later edits don't bring it back
    save(vault, "work: as it was", {A: WRONG})
    undo(second)  # taken away once more
    assert [r["path"] for r in rows(vault)] == [A]


def test_a_change_undone_once_more_keeps_its_first_reason(vault, undo) -> None:  # noqa: F811
    given_back = undo(undo(save(vault, "work: x", {A: WRONG}), reason="Sam owns it."))
    undo(given_back)
    assert [r["reason"] for r in rows(vault)] == ["Sam owns it."]
    given_back = undo(git(vault, "rev-parse", "HEAD").strip())
    undo(given_back, reason="Asked Sam again.")
    assert [r["reason"] for r in rows(vault)] == ["Asked Sam again."]


def test_a_change_typed_in_again_by_hand_is_settled_and_half_of_it_is_not(vault, undo) -> None:  # noqa: F811
    changed = TEXT.replace("Two.", "2.").replace("Four.", "4.")
    undo(save(vault, "work: x", {A: f"---\nlast_updated: 2031-01-01\n---\n{changed}"}))
    (vault / A).write_text(TEXT.replace("Two.", "2."))
    assert len(rows(vault)) == 1
    (vault / A).write_text(f"---\nlast_updated: 2031-02-02\n---\n{changed}\nMore.\n")  # its date moved on
    assert rows(vault) == []


def test_an_undo_with_a_replayed_id_is_settled_by_the_notes_text(vault, undo) -> None:  # noqa: F811
    first = undo(save(vault, "work: x", {A: WRONG}))
    undo(first)
    message = git(vault, "log", "-1", "--format=%B").replace(first, "0" * 40)
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--amend", "-m", message)
    assert rows(vault) == []


def test_undoing_an_undo_and_a_save_together(vault, undo) -> None:  # noqa: F811
    first = undo(save(vault, "work: x", {A: WRONG}))
    other = save(vault, "work: y", {B: "# Alex\n\nLeft.\n"})
    undo(first, other)
    assert [r["path"] for r in rows(vault)] == [B]  # A has its change again


def test_one_note_of_an_undo_put_back(vault, undo) -> None:  # noqa: F811
    first = undo(save(vault, "work: x", {A: WRONG, B: "# Alex\n\nLeft.\n"}))
    undo(first, notes=(A,))
    assert [r["path"] for r in rows(vault)] == [B]


def test_only_a_date_that_moved_is_no_change(vault, undo) -> None:  # noqa: F811
    save(vault, "seed 2", {A: f"---\nlast_updated: 2031-01-01\n---\n{TEXT}"})
    undo(save(vault, "work: date", {A: f"---\nlast_updated: 2031-01-02\n---\n{TEXT}"}))
    assert rows(vault) == []


def test_a_note_renamed_since_is_followed_and_a_deleted_one_is_not_listed(vault, undo) -> None:  # noqa: F811
    undo(save(vault, "work: x", {A: WRONG, B: "# Alex\n\nLeft.\n"}))
    moved = f"{KB}archive/demo.md"
    save(vault, "work: tidy", {A: None, moved: TEXT, B: None})
    assert [r["path"] for r in rows(vault)] == [moved]
    assert [r["path"] for r in rows(vault, A)] == [moved]  # found by its old name too


# ----- who sees it -------------------------------------------------------------------------------


def test_only_the_owner_and_runs_see_it(vault, undo) -> None:  # noqa: F811
    undo(save(vault, "work: x", {A: WRONG}))
    assert len(rows(vault, reader="owner")) == 1
    for reader in ("agent:someone", "delegate:phone", "elsewhere"):
        assert rows(vault, reader=reader) == []
    refusal = delegate_write_refusal(["kb", "undone"], {"SCOUT_READER": "delegate:phone"})
    assert refusal is not None
    assert ("undone",) in kb_broker.ALLOWED and ("undo",) not in kb_broker.ALLOWED


def test_a_private_note_marks_its_row_and_the_shared_reason(vault, undo) -> None:  # noqa: F811
    secret = f"{KB}people/priya.md"
    text = "---\nvisibility: private\n---\n# Priya\n\nOne.\n"
    save(vault, "seed 2", {secret: text})
    undo(save(vault, "work: x", {secret: text + "Two.\n", A: WRONG}), reason="Not hers to know.")
    got = {r["path"]: r for r in rows(vault)}
    assert got[secret]["visibility"] == "private" and got[A]["visibility"] == "normal"
    assert {r["reason_visibility"] for r in got.values()} == {"private"}


def test_unreadable_history_is_never_none(vault, undo, monkeypatch) -> None:  # noqa: F811
    undo(save(vault, "work: x", {A: WRONG}))
    monkeypatch.setattr(kd.actions, "_blob", lambda *_: None)
    with pytest.raises(kd.Unreadable):
        rows(vault)
    res = CliRunner().invoke(app, ["kb", "undone", "--repo", str(vault)])
    assert res.exit_code == 1 and "can't be read" in res.stdout
    assert psd.get_undone_changes(vault, "autonomous") is None


# ----- the commands ------------------------------------------------------------------------------


def test_the_commands(vault) -> None:  # noqa: F811
    sha = save(vault, "work: x", {A: WRONG, B: "# Alex\n\nLeft.\n"})

    def ask(*args: str) -> tuple[int, str]:
        res = CliRunner().invoke(app, ["kb", *args, "--repo", str(vault)])
        return res.exit_code, res.stdout

    code, out = ask("undone")
    assert code == 0 and out == "No undone changes.\n"
    assert ask("undo", sha, "--yes", "--reason", "x" * 301)[0] == 2
    assert (vault / A).read_text() == WRONG
    assert ask("undo", sha, "--yes", "--reason", "Not true.")[0] == 0
    code, out = ask("undone", A)
    assert code == 0 and f"{A}: edited, undone " in out and "  why: Not true." in out and "  +Priya owns it." in out
    assert B not in out
    assert {r["path"] for r in json.loads(ask("undone", f"{KB}people/", "--json")[1])} == {B}
    assert len(json.loads(ask("undone", str(vault), "--json")[1])) == 2
    assert ask("undone", f"{KB}topics")[1] == "No undone changes to these notes.\n"
    assert ask("undone", "/etc/passwd")[0] == 2 and ask("undone", "../x")[0] == 2


# ----- the session context -----------------------------------------------------------------------


def test_the_session_context_lists_them(vault, undo, monkeypatch) -> None:  # noqa: F811
    long = "\n".join(f"Line {n}." for n in range(100))
    undo(save(vault, "work: x", {A: f"{TEXT}\n{long}\n"}), reason="Too long.")
    monkeypatch.setattr(psd, "get_pr_authored", lambda: [])
    monkeypatch.setattr(psd, "get_pr_review_requested", lambda: [])
    section = psd.gather("briefing", scout_dir=vault).undone_changes
    assert section is not None and section["total"] == 1 and section["truncated"] is False
    (row,) = section["changes"]
    assert row["reason"] == "Too long." and row["diff_cut"] is True
    assert len(row["diff"].splitlines()) == kbs.UNDONE_DIFF_LINES


def test_the_budget_drops_old_diffs_before_any_row() -> None:
    changes = [{"path": f"{KB}{n}.md", "reason": "r", "diff": "x" * 1_000, "diff_cut": False} for n in range(30)]
    section = {"changes": changes, "total": 30, "truncated": False}
    out = kbs.fit_budget({"undone_changes": section})["undone_changes"]
    assert len(out["changes"]) == 30 and out["truncated"] is False
    assert out["changes"][0]["diff"] and out["changes"][-1]["diff"] is None and out["changes"][-1]["diff_cut"] is True
    many = {"changes": [{"path": "x" * 500, "diff": None} for _ in range(100)], "total": 100, "truncated": False}
    out = kbs.fit_budget({"undone_changes": many})["undone_changes"]
    assert 0 < len(out["changes"]) < 100 and out["truncated"] is True and out["total"] == 100
    assert kbs.fit_budget({"undone_changes": None}) == {"undone_changes": None}


# ----- after a merge of notes, and after an import -----------------------------------------------


def _joint(vault: Path, kind: str, files: dict[str, str | None]) -> str:  # noqa: F811
    return save(vault, f"scout: notes\n\n{ku.JOINT_TRAILER}: {kind}", files)


def test_a_change_undone_in_a_note_that_was_merged_is_told_of_the_note_it_went_into(vault, undo) -> None:  # noqa: F811
    other, third = f"{KB}topics/other.md", f"{KB}topics/third.md"
    save(vault, "work: x", {other: "# Other\n\nIts own line.\n", third: "# Third\n\nIts own.\n"})
    made = undo(save(vault, "work: x", {A: WRONG}), reason="wrong person")
    merged = f"# Other\n\nIts own line.\n\n## Demo\n{TEXT.removeprefix('# Demo')}"
    _joint(vault, "merge", {A: None, other: merged})
    (row,) = rows(vault, other)
    assert (row["path"], row["reason"], row["commit"]) == (other, "wrong person", made[:12])
    # taken back, then merged into another note, which is renamed
    _joint(vault, "undo", {A: TEXT, other: "# Other\n\nIts own line.\n"})
    _joint(vault, "merge", {A: None, third: merged.replace("Other", "Third")})
    renamed = f"{KB}topics/last.md"
    _joint(vault, "rename", {third: None, renamed: merged.replace("Other", "Third")})
    assert [r["path"] for r in rows(vault)] == [renamed]
    save(vault, "work: x", {renamed: merged.replace("Two.", "Priya owns it.")})
    assert rows(vault) == []  # the change is back


def test_a_change_undone_in_a_note_that_was_deleted_is_not_told(vault, undo) -> None:  # noqa: F811
    undo(save(vault, "work: x", {A: WRONG}))
    save(vault, "work: x", {A: None})
    assert rows(vault) == []


def test_an_undone_import_is_not_told_to_runs(vault, undo) -> None:  # noqa: F811
    from scout.kb.import_notes import _sealed

    undo(save(vault, "work: x", {A: WRONG}), reason="wrong person")
    into = f"{KB}personal/imported/notes/"
    copy = _sealed({"visibility": "private", "imported_from": "Diary.md", "import_id": "folder-1"}, "Dear diary.\n")
    undo(save(vault, "kb import: notes", {f"{into}Diary.md": copy, f"{into}map-1a2b3c4d.png": b"\x89PNG\0"}))
    assert [r["reason"] for r in rows(vault)] == ["wrong person"]


def test_a_run_that_moved_or_copied_an_imported_note_is_told(vault, undo) -> None:  # noqa: F811
    from scout.kb.import_notes import _sealed

    at, to = f"{KB}personal/imported/notes/Shed.md", f"{KB}projects/Shed.md"
    copy = _sealed({"visibility": "private", "imported_from": "Shed.md", "import_id": "folder-1"}, "A shed.\n" * 40)
    save(vault, "kb import: notes", {at: copy})
    undo(save(vault, "work: x", {at: None, to: copy}), reason="leave it there")
    undo(save(vault, "work: y", {to: copy}), reason="no second one")
    again = _sealed({"visibility": "private", "imported_from": "Shed.md", "import_id": "folder-2"}, "A shed.\n" * 40)
    undo(save(vault, "kb import: notes", {at: None, f"{KB}personal/imported/notes/My shed.md": again}))
    assert sorted(r["reason"] for r in rows(vault)) == ["leave it there", "no second one"]


def test_each_joint_save_is_read_once(vault, undo, monkeypatch) -> None:  # noqa: F811
    from scout.kb import undone

    for i in range(3):
        name = f"{KB}topics/gone-{i}.md"
        save(vault, "work: x", {name: "# One\n"})
        undo(save(vault, "work: y", {name: "# One\n\nMore.\n"}))
        save(vault, "work: z", {name: None})
    for i in range(4):
        save(vault, f"work: {i}\n\n{undone.JOINT_TRAILER}: rename", {f"{KB}topics/other-{i}.md": f"{i}\n"})
    asked: list[str] = []
    real = undone._joint
    monkeypatch.setattr(undone, "_joint", lambda v, sha: asked.append(sha) or real(v, sha))
    assert rows(vault) == []
    assert len(asked) == len(set(asked)) == 4
