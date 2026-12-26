"""``scoutctl kb undo``: one save, several saves or one note's change taken back, with every later edit kept."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import delegate_apply as da
from scout.changes import actions
from scout.cli import app, delegate_write_refusal
from scout.kb import undo as ku
from scout.kb.privacy import classify, load_policy
from scout.repo_sync import RepoSyncError

from .privacy_vault_helpers import git

KB = "knowledge-base/"
A, B = f"{KB}projects/demo.md", f"{KB}people/alex.md"
TEXT = "# Demo\n\nOne.\n\nTwo.\n\nThree.\n\nFour.\n\nFive.\n"
TEMPLATE = Path(__file__).resolve().parents[3] / "templates" / "scripts" / "git-safe-commit.sh.tmpl"


def save(vault: Path, subject: str, files: dict[str, str | bytes | None]) -> str:
    for rel, content in files.items():
        path = vault / rel
        if content is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "-m", subject)
    return git(vault, "rev-parse", "HEAD").strip()


def move(vault: Path, old: str, new: str, text: str | None = None) -> str:
    content = (vault / old).read_text() if text is None else text
    return save(vault, "work: moved a note", {old: None, new: content})


def commit(vault: Path, message: str, rels: list[str]) -> str:
    git(vault, "add", "-A", "--", *rels)
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message, "--", *rels)
    return git(vault, "rev-parse", "HEAD").strip()


def snapshot(vault: Path) -> tuple[str, str, dict[str, bytes]]:
    files = {
        p.relative_to(vault).as_posix(): p.read_bytes()
        for p in vault.rglob("*")
        if p.is_file() and not {".git", ".scout-logs"} & set(p.relative_to(vault).parts)
    }
    return git(vault, "rev-parse", "HEAD"), git(vault, "status", "--porcelain", "-uno"), files


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    git(root, "init", "-q")
    save(
        root,
        "seed",
        {A: TEXT, B: "# Alex\n\nHello.\n", "action-items/x.md": "x\n", ".gitignore": ".scout-logs/\n.scout-cache/\n"},
    )
    monkeypatch.setenv("SCOUT_DATA_DIR", str(root))
    monkeypatch.setattr(da, "_default_commit", commit)
    return root


def undo(vault: Path, *shas: str, notes: tuple[str, ...] = ()) -> ku.Undo:
    return ku.undo(vault, shas, notes, env={})


def why(result: ku.Undo) -> dict[str, str]:
    return dict(result.refused)


# ----- one save ----------------------------------------------------------------------------------


def test_a_save_is_undone_in_one_commit_and_later_edits_stay(vault: Path) -> None:
    sha = save(
        vault, "dreaming [21:04]: tidied", {A: TEXT.replace("One", "1"), B: "# Alex\n", "action-items/x.md": "y\n"}
    )
    save(vault, "work: more", {A: TEXT.replace("One", "1").replace("Five", "5")})
    before = git(vault, "rev-parse", "HEAD").strip()

    out = undo(vault, sha)

    assert (vault / A).read_text() == TEXT.replace("Five", "5")
    assert (vault / B).read_text() == "# Alex\n\nHello.\n"
    assert (vault / "action-items/x.md").read_text() == "y\n"  # not a note: it stays
    assert out.other_files == 1
    assert [(f.path, f.action) for f in out.files] == [(B, "edited"), (A, "edited")]
    assert git(vault, "rev-parse", "HEAD^").strip() == before
    assert git(vault, "status", "--porcelain") == ""
    subject = git(vault, "log", "-1", "--format=%s").strip()
    assert subject == f"undo: took back changes to 2 notes (save {sha[:7]})"


def test_the_undo_can_itself_be_undone(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: TEXT.replace("One", "1")})
    first = undo(vault, sha)
    assert first.commit is not None
    undo(vault, first.commit)
    assert (vault / A).read_text() == TEXT.replace("One", "1")


def test_one_notes_change_alone(vault: Path) -> None:
    sha = save(vault, "work: both", {A: "a\n", B: "b\n"})
    out = undo(vault, sha, notes=(A,))
    assert [f.path for f in out.files] == [A]
    assert (vault / A).read_text() == TEXT
    assert (vault / B).read_text() == "b\n"


def test_added_deleted_and_binary_files(vault: Path) -> None:
    new, picture = f"{KB}topics/new/new.md", f"{KB}topics/p.png"
    save(vault, "seed 2", {picture: b"\0old"})
    sha = save(vault, "work: files", {new: "new\n", B: None, picture: b"\0new"})
    out = undo(vault, sha)
    assert {f.path: f.action for f in out.files} == {new: "removed", B: "restored", picture: "edited"}
    assert not (vault / new).parent.exists()
    assert (vault / B).read_text() == "# Alex\n\nHello.\n"
    assert (vault / picture).read_bytes() == b"\0old"
    assert next(f for f in out.files if f.path == picture).diff is None


@pytest.mark.parametrize("named", ["old", "new"])
def test_a_moved_note_goes_back_with_its_later_edits(vault: Path, named: str) -> None:
    moved = f"{KB}archive/demo.md"
    sha = move(vault, A, moved)
    save(vault, "work: later", {moved: TEXT.replace("Five", "5")})
    out = undo(vault, sha, notes=(A if named == "old" else moved,))
    assert [(f.path, f.old_path, f.action) for f in out.files] == [(A, moved, "moved")]
    assert (vault / A).read_text() == TEXT.replace("Five", "5")
    assert not (vault / moved).exists()


def test_the_diff_says_when_only_the_last_line_break_changed(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: TEXT.removesuffix("\n")})
    [row] = undo(vault, sha).files
    assert row.diff is not None
    assert row.diff.endswith("-Five.\n\\ No newline at end of file\n+Five.")


# ----- several saves -----------------------------------------------------------------------------


def test_saves_that_rewrote_the_same_line_are_undone_as_one(vault: Path) -> None:
    one = save(vault, "work: 1", {A: TEXT.replace("One", "1")})
    two = save(vault, "work: 2", {A: TEXT.replace("One", "uno")})
    out = undo(vault, one, two)  # in any order
    assert out.commits == [two, one]
    assert (vault / A).read_text() == TEXT


def test_an_edit_between_two_saves_stays(vault: Path) -> None:
    one = save(vault, "work: 1", {A: TEXT.replace("One", "1")})
    save(vault, "app: mine", {A: TEXT.replace("One", "1").replace("Three", "3")})
    two = save(vault, "work: 2", {A: TEXT.replace("One", "1").replace("Three", "3").replace("Five", "5")})
    undo(vault, one, two)
    assert (vault / A).read_text() == TEXT.replace("Three", "3")


def test_a_note_edited_then_moved_then_edited(vault: Path) -> None:
    moved = f"{KB}archive/demo.md"
    one = save(vault, "work: 1", {A: TEXT.replace("One", "1")})
    two = move(vault, A, moved)
    three = save(vault, "work: 3", {moved: TEXT.replace("One", "1").replace("Two", "2")})
    out = undo(vault, one, two, three, notes=(moved,))
    assert [(f.path, f.old_path) for f in out.files] == [(A, moved)]
    assert (vault / A).read_text() == TEXT


def test_a_note_made_and_removed_again_needs_nothing(vault: Path) -> None:
    new = f"{KB}new.md"
    one, two = save(vault, "work: 1", {new: "n\n"}), save(vault, "work: 2", {new: None})
    before = snapshot(vault)
    out = undo(vault, one, two)
    assert (out.files, out.refused, out.commit) == ([], [], None)
    assert snapshot(vault) == before


def test_a_note_moved_and_then_deleted_comes_back_where_it_was(vault: Path) -> None:
    moved = f"{KB}archive/demo.md"
    one = move(vault, A, moved)
    two = save(vault, "work: 2", {moved: None})
    undo(vault, one, two)
    assert (vault / A).read_text() == TEXT
    assert not (vault / moved).exists()


def test_a_path_used_again_after_a_move(vault: Path) -> None:
    """B is deleted, then A moves to B's path: both come back."""
    one = save(vault, "work: 1", {B: None})
    two = move(vault, A, B)
    undo(vault, one, two)
    assert (vault / A).read_text() == TEXT
    assert (vault / B).read_text() == "# Alex\n\nHello.\n"


