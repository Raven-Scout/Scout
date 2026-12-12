"""An agent's note edit (#550 V4b2, ``kind: note_edit``): proposed, reviewed by the owner, accepted, reverted.

Built on the apply tests' fixture: the anonymised privacy vault with a real mirror for ``grok-personal``. A
project note is committed before the link, so the mirror shows it; one of its lines names a private note,
which the mirror redacts.
"""

# ruff: noqa: F811 - pytest fixtures imported from the apply tests
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import delegate_apply as da
from scout import delegate_proposals as dp
from scout import delegate_review as dr
from scout.cli import app
from scout.repo_sync import RepoSyncError

from .privacy_vault_helpers import git
from .test_delegate_apply import DAILY, TASKS, _commits, _take  # noqa: F401 - fixtures
from .test_delegate_mirror import _bare, _commit, _link, vault  # noqa: F401 - the fixture

D = "grok-personal"
NOTE = "knowledge-base/projects/widget/widget.md"
NOTE_TEXT = (
    "---\ntitle: Widget\nvisibility: normal\n---\n\n# Widget\n\n"
    "Status: the prototype ships in March.\n"
    "Owner: the hardware team.\n"
    "Notes: see [[task-renew-permit]] for the permit.\n"
)
runner = CliRunner()


@pytest.fixture
def noted(vault: Path, tmp_path: Path) -> Path:
    _commit(vault, DAILY, TASKS, "daily")
    _commit(vault, NOTE, NOTE_TEXT, "note")
    _link(vault, D, _bare(tmp_path, "grok"))
    return vault


def _edit(v: Path, *edits: tuple[str, str], path: str = NOTE, **extra: str) -> str:
    return _take(v, "note_edit", {"path": path, "edits": [{"old": o, "new": n} for o, n in edits], **extra}).id


def _note(v: Path) -> str:
    return (v / NOTE).read_text(encoding="utf-8")


# ----- parsing ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "knowledge-base/projects/widget/widget.md",
        "knowledge-base/people/Ana (old).md",
        "knowledge-base/a.md",
    ],
)
def test_a_note_path_is_taken(path: str) -> None:
    p = dp.make(D, "note_edit", {"path": path, "edits": [{"old": "a", "new": "b"}]})
    assert p.body["path"] == path


@pytest.mark.parametrize(
    "path",
    [
        "notes/a.md",
        "knowledge-base/../x.md",
        "knowledge-base/a.txt",
        "knowledge-base/.hidden/a.md",
        "knowledge-base/from-agents/grok-personal/x.md",
        "knowledge-base/From-Agents/x.md",
        "knowledge-base/x .md",
        "/knowledge-base/a.md",
        "knowledge-base/a\u200b.md",
    ],
)
def test_a_note_path_outside_the_knowledge_base_or_odd_is_refused(path: str) -> None:
    with pytest.raises(dp.ProposalError):
        dp.make(D, "note_edit", {"path": path, "edits": [{"old": "a", "new": "b"}]})


@pytest.mark.parametrize(
    "edits",
    [
        [],
        [{"old": "", "new": "b"}],
        [{"old": "same", "new": "same"}],
        [{"old": "a", "new": "b", "extra": "c"}],
        [{"old": "a"}],
        [{"old": "a", "new": "see [[another-note]]"}],
        [{"old": "a", "new": "- [ ] a new task"}],
        [{"old": "a", "new": "x" * (dp.NEW_LIMIT + 1)}],
        [{"old": "a", "new": "b"}] * (dp.MAX_EDITS + 1),
        "not a list",
    ],
)
def test_bad_edits_are_refused(edits: object) -> None:
    with pytest.raises(dp.ProposalError):
        dp.make(D, "note_edit", {"path": NOTE, "edits": edits})


def test_a_note_edit_is_never_applied_by_inbox_apply(noted: Path) -> None:
    ulid = _edit(noted, ("ships in March", "ships in April"))
    r = da.apply(noted, D)
    assert ulid not in r.outcomes or r.outcomes[ulid] not in ("applied",)
    assert r.waiting == 1
    assert _note(noted) == NOTE_TEXT


# ----- review, accept, reject, revert --------------------------------------------------------------