# ----- refusals ----------------------------------------------------------------------------------


def test_an_overlap_refuses_the_whole_call_and_names_the_note(vault: Path) -> None:
    sha = save(vault, "work: both", {A: TEXT.replace("One", "1"), B: "b\n"})
    save(vault, "app: mine", {A: TEXT.replace("One", "my own words")})
    before = snapshot(vault)
    out = undo(vault, sha)
    assert why(out) == {A: "edited-since"}
    assert [f.path for f in out.files] == [B]
    assert out.commit is None
    assert snapshot(vault) == before
    assert undo(vault, sha, notes=(B,)).undone  # the rest can still be undone


def test_an_edit_not_saved_yet_refuses(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: TEXT.replace("One", "1")})
    (vault / A).write_text(TEXT.replace("One", "1") + "draft\n")
    assert why(undo(vault, sha)) == {A: "unsaved-edits"}
    assert (vault / A).read_text().endswith("draft\n")


def test_a_deleted_note_made_again_and_an_added_one_edited(vault: Path) -> None:
    new = f"{KB}new.md"
    sha = save(vault, "work: files", {new: "new\n", B: None})
    save(vault, "app: mine", {new: "new\nmine\n", B: "another\n"})
    assert why(undo(vault, sha)) == {new: "edited-since", B: "edited-since"}


def test_it_never_opens_a_note_up(vault: Path) -> None:
    private = f"---\nvisibility: private\n---\n{TEXT}"
    marked = save(vault, "work: private", {A: private})
    out = undo(vault, marked)
    assert (why(out), out.files) == ({A: "would-open-up"}, [])
    opened = save(vault, "work: open", {A: TEXT})
    assert undo(vault, opened).undone  # the other way is fine
    assert (vault / A).read_text() == private


def test_moving_a_note_out_of_a_private_folder_is_refused(vault: Path) -> None:
    sha = move(vault, A, f"{KB}personal/demo.md")
    assert set(why(undo(vault, sha)).values()) == {"would-open-up"}


def test_a_file_moved_in_from_outside_the_knowledge_base(vault: Path) -> None:
    save(vault, "seed 2", {"scripts/tool.md": TEXT + "tool\n"})
    sha = move(vault, "scripts/tool.md", f"{KB}tool.md")
    assert why(undo(vault, sha)) == {f"{KB}tool.md": "moved-across"}


def test_a_link_is_refused(vault: Path) -> None:
    (vault / f"{KB}link.md").symlink_to("projects/demo.md")
    sha = save(vault, "work: link", {})
    assert why(undo(vault, sha)) == {f"{KB}link.md": "not-a-plain-file"}


def test_a_folder_swapped_for_a_link_is_never_written_through(vault: Path, tmp_path: Path) -> None:
    sha = save(vault, "work: edit", {A: TEXT.replace("One", "1")})
    outside = tmp_path / "outside"
    shutil.move(vault / f"{KB}projects", outside)
    (vault / f"{KB}projects").symlink_to(outside)
    assert undo(vault, sha).commit is None
    assert (outside / "demo.md").read_text() == TEXT.replace("One", "1")