def test_review_shows_the_edit_in_full(noted: Path) -> None:
    ulid = _edit(noted, ("ships in March", "ships in April"), reason="The date moved")
    (item,) = dr.review(noted)
    assert item.ulid == ulid and item.kind == "note_edit" and item.status == "waiting"
    assert item.about == NOTE and item.source == "The date moved"
    assert item.text == "@@ edit 1 of 1\n- ships in March\n+ ships in April"


def test_an_accepted_edit_changes_the_note_in_one_commit_and_reverts(noted: Path) -> None:
    v = noted
    ulid = _edit(v, ("ships in March", "ships in April"), ("Owner: the hardware team.\n", ""))
    decision = dr.accept(v, ulid, confirm=ulid)
    assert decision.outcome == "accepted" and decision.note == NOTE
    assert _note(v) == NOTE_TEXT.replace("March", "April").replace("Owner: the hardware team.\n", "")
    assert git(v, "log", "-1", "--format=%s").strip().startswith(f"inbox: note edit to {NOTE} from delegate-{D}")
    assert git(v, "status", "--porcelain", "--", NOTE).strip() == ""
    assert dr.review(v) == []
    assert da.revert(v, ulid) == D
    assert _note(v) == NOTE_TEXT


def test_revert_leaves_a_note_edited_since_alone(noted: Path) -> None:
    v = noted
    ulid = _edit(v, ("ships in March", "ships in April"))
    dr.accept(v, ulid, confirm=ulid)
    _commit(v, NOTE, _note(v) + "More.\n", "owner edit")
    with pytest.raises(RepoSyncError) as e:
        da.revert(v, ulid)
    assert e.value.code == "revert_conflict"


def test_reject_records_it_and_writes_nothing(noted: Path) -> None:
    ulid = _edit(noted, ("ships in March", "ships in April"))
    assert dr.reject(noted, ulid).outcome == "rejected"
    assert _note(noted) == NOTE_TEXT and dr.review(noted) == []


@pytest.mark.parametrize(
    ("edits", "why"),
    [
        ((("ships in June", "x"),), "mirror"),  # never in the note
        ((("the", "a"),), "exactly once"),  # in the note more than once
        ((("[[task-renew-permit]]", "the permit page"),), "mirror"),  # the redacted line: the agent never saw it
        ((("ships in March", "a"), ("in March.\nOwner", "b")), "overlap"),
    ],
)
def test_an_edit_the_delegate_couldnt_have_made_is_refused(noted: Path, edits: tuple, why: str) -> None:
    ulid = _edit(noted, *edits)
    with pytest.raises(RepoSyncError) as e:
        dr.accept(noted, ulid, confirm=ulid)
    assert e.value.code == "note_edit_refused"
    assert _note(noted) == NOTE_TEXT


def test_a_frontmatter_edit_is_refused(noted: Path) -> None:
    ulid = _edit(noted, ("visibility: normal", "visibility: private"))
    with pytest.raises(RepoSyncError) as e:
        dr.accept(noted, ulid, confirm=ulid)
    assert e.value.code == "note_edit_refused" and "frontmatter" in e.value.message
    assert _note(noted) == NOTE_TEXT


def test_a_note_the_delegate_cant_see_any_more_is_refused(noted: Path) -> None:
    v = noted
    ulid = _edit(v, ("ships in March", "ships in April"))
    _commit(v, NOTE, NOTE_TEXT.replace("visibility: normal", "visibility: private"), "made private")
    with pytest.raises(RepoSyncError) as e:
        dr.accept(v, ulid, confirm=ulid)
    assert e.value.code == "note_edit_refused"


def test_uncommitted_changes_to_the_note_stop_it(noted: Path) -> None:
    v = noted
    ulid = _edit(v, ("ships in March", "ships in April"))
    (v / NOTE).write_text(NOTE_TEXT + "draft\n", encoding="utf-8")
    with pytest.raises(RepoSyncError) as e:
        dr.accept(v, ulid, confirm=ulid)
    assert e.value.code == "dirty"


# ----- the agent's command -------------------------------------------------------------------------


def test_propose_note_edit_needs_one_new_per_old() -> None:
    out = runner.invoke(app, ["inbox", "propose", "note-edit", "--path", NOTE, "--old", "a"])
    assert out.exit_code == 2