def test_an_older_save_of_a_refused_note_isnt_tried(vault: Path) -> None:
    one = save(vault, "work: 1", {A: TEXT.replace("One", "1")})
    save(vault, "app: mine", {A: TEXT.replace("One", "1").replace("Three", "mine")})
    two = save(vault, "work: 2", {A: TEXT.replace("One", "1").replace("Three", "3")})
    save(vault, "app: mine again", {A: TEXT.replace("One", "1").replace("Three", "mine again")})
    out = undo(vault, one, two)
    assert (out.refused, out.files) == ([(A, "edited-since")], [])


def test_saves_that_cancel_out_leave_the_note_as_it_is(vault: Path) -> None:
    one = save(vault, "work: 1", {A: TEXT.replace("One", "1")})
    two = save(vault, "work: 2", {A: TEXT})
    save(vault, "app: later", {A: TEXT.replace("Five", "5")})
    out = undo(vault, one, two)
    assert (out.already, out.files, out.commit) == ([A], [], None)


def test_text_that_isnt_utf8_is_undone_without_a_diff(vault: Path) -> None:
    sha = save(vault, "work: latin", {A: b"caf\xe9\n"})
    out = undo(vault, sha)
    assert [(f.action, f.diff) for f in out.files] == [("edited", None)]
    assert (vault / A).read_text() == TEXT


@pytest.mark.parametrize(
    ("before", "after", "opens"),
    [
        ({"local_only": True}, {}, True),
        ({"unaccepted": True}, {}, True),
        ({}, {"local_only": True}, False),
        ({"delegate_scope": ("a",)}, {"delegate_scope": ("a", "b")}, True),
        ({"delegate_scope": ("a",)}, {}, True),
        ({"delegate_scope": ("a", "b")}, {"delegate_scope": ("a",)}, False),
    ],
)
def test_every_limit_on_who_reads_a_note_counts(
    vault: Path, before: dict[str, Any], after: dict[str, Any], opens: bool
) -> None:
    plain = classify(A, TEXT, load_policy(vault))
    assert ku._opens(replace(plain, **before), replace(plain, **after)) is opens


def test_what_was_undone_already_is_only_said(vault: Path) -> None:
    one = save(vault, "work: 1", {A: TEXT.replace("One", "1"), B: "b\n"})
    two = save(vault, "work: 2", {A: TEXT.replace("One", "uno")})
    undo(vault, one, two, notes=(A,))
    save(vault, "app: later", {A: TEXT.replace("Five", "5")})
    out = undo(vault, one, two)
    assert out.already == [A]
    assert [f.path for f in out.files] == [B]
    assert (vault / A).read_text() == TEXT.replace("Five", "5")


@pytest.mark.parametrize("bad", ["HEAD", "main", "deadbeef", "--all", "HEAD~1..HEAD", ""])
def test_a_save_is_named_by_its_id_only(vault: Path, bad: str) -> None:
    with pytest.raises(RepoSyncError) as e:
        undo(vault, bad)
    assert e.value.code == "bad_arguments"


def test_other_bad_arguments(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: "a\n"})
    for notes in ((B,), ("action-items/x.md",), (f"{KB}../SKILL.md",), ("/etc/passwd",)):
        with pytest.raises(RepoSyncError) as e:
            undo(vault, sha, notes=notes)
        assert e.value.code == "bad_arguments"
    git(vault, "checkout", "-q", "-b", "other", "HEAD^")
    with pytest.raises(RepoSyncError, match="isn't in the history"):
        undo(vault, sha)


def test_no_save_too_many_and_a_folder_inside_the_vault(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: "a\n"})
    for shas in ((), (sha,) * (ku.MAX_COMMITS + 1)):
        with pytest.raises(RepoSyncError) as e:
            ku.preview(vault, shas)
        assert e.value.code == "bad_arguments"
    with pytest.raises(RepoSyncError, match="top folder") as e:
        ku.preview(vault / KB, [sha])
    assert e.value.code == "git_unreadable"


def test_the_first_save_is_refused(vault: Path) -> None:
    root = git(vault, "rev-list", "--max-parents=0", "HEAD").strip()
    with pytest.raises(RepoSyncError) as e:
        undo(vault, root)
    assert e.value.code == "first_save"


@pytest.mark.parametrize("env", [{"SCOUT_MODE": "dreaming"}, {"SCOUT_READER": "autonomous"}, {"SCOUT_READER": ""}])
def test_only_the_owner(vault: Path, env: dict[str, str]) -> None:
    sha = save(vault, "work: edit", {A: "a\n"})
    with pytest.raises(RepoSyncError) as e:
        ku.undo(vault, [sha], env=env)
    assert e.value.code == "headless_refused"
    assert (vault / A).read_text() == "a\n"


def test_a_delegate_checkout_may_not_run_it() -> None:
    assert delegate_write_refusal(["kb", "undo", "abc1234"], {"SCOUT_READER": "delegate:duet"})


def test_not_while_a_run_is_live(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: "a\n"})
    with da._session(vault), pytest.raises(RepoSyncError) as e:
        undo(vault, sha)
    assert e.value.code == "busy"
    assert not ku.preview(vault, [sha]).refused  # looking is fine


def test_not_in_the_middle_of_a_merge(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: "a\n"})
    (vault / ".git/MERGE_HEAD").write_text(sha + "\n")
    with pytest.raises(RepoSyncError) as e:
        undo(vault, sha)
    assert e.value.code == "git_busy"


# ----- merges ------------------------------------------------------------------------------------


def merged(vault: Path, side: dict[str, str | bytes | None]) -> tuple[str, str]:
    """A save on a side branch, and the merge that brought it in after a save on the main one."""
    main = git(vault, "symbolic-ref", "--short", "HEAD").strip()
    git(vault, "checkout", "-q", "-b", "side")
    one = save(vault, "work: on the side", side)
    git(vault, "checkout", "-q", main)
    save(vault, "work: on main", {f"{KB}topics/main.md": "main\n"})
    git(vault, "-c", "commit.gpgsign=false", "merge", "-q", "--no-ff", "-m", "work: merged", "side")
    return one, git(vault, "rev-parse", "HEAD").strip()


def test_a_merge_among_the_saves_is_left_out(vault: Path) -> None:
    one, merge = merged(vault, {A: TEXT.replace("One", "1"), B: "b\n"})
    later = save(vault, "work: later", {A: TEXT.replace("One", "1").replace("Five", "5")})
    out = undo(vault, later, merge, one, notes=(A,))
    assert (out.undone, out.refused) == (True, [])
    assert (vault / A).read_text() == TEXT
    assert (vault / B).read_text() == "b\n"


def test_a_note_only_a_merge_changed_is_refused_by_name_and_the_rest_can_go(vault: Path) -> None:
    _, merge = merged(vault, {B: "b\n", "action-items/x.md": "y\n"})
    later = save(vault, "work: later", {A: TEXT.replace("One", "1")})
    before = snapshot(vault)
    out = undo(vault, later, merge, notes=(A, B))
    assert why(out) == {B: "merged-in"}
    assert [f.path for f in out.files] == [A]
    assert (out.undone, snapshot(vault)) == (False, before)
    assert why(undo(vault, merge)) == {B: "merged-in"}
    assert undo(vault, later, merge, notes=(A,)).undone
    assert ((vault / A).read_text(), (vault / B).read_text()) == (TEXT, "b\n")


# ----- when the commit fails ---------------------------------------------------------------------


def test_everything_is_put_back_when_no_commit_lands(vault: Path) -> None:
    new = f"{KB}topics/new/new.md"
    sha = save(vault, "work: files", {new: "new\n", B: None, A: "a\n"})
    before = snapshot(vault)
    bits = (vault / A).stat().st_mode

    def fails(root: Path, _message: str, rels: list[str]) -> str:
        assert not (root / new).exists()
        git(root, "add", "-A", "--", *rels)
        raise RepoSyncError("commit_failed", "a hook said no")

    with pytest.raises(RepoSyncError) as e:
        ku.undo(vault, [sha], env={}, commit=fails)
    assert e.value.code == "commit_failed"
    assert "a hook said no" in e.value.message
    assert snapshot(vault) == before
    assert (vault / A).stat().st_mode == bits


def test_an_edit_made_while_the_commit_failed_is_kept(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: "a\n"})

    def fails(root: Path, _message: str, _rels: list[str]) -> str:
        (root / A).write_text("typed just now\n")
        raise RepoSyncError("commit_failed", "no")

    with pytest.raises(RepoSyncError) as e:
        ku.undo(vault, [sha], env={}, commit=fails)
    assert e.value.code == "commit_unclear"
    assert (vault / A).read_text() == "typed just now\n"


def test_an_edit_made_just_before_the_write_is_kept(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = save(vault, "work: edit", {A: "a\n"})
    real = ku.preview

    def slow(*args: object, **kwargs: object) -> ku.Undo:
        out = real(*args, **kwargs)  # type: ignore[arg-type]
        (vault / A).write_text("typed just now\n")
        return out

    monkeypatch.setattr(ku, "preview", slow)
    with pytest.raises(RepoSyncError) as e:
        undo(vault, sha)
    assert e.value.code == "note_changed"
    assert (vault / A).read_text() == "typed just now\n"


def test_a_commit_that_landed_before_it_failed_is_kept(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: "a\n"})

    def lands_then_fails(root: Path, message: str, rels: list[str]) -> str:
        commit(root, message, rels)
        raise RepoSyncError("commit_failed", "timed out")

    with pytest.raises(RepoSyncError, match="timed out") as e:
        ku.undo(vault, [sha], env={}, commit=lands_then_fails)
    assert e.value.code == "commit_unclear"
    assert (vault / A).read_text() == TEXT
    assert git(vault, "status", "--porcelain") == ""


def test_a_note_that_cant_be_written(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = save(vault, "work: edit", {A: "a\n"})
    before = snapshot(vault)

    def full(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(actions, "_write", full)
    with pytest.raises(RepoSyncError, match="disk full") as e:
        undo(vault, sha)
    assert e.value.code == "write_failed"
    assert snapshot(vault) == before


# ----- when git can't answer ---------------------------------------------------------------------


@pytest.mark.parametrize("silent", ["--topo-order", "--min-parents=2", "diff-tree", "status"])
def test_nothing_is_written_when_git_cant_answer(vault: Path, monkeypatch: pytest.MonkeyPatch, silent: str) -> None:
    one, merge = merged(vault, {A: "a\n"})
    before = snapshot(vault)

    def quiet(real: Callable[..., Any]) -> Callable[..., Any]:
        return lambda root, *args, **kw: None if silent in args else real(root, *args, **kw)

    monkeypatch.setattr(actions, "_git", quiet(actions._git))
    monkeypatch.setattr(actions, "_git_bytes", quiet(actions._git_bytes))
    with pytest.raises(RepoSyncError) as e:
        undo(vault, merge, one)
    assert e.value.code == "git_unreadable"
    assert snapshot(vault) == before


def test_a_save_git_cant_read(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = save(vault, "work: edit", {A: "a\n"})
    with monkeypatch.context() as m:
        m.setattr(actions, "_sides", lambda *_a: None)
        assert why(undo(vault, sha)) == {A: "unreadable"}
    monkeypatch.setattr(actions, "name_status", lambda *_a: None)
    with pytest.raises(RepoSyncError, match="can't be read") as e:
        undo(vault, sha)
    assert e.value.code == "git_unreadable"
    assert (vault / A).read_text() == "a\n"


# ----- the command -------------------------------------------------------------------------------


def cli(vault: Path, *args: str) -> tuple[int, str, str]:
    res = CliRunner().invoke(app, ["kb", "undo", *args, "--repo", str(vault)])
    return res.exit_code, res.stdout, res.stderr


def test_the_command_previews_then_undoes(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: TEXT.replace("One", "1")})
    before = snapshot(vault)
    code, out, _ = cli(vault, sha[:10], "--dry-run")
    assert code == 0
    assert "-1.\n+One.\n" in out
    assert ku.SAVED_ALONG in out
    code, _, err = cli(vault, sha, "--json")
    assert (code, snapshot(vault)) == (1, before)
    assert "--yes" in err
    code, out, _ = cli(vault, sha, "--yes", "--json")
    doc = json.loads(out)
    assert (code, doc["undone"], doc["commits"]) == (0, True, [sha])
    assert (vault / A).read_text() == TEXT
    code, out, _ = cli(vault, sha, "--yes")
    assert (code, "Nothing to undo." in out) == (0, True)


def test_the_command_asks_before_it_undoes(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sha = save(vault, "work: edit", {A: "".join(f"{n}\n" for n in range(ku.MAX_DIFF_LINES + 1))})
    monkeypatch.setattr("scout.cli._interactive", lambda: True)
    before = snapshot(vault)
    res = CliRunner().invoke(app, ["kb", "undo", sha, "--repo", str(vault)], input="n\n")
    assert (res.exit_code, snapshot(vault)) == (1, before)
    assert "Nothing was written." in res.stdout
    assert "the rest of this note's changes isn't shown" in res.stdout
    res = CliRunner().invoke(app, ["kb", "undo", sha, "--repo", str(vault)], input="y\n")
    assert res.exit_code == 0
    assert (vault / A).read_text() == TEXT


def test_the_command_says_why_not(vault: Path) -> None:
    sha = save(vault, "work: edit", {A: TEXT.replace("One", "1")})
    save(vault, "app: mine", {A: TEXT.replace("One", "mine")})
    code, out, err = cli(vault, sha, "--yes")
    assert code == 1
    assert f"{A}: can't be undone. The same lines were edited again" in out
    assert "Nothing was written." in err
    code, out, _ = cli(vault, sha, "--yes", "--json")
    assert (code, json.loads(out)["refused"][0]["reason"]) == (1, "edited-since")
    code, out, _ = cli(vault, "nope", "--json")
    assert (code, json.loads(out)["error"]) == (2, "bad_arguments")


def with_script(vault: Path) -> None:
    script = vault / "scripts/git-safe-commit.sh"
    script.parent.mkdir()
    text = TEMPLATE.read_text().replace("{{SCOUT_DIR}}", str(vault))
    script.write_text(text.replace("{{USER_EMAIL}}", "alex@example.com").replace("{{INSTANCE_NAME}}", "Scout"))
    script.chmod(0o755)
    git(vault, "config", "user.name", "Alex")
    git(vault, "config", "user.email", "alex@example.com")
    git(vault, "config", "commit.gpgsign", "false")


def test_through_the_vaults_own_commit_script(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    with_script(vault)
    moved, new = f"{KB}archive/demo.md", f"{KB}topics/new/new.md"
    one = save(vault, "work: files", {new: "new\n", B: None})
    two = move(vault, A, moved)
    out = undo(vault, one, two)
    assert out.commit is not None
    assert git(vault, "status", "--porcelain") == ""
    assert (vault / A).read_text() == TEXT
    assert (vault / B).exists() and not (vault / new).exists()


def test_the_commit_lands_in_the_vault_it_was_asked_for(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--repo`` names one vault while SCOUT_DATA_DIR names another, with a half-typed copy of the same note."""
    monkeypatch.undo()
    with_script(vault)
    sha = save(vault, "work: edit", {A: TEXT.replace("One", "1")})
    other = tmp_path / "other"
    shutil.copytree(vault, other)
    (other / A).write_text("half-typed\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(other))
    before = snapshot(other)

    code, _, err = cli(vault, sha, "--yes")

    assert (code, err) == (0, "")
    assert (vault / A).read_text() == TEXT
    assert git(vault, "status", "--porcelain") == ""
    assert snapshot(other) == before
