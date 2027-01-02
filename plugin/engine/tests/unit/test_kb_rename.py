"""``scoutctl kb rename`` and ``kb merge``: every link follows, nothing is guessed, opened up or lost, and one undo
takes it all back."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.kb import rename as kr
from scout.kb import undo as ku
from scout.kb.name_uses import NameIndex, Names, in_code, links, mask_code, name_pattern, uses
from scout.kb.privacy import classify, decode_head, load_policy
from scout.kb.wikilinks import body_links
from scout.repo_sync import RepoSyncError

from .privacy_vault_helpers import git

KB = "knowledge-base/"
SAM, SAMMY, PLAN = f"{KB}people/sam-rivera.md", f"{KB}people/sammy-r.md", f"{KB}projects/demo/demo.md"
TODAY = "action-items/action-items-2026-10-01.md"
TEMPLATE = Path(__file__).resolve().parents[3] / "templates" / "scripts" / "git-safe-commit.sh.tmpl"

SAM_TEXT = """---
name: Sam Rivera
type: person
role: Engineer  # since May
aliases: [Sam]
relationships:
  - type: works_with
    target: Priya Shah
---

# Sam Rivera

## Role

Builds things.
"""
SAMMY_TEXT = """---
name: Sammy R.
type: person
role: Lead
email: sam@example.org
relationships:
  - {type: works_with, target: Priya Shah}
  - {type: manages, target: Alex Chen}
---

# Sammy R.

## Role

Leads the demo. See [the plan](../projects/demo/demo.md).
"""
PLAN_TEXT = """---
name: Demo
type: project
relationships:
  - type: worked_on_by
    target: "[[people/sam-rivera|Sam Rivera]]"
  - type: worked_on_by
    target: Sam Rivera
---

# Demo

[[sam-rivera]], [[Sam Rivera]], [[people/sam-rivera#Role|the engineer]],
[[Sam]] and [Sam](../../people/sam-rivera.md#role).

| Who | What |
|---|---|
| [[people/sam-rivera\\|Sam Rivera]] | `[[sam-rivera]]` |

Sam Rivera said so.
"""
SEED = {
    SAM: SAM_TEXT,
    PLAN: PLAN_TEXT,
    f"{KB}people/priya-shah.md": "---\nname: Priya Shah\ntype: person\n---\n\n# Priya Shah\n",
    f"{KB}people/alex-chen.md": "---\nname: Alex Chen\ntype: person\n---\n\n# Alex Chen\n",
    TODAY: "- [ ] Ask [[people/sam-rivera|Sam Rivera]]\n",
    ".gitignore": ".scout-logs/\n.scout-cache/\n",
}


def put(vault: Path, files: dict[str, str | None], subject: str = "work: seed") -> str:
    for rel, text in files.items():
        path = vault / rel
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "-m", subject)
    return git(vault, "rev-parse", "HEAD").strip()


def commit(vault: Path, message: str, rels: list[str]) -> str:
    git(vault, "add", "-A", "--", *rels)
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message, "--", *rels)
    return git(vault, "rev-parse", "HEAD").strip()


def files(vault: Path) -> dict[str, bytes]:
    skip = {".git", ".scout-logs", ".scout-cache"}
    return {
        p.relative_to(vault).as_posix(): p.read_bytes()
        for p in vault.rglob("*")
        if p.is_file() and not skip & set(p.relative_to(vault).parts)
    }


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    git(root, "init", "-q")
    put(root, SEED)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(root))
    for name in ("SCOUT_MODE", "SCOUT_READER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(kr, "_commit", commit)
    return root


def rename(vault: Path, note: str, name: str) -> kr.Change:
    return kr.apply(vault, lambda: kr.plan_rename(vault, note, name), env={})


def merge(vault: Path, note: str, into: str) -> kr.Change:
    return kr.apply(vault, lambda: kr.plan_merge(vault, note, into), env={})


def undo(vault: Path, change: kr.Change) -> ku.Undo:
    assert change.commit is not None
    return ku.undo(vault, [change.commit], env={}, commit=commit)


def text(vault: Path, rel: str) -> str:
    return (vault / rel).read_bytes().decode()


def props(vault: Path, rel: str) -> dict[str, Any]:
    return kr._properties(text(vault, rel))


def refused(vault: Path, code: str, *args: str, verb: str = "rename") -> kr.Refused:
    before = files(vault), git(vault, "rev-parse", "HEAD")
    with pytest.raises(kr.Refused) as e:
        (rename if verb == "rename" else merge)(vault, *args)
    assert e.value.code == code
    assert (files(vault), git(vault, "rev-parse", "HEAD")) == before
    return e.value


# ----- a rename ----------------------------------------------------------------------------------


def test_a_rename_changes_the_note_and_every_link_in_one_save(vault: Path) -> None:
    before = git(vault, "rev-parse", "HEAD").strip()
    out = rename(vault, "Sam Rivera", "Samuel O'Neil")
    new = f"{KB}people/samuel-o-neil.md"
    assert (out.old, out.new) == (SAM, new)
    assert not (vault / SAM).exists()
    fields = props(vault, new)
    assert fields["name"] == "Samuel O'Neil"
    assert fields["aliases"] == ["Sam", "Sam Rivera", "sam-rivera"]
    assert "\n# Samuel O'Neil\n" in text(vault, new)
    assert "role: Engineer  # since May\n" in text(vault, new)
    plan = text(vault, PLAN)
    assert (
        "[[samuel-o-neil]], [[Samuel O'Neil]], [[people/samuel-o-neil#Role|the engineer]],\n[[Sam]] and "
        "[Sam](../../people/samuel-o-neil.md#role)."
    ) in plan
    assert "| [[people/samuel-o-neil\\|Samuel O'Neil]] | `[[sam-rivera]]` |" in plan
    assert [r["target"] for r in props(vault, PLAN)["relationships"]] == [
        "[[people/samuel-o-neil|Samuel O'Neil]]",
        "Samuel O'Neil",
    ]
    assert text(vault, TODAY) == "- [ ] Ask [[people/samuel-o-neil|Samuel O'Neil]]\n"
    assert out.mentions == [(PLAN, 1)]  # "Sam Rivera said so."
    assert git(vault, "rev-parse", "HEAD^").strip() == before
    assert git(vault, "status", "--porcelain") == ""
    message = git(vault, "log", "-1", "--format=%B")
    assert "Sam" not in message and "Scout-Notes: rename" in message


def test_one_undo_takes_a_rename_back_links_outside_the_knowledge_base_too(vault: Path) -> None:
    before = files(vault)
    change = rename(vault, "Sam Rivera", "Sam Rivers")
    after = files(vault)
    out = undo(vault, change)
    assert out.undone and not out.refused
    assert files(vault) == before
    assert out.commit is not None
    assert ku.undo(vault, [out.commit], env={}, commit=commit).undone  # and the undo can be undone
    assert files(vault) == after


def test_an_undo_keeps_what_was_written_since(vault: Path) -> None:
    day = "- [ ] Ask [[Sam Rivera]]\n- [ ] One\n- [ ] Two\n"
    put(vault, {TODAY: day})
    out = rename(vault, "Sam Rivera", "Sam Rivers")
    put(vault, {TODAY: text(vault, TODAY) + "- [ ] Three\n"})
    assert undo(vault, out).undone
    assert text(vault, TODAY) == day + "- [ ] Three\n"


def test_an_undo_takes_a_short_note_back_with_what_was_written_since(vault: Path) -> None:
    """In a short note the name is most of the text, so git doesn't see a rename: it lists one note gone, one new."""
    from scout.changes.actions import name_status
    from scout.kb.undone import undone

    priya, shaw = f"{KB}people/priya-shah.md", f"{KB}people/priya-shaw.md"
    short = SEED[priya] + "\nLikes tea.\n"
    put(vault, {priya: short})
    out = rename(vault, "Priya Shah", "Priya Shaw")
    assert {status for status, _ in name_status(vault, out.commit or "") or []} >= {"A", "D"}  # what this test is about
    put(vault, {shaw: text(vault, shaw) + "\n## Role\n\nLeads the demo.\n"}, "scout: briefing")
    back = undo(vault, out)
    assert back.undone and not back.refused
    assert not (vault / shaw).exists()
    assert text(vault, priya) == short + "\n## Role\n\nLeads the demo.\n"
    assert [(row.change, row.path, row.moved_to) for row in undone(vault, "owner")] == [("moved", priya, shaw)]
    assert ku.undo(vault, [back.commit or ""], env={}, commit=commit).undone  # and the undo can be undone
    assert text(vault, shaw).endswith("Leads the demo.\n") and not (vault / priya).exists()


def test_a_new_note_renamed_or_merged_since_isnt_called_undone(vault: Path) -> None:
    """What the save wrote is still in the vault under another name, so "already as it was before" would be wrong."""
    mia = f"{KB}people/mia-stone.md"
    note = "---\nname: Mia Stone\ntype: person\n---\n# Mia Stone\n\nWrong fact.\n"

    def after(*changes: Callable[[], object]) -> ku.Undo:
        added = put(vault, {mia: note}, "scout: briefing")
        for change in changes:
            change()
        before = files(vault)
        out = ku.undo(vault, [added], env={}, commit=commit)
        assert files(vault) == before and not out.undone
        return out

    still = ([], [(mia, "edited-since")])
    gone = ([mia], [])
    alex, sam = f"{KB}people/mia-berg.md", f"{KB}people/sam-rivera.md"

    out = after(lambda: rename(vault, "Mia Stone", "Mia Berg"))
    assert (out.already, out.refused) == still
    put(vault, {alex: None})  # and removed under its new name
    out = ku.undo(vault, out.commits, env={}, commit=commit)
    assert (out.already, out.refused) == gone

    out = after(lambda: merge(vault, "Mia Stone", "sam-rivera"))
    assert (out.already, out.refused) == still
    put(vault, {sam: text(vault, sam).split("## Mia Stone")[0]})  # and its lines taken out by hand
    out = ku.undo(vault, out.commits, env={}, commit=commit)
    assert (out.already, out.refused) == gone

    moved = f"{KB}archive/mia-stone.md"
    out = after(lambda: put(vault, {mia: None, moved: note}))  # moved without `kb rename`
    assert (out.already, out.refused) == still

    put(vault, {moved: None})
    out = after(lambda: put(vault, {mia: None}))
    assert (out.already, out.refused) == gone


@pytest.mark.parametrize("how", ["merge", "delete"])
@pytest.mark.parametrize("then", ["rename", "merge"])
def test_undoing_a_removal_twice_brings_no_second_copy(vault: Path, how: str, then: str) -> None:
    mia, alex = f"{KB}people/mia-stone.md", f"{KB}people/priya-shah.md"
    put(vault, {mia: "---\nname: Mia Stone\ntype: person\n---\n# Mia Stone\n\nLikes tea.\n"})
    gone = merge(vault, "Mia Stone", "sam-rivera").commit if how == "merge" else put(vault, {mia: None})
    assert ku.undo(vault, [gone or ""], env={}, commit=commit).undone and (vault / mia).exists()
    if then == "rename":
        rename(vault, "Mia Stone", "Mia Berg")
    else:
        merge(vault, "Mia Stone", alex)
    before = files(vault)
    out = ku.undo(vault, [gone or ""], env={}, commit=commit)
    assert (mia, "edited-since") in out.refused and not out.undone and files(vault) == before


@pytest.mark.parametrize("alike", [True, False])
@pytest.mark.parametrize("how", ["merge", "delete"])
def test_what_was_written_in_one_note_never_moves_into_another(vault: Path, how: str, alike: bool) -> None:
    """Undo a save that removed Priya's note together with one that added Nora's: that undo brings one note back and
    removes the other, which git may list as a rename. A line added to Priya's since must not end in Nora's."""
    priya, nora = f"{KB}people/priya-shah.md", f"{KB}people/nora-lee.md"

    def note(name: str) -> str:
        facts = "Works here.\n" if alike else "".join(f"{name} fact {i}, a long one.\n" for i in range(12))
        head = f"---\nname: {name}\ntype: person\n---\n\n# {name}\n\n## Role\n\n"
        return f"{head}{facts}\n## Notes\n\n## Contact\n\nBy mail.\n"

    put(vault, {priya: note("Priya Shah")})
    gone = merge(vault, "Priya Shah", "alex-chen").commit if how == "merge" else put(vault, {priya: None})
    added = put(vault, {nora: note("Nora Lee")}, "scout: briefing")
    both = files(vault)
    back = ku.undo(vault, [gone or "", added], env={}, commit=commit)
    assert back.undone and (vault / priya).exists() and not (vault / nora).exists()
    again = ku.undo(vault, [back.commit or ""], env={}, commit=commit)  # nothing written since: it can be undone
    assert again.undone and files(vault) == both
    assert ku.undo(vault, [again.commit or ""], env={}, commit=commit).undone

    put(vault, {priya: text(vault, priya) + "\nPriya moved to Oslo.\n"})
    before = files(vault)
    out = ku.undo(vault, [back.commit or ""], env={}, commit=commit)
    assert (priya, "edited-since") in out.refused and not out.undone and files(vault) == before


@pytest.mark.parametrize(
    ("other", "name", "aliases"),
    [
        ("projects/priya-shah.md", "Priya Shah rollout", ""),  # a person and a project under one file name
        ("projects/priya.md", "Priya Shah", ""),  # two notes under one name
        ("people/nora-lee.md", "Nora Lee", "aliases: [priya-shah]\n"),
    ],
)
@pytest.mark.parametrize("how", ["merge", "delete"])
def test_nor_into_one_that_shares_its_name(vault: Path, how: str, other: str, name: str, aliases: str) -> None:
    """The same where the two notes share a file name or a ``name:``: what they say tells them apart."""
    priya = f"{KB}people/priya-shah.md"

    def note(name: str, fact: str, aliases: str = "") -> str:
        return (
            f"---\nname: {name}\ntype: person\n{aliases}---\n\n# {name}\n\n## Role\n\n{fact}\n\n## Notes\n\nBy mail.\n"
        )

    put(vault, {priya: note("Priya Shah", "Leads the rollout.")})
    gone = merge(vault, priya, "alex-chen").commit if how == "merge" else put(vault, {priya: None})
    added = put(vault, {KB + other: note(name, "Starts in May.", aliases)}, "scout: briefing")
    back = ku.undo(vault, [gone or "", added], env={}, commit=commit)
    assert back.undone and (vault / priya).exists() and not (vault / KB / other).exists()

    put(vault, {priya: text(vault, priya) + "\nPriya moved to Oslo.\n"})
    before = files(vault)
    out = ku.undo(vault, [back.commit or ""], env={}, commit=commit)
    assert (priya, "edited-since") in out.refused and not out.undone and files(vault) == before


@pytest.mark.parametrize("wrote", ["", "\nA run's own line.\n"])
def test_a_note_a_run_moved_is_still_undone_after_an_edit(vault: Path, wrote: str) -> None:
    here, there = f"{KB}people/priya-shah.md", f"{KB}archive/priya-shah.md"
    put(vault, {here: "---\nname: Priya Shah\ntype: person\n---\n\n# Priya Shah\n\n## Role\n\nLeads.\n\n## Notes\n"})
    moved = put(
        vault, {there: text(vault, here).replace("Leads.\n", "Leads.\n" + wrote), here: None}, "scout: dreaming"
    )
    put(vault, {there: text(vault, there) + "\nPriya moved to Oslo.\n"})
    out = ku.undo(vault, [moved], env={}, commit=commit)
    assert out.undone and not (vault / there).exists()
    assert "Priya moved to Oslo." in text(vault, here) and "own line" not in text(vault, here)


def test_a_rename_is_still_undone_after_an_edit_when_text_stands_above_the_title(vault: Path) -> None:
    priya = f"{KB}people/priya-shah.md"
    put(
        vault,
        {priya: "---\nname: Priya Shah\ntype: person\n---\n\n> Met in May.\n\n# Priya Shah\n\n## Role\n\nLeads.\n"},
    )
    out = rename(vault, priya, "Nora Quill")
    put(vault, {out.new: text(vault, out.new) + "\nMoved to Oslo.\n"})
    back = undo(vault, out)
    assert back.undone and text(vault, priya).endswith("\nMoved to Oslo.\n")
    put(vault, {priya: text(vault, priya) + "\nBack in June.\n"})
    again = ku.undo(vault, [back.commit or ""], env={}, commit=commit)
    assert again.undone and text(vault, out.new).endswith("\nBack in June.\n") and not (vault / priya).exists()


def test_a_rename_is_undone_with_a_save_that_rewrote_a_line(vault: Path) -> None:
    priya, facts = f"{KB}people/priya-shah.md", "".join(f"Fact {i}, a long one.\n" for i in range(9))
    put(vault, {priya: f"---\nname: Priya Shah\ntype: person\n---\n\n# Priya Shah\n\nLeads.\n\n{facts}"})
    wrong = put(vault, {priya: text(vault, priya).replace("Leads.", "Follows.")}, "scout: briefing")
    out = rename(vault, priya, "Nora Quill")
    put(vault, {out.new: text(vault, out.new) + "\nMoved to Oslo.\n"})
    assert ku.undo(vault, [out.commit or "", wrong], env={}, commit=commit).undone
    assert "Leads." in text(vault, priya) and text(vault, priya).endswith("\nMoved to Oslo.\n")


def test_a_preview_writes_nothing(vault: Path) -> None:
    before = files(vault)
    out = kr.plan_rename(vault, "sam", "Sam Rivers")
    assert files(vault) == before and out.commit is None
    assert {f.path for f in out.files} == {f"{KB}people/sam-rivers.md", PLAN, TODAY}


def test_a_link_that_may_mean_someone_else_is_left_and_listed(vault: Path) -> None:
    put(
        vault,
        {
            f"{KB}clients/sam-rivera.md": "---\nname: Sam Rivera (client)\n---\n",
            f"{KB}topics/x.md": "[[sam-rivera]] and [[people/sam-rivera]]\n",
        },
    )
    out = rename(vault, SAM, "Sam Rivers")
    assert text(vault, f"{KB}topics/x.md") == "[[sam-rivera]] and [[people/sam-rivers]]\n"
    assert (f"{KB}topics/x.md", 1) in out.unclear


def test_a_name_another_note_answers_to_is_refused(vault: Path) -> None:
    e = refused(vault, "taken", "Sam Rivera", "Priya Shah")
    assert e.paths == [f"{KB}people/priya-shah.md"]


def test_only_the_case_changes_so_the_file_keeps_its_name(vault: Path) -> None:
    out = rename(vault, "Sam Rivera", "SAM Rivera")
    assert out.new == SAM
    assert props(vault, SAM)["name"] == "SAM Rivera"
    assert "Sam Rivera" in props(vault, SAM)["aliases"]


@pytest.mark.parametrize("name", ["", "a|b", "a]]b", "../x", "a#b", "...", "- x", "x" * 121, "a: b", "a\\b"])
def test_a_name_a_link_or_a_file_cant_hold(vault: Path, name: str) -> None:
    refused(vault, "bad_name", "Sam Rivera", name)


@pytest.mark.parametrize(
    ("stem", "old", "new", "want"),
    [
        ("sam-rivera", "Sam Rivera", "Paweł Šťastný", "pawel-stastny"),
        ("sam_rivera", "Sam Rivera", "Sam Lee", "sam_lee"),
        ("Sam Rivera", "Sam Rivera", "Sam Lee", "Sam Lee"),
        ("sam", "sam", "Sam Lee", "sam-lee"),
        ("sam", "Sam", "山田 太郎", "山田-太郎"),
        ("sam", "Sam", "ガギ", "ガギ"),
        ("sam", "Sam", "हिन्दी", "हिन्दी"),
        ("sam", "Sam", "İpek", "ipek"),
    ],
)
def test_the_file_name_keeps_its_style(stem: str, old: str, new: str, want: str) -> None:
    assert kr._new_stem(stem, old, new) == want


def test_a_note_without_properties_gets_its_alias(vault: Path) -> None:
    put(vault, {f"{KB}topics/old-way.md": "# Old way\n\nText.\n", f"{KB}topics/y.md": "[[old-way]]\n"})
    rename(vault, "old-way", "New way")
    assert text(vault, f"{KB}topics/new-way.md") == ("---\naliases:\n- Old way\n- old-way\n---\n\n# New way\n\nText.\n")
    assert text(vault, f"{KB}topics/y.md") == "[[new-way]]\n"


def test_windows_line_ends_and_a_byte_order_mark_stay(vault: Path) -> None:
    raw = "\ufeff" + SAM_TEXT.replace("\n", "\r\n")
    put(vault, {SAM: raw})
    new = rename(vault, SAM, "Sam Rivers").new
    out = text(vault, new)
    assert out.startswith("\ufeff---\r\nname: Sam Rivers\r\n")
    assert "\n" not in out.replace("\r\n", "")


def test_a_link_in_single_quotes_in_the_properties(vault: Path) -> None:
    put(vault, {f"{KB}topics/m.md": "---\nparticipants: ['[[Sam Rivera]]', \"[[Sam Rivera]]\"]\n---\n"})
    rename(vault, SAM, "Sam O'Neil")
    assert props(vault, f"{KB}topics/m.md")["participants"] == ["[[Sam O'Neil]]", "[[Sam O'Neil]]"]


def test_notes_scout_finds_by_name_stay(vault: Path) -> None:
    put(vault, {f"{KB}people.md": "# People\n", "notes/x.md": "x\n"})
    refused(vault, "not_movable", f"{KB}people.md", "Persons")
    refused(vault, "not_movable", PLAN, "Demo two")
    refused(vault, "not_movable", "notes/x.md", "Y")
    refused(vault, "not_found", "nobody", "Y")


def test_unsaved_edits_are_refused(vault: Path) -> None:
    (vault / TODAY).write_text("- [ ] Ask [[Sam Rivera]] today\n")
    with pytest.raises(kr.Refused) as e:
        rename(vault, SAM, "Sam Rivers")
    assert (e.value.code, e.value.paths) == ("unsaved_edits", [TODAY])


def test_files_that_stay_are_named(vault: Path) -> None:
    put(vault, {"SKILL.md": "See [[sam-rivera]].\n", "scout-config.yaml": f"x: {SAM}\n"})
    (vault / "drafts").mkdir()
    (vault / "drafts/d.md").write_text("[[sam-rivera]]\n")
    out = rename(vault, SAM, "Sam Rivers")
    assert [p for p, _why in out.skipped] == ["SKILL.md", "drafts/d.md", "scout-config.yaml"]
    assert text(vault, "SKILL.md") == "See [[sam-rivera]].\n"


def test_a_note_named_private_in_the_settings_stays_private(vault: Path) -> None:
    put(vault, {"scout-config.yaml": f"privacy:\n  visibility_defaults:\n    - {{glob: {SAM}, visibility: private}}\n"})
    out = rename(vault, SAM, "Sam Rivers")
    assert props(vault, out.new)["visibility"] == "private"


def test_a_note_kept_on_this_mac_by_its_path_is_refused(vault: Path) -> None:
    put(vault, {"scout-config.yaml": f"privacy:\n  local_only_add: [{SAM}]\n"})
    refused(vault, "would_open_up", SAM, "Sam Rivers")


def test_a_failed_save_puts_everything_back(vault: Path) -> None:
    before = files(vault)

    def fail(_vault: Path, _message: str, _rels: list[str]) -> str:
        raise RepoSyncError("commit_failed", "no")

    with pytest.raises(RepoSyncError):
        kr.apply(vault, lambda: kr.plan_rename(vault, SAM, "Sam Rivers"), env={}, commit=fail)
    assert files(vault) == before
    assert git(vault, "status", "--porcelain") == ""


# ----- a merge -----------------------------------------------------------------------------------


def two_sams(vault: Path, more: dict[str, str | None] | None = None) -> None:
    put(vault, {SAMMY: SAMMY_TEXT, f"{KB}topics/t.md": "[[sammy-r]], [[Sammy R.]], [[people/sammy-r|Sammy R.]]\n"})
    if more:
        put(vault, more)


def test_a_merge_keeps_all_text_and_every_link_follows(vault: Path) -> None:
    two_sams(vault)
    before = files(vault)
    out = merge(vault, "Sammy R.", "Sam Rivera")
    assert not (vault / SAMMY).exists()
    fields = props(vault, SAM)
    assert fields["name"] == "Sam Rivera" and fields["email"] == "sam@example.org" and fields["role"] == "Engineer"
    assert fields["aliases"] == ["Sam", "Sammy R.", "sammy-r"]
    assert fields["relationships"] == [
        {"type": "works_with", "target": "Priya Shah"},
        {"type": "manages", "target": "Alex Chen"},
    ]
    assert text(vault, SAM).endswith(
        "## Role\n\nBuilds things.\n\n## Sammy R.\n\n### Role\n\nLeads the demo. "
        "See [the plan](../projects/demo/demo.md).\n\nProperties of the merged note that differ:\n\n```yaml\n"
        "role: Lead\n```\n"
    )
    assert text(vault, f"{KB}topics/t.md") == "[[sam-rivera]], [[Sam Rivera]], [[people/sam-rivera|Sam Rivera]]\n"
    assert undo(vault, out).undone
    assert files(vault) == before


@pytest.mark.parametrize("private", [SAM, SAMMY])
def test_a_merge_is_private_when_either_note_is_and_can_be_undone(vault: Path, private: str) -> None:
    two_sams(vault)
    put(vault, {private: text(vault, private).replace("type: person\n", "type: person\nvisibility: private\n")})
    before = files(vault)
    out = merge(vault, SAMMY, SAM)
    assert classify(SAM, decode_head((vault / SAM).read_bytes()), load_policy(vault)).visibility == "private"
    assert undo(vault, out).undone
    assert files(vault) == before


def test_undoing_a_merge_never_opens_text_written_since(vault: Path) -> None:
    long = SAM_TEXT + "\nOne.\n\nTwo.\n\nThree.\n"
    private = SAMMY_TEXT.replace("type: person\n", "type: person\nvisibility: private\n")
    two_sams(vault, {SAMMY: private, SAM: long})
    out = merge(vault, SAMMY, SAM)
    put(vault, {SAM: text(vault, SAM).replace("One.", "One, and a secret.")})
    result = undo(vault, out)
    assert not result.undone
    assert (SAM, "would-open-up") in result.refused


def test_a_merge_from_a_private_folder_is_private_and_its_links_still_work(vault: Path) -> None:
    away = f"{KB}personal/clients/sammy-r.md"
    put(vault, {away: "# Sammy R.\n\n[plan](../../projects/demo/demo.md) [[demo]]\n"})
    merge(vault, away, SAM)
    assert props(vault, SAM)["visibility"] == "private"
    assert "[plan](../projects/demo/demo.md) [[demo]]" in text(vault, SAM)


def test_a_merge_is_shared_only_with_who_could_read_both(vault: Path) -> None:
    a, b, c = (f"person:{n}@example.org" for n in ("alex", "priya", "sam"))
    share = "privacy:\n  federation:\n    enabled: true\n"
    two_sams(vault, {"scout-config.yaml": share})
    put(
        vault,
        {
            SAM: SAM_TEXT.replace("type: person\n", f'type: person\nfederation_scope: ["{a}", "{b}"]\n'),
            SAMMY: SAMMY_TEXT.replace("type: person\n", f'type: person\nfederation_scope: ["{b}", "{c}"]\n'),
        },
    )
    merge(vault, SAMMY, SAM)
    assert props(vault, SAM)["federation_scope"] == [b]


def test_a_shared_note_never_starts_naming_a_private_one(vault: Path) -> None:
    two_sams(vault, {SAM: SAM_TEXT.replace("type: person\n", "type: person\nvisibility: private\n")})
    put(vault, {f"{KB}topics/t.md": "---\nfederation_scope: org\n---\n\n[[sammy-r]]\n"})
    assert refused(vault, "shared_mention", SAMMY, SAM, verb="merge").paths == [f"{KB}topics/t.md"]


def test_notes_of_different_kinds_arent_merged(vault: Path) -> None:
    two_sams(vault, {SAMMY: SAMMY_TEXT.replace("type: person", "type: organization")})
    refused(vault, "different_kinds", SAMMY, SAM, verb="merge")
    refused(vault, "same_note", SAM, "Sam", verb="merge")


def test_comments_and_code_in_the_merged_note_stay(vault: Path) -> None:
    away = "---\n# from a call\nname: Sammy R.\ntags: [a]  # why\n---\n```\n# not a heading\n```\n"
    put(vault, {SAMMY: away})
    merge(vault, SAMMY, SAM)
    out = text(vault, SAM)
    assert "## Sammy R.\n\n```\n# not a heading\n```\n" in out
    assert "````yaml" not in out and "# from a call\ntags: [a]  # why\n" in out
    assert props(vault, SAM)["tags"] == ["a"]


def test_an_agents_text_isnt_merged_before_the_owner_takes_it_over(vault: Path) -> None:
    two_sams(vault, {SAMMY: SAMMY_TEXT.replace("type: person\n", "type: person\nsource: delegate:helper\n")})
    refused(vault, "not_movable", SAMMY, SAM, verb="merge")


# ----- who may ----------------------------------------------------------------------------------


def run(*args: str, **env: str) -> Any:
    return CliRunner().invoke(app, ["kb", *args, "--repo", os.environ["SCOUT_DATA_DIR"]], env=env)


def test_a_run_may_preview_but_never_apply(vault: Path) -> None:
    (vault / "scout-config.yaml").write_text("{}\n")
    put(vault, {})
    before = files(vault)
    env = {"SCOUT_MODE": "dreaming", "SCOUT_READER": "autonomous"}
    seen = run("rename", SAM, "Sam Rivers", "--dry-run", "--json", **env)
    assert seen.exit_code == 0, seen.output
    assert json.loads(seen.stdout)["to"]["name"] == "Sam Rivers"
    for extra in ([], ["--yes"], ["--yes", "--reader", "autonomous"]):
        assert run("rename", SAM, "Sam Rivers", *extra, **env).exit_code == 1
    assert files(vault) == before


def test_another_reader_is_refused_a_preview_too(vault: Path) -> None:
    out = run("merge", SAM, PLAN, "--dry-run", "--reader", "elsewhere")
    assert out.exit_code == 1
    assert "Sam" not in out.output


def test_the_command_asks_first_and_names_the_undo(vault: Path) -> None:
    before = files(vault)
    assert "Nothing was written" in run("rename", SAM, "Sam Rivers").output
    assert files(vault) == before
    done = run("rename", SAM, "Sam Rivers", "--yes")
    assert done.exit_code == 0, done.output
    assert "scoutctl kb undo " in done.output


def test_the_vaults_own_commit_script_carries_the_mark(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if shutil.which("bash") is None:
        pytest.skip("no bash")
    monkeypatch.undo()
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    script = TEMPLATE.read_text().replace("{{SCOUT_DIR}}", str(vault))
    for var, value in (("USER_EMAIL", "sam@example.org"), ("INSTANCE_NAME", "Scout")):
        script = script.replace("{{" + var + "}}", value)
    put(vault, {"scripts/git-safe-commit.sh": script})
    (vault / "scripts/git-safe-commit.sh").chmod(0o755)
    put(vault, {}, "work: mode")
    before = files(vault)
    out = rename(vault, SAM, "Sam Rivers")
    assert out.commit is not None
    assert ku._joint(vault, out.commit)
    assert ku.undo(vault, [out.commit], env={}).undone
    assert files(vault) == before


# ----- finding names -----------------------------------------------------------------------------


def test_links_are_the_ones_the_link_index_reads() -> None:
    sample = PLAN_TEXT + "\n~~~\n[[no]]\n~~~\n![[pic.png]] [[#here]] [[a#b|c]]\n"
    assert [t for _s, _e, t in links(sample)] == [ln.target for ln in body_links(sample) if ln.target]
    assert len(mask_code(sample)) == len(sample)


def test_an_exact_path_is_clear_where_a_name_isnt() -> None:
    index = NameIndex.of({"knowledge-base/a/x.md": "", "knowledge-base/b/x.md": ""})
    assert index.one("x") is None
    assert index.one("a/x") == "knowledge-base/a/x.md"


def test_comments_beside_old_names_stay(vault: Path) -> None:
    put(vault, {SAM: SAM_TEXT.replace("aliases: [Sam]", "aliases:\n  - Sam # at home\n  - Rivs")})
    out = rename(vault, "Sam Rivera", "Samuel Rivera")
    assert "  - Sam # at home\n  - Rivs\n  - Sam Rivera\n" in text(vault, out.new)
    assert props(vault, out.new)["aliases"] == ["Sam", "Rivs", "Sam Rivera", "sam-rivera"]


def test_notes_that_link_to_each_other_can_be_merged(vault: Path) -> None:
    away = SAMMY_TEXT.replace("target: Alex Chen}", 'target: "[[Sam Rivera]]"}')
    kept = SAM_TEXT.replace("role:", "lead: Priya Shah\nrole:")
    put(vault, {SAMMY: away.replace("email:", 'lead: "[[Demo]]"\nemail:'), SAM: kept})
    out = merge(vault, SAMMY, SAM)
    assert 'lead: "[[Demo]]"' in text(vault, SAM) and "[[Sam Rivera]]" in text(vault, SAM)
    assert any("stop working" in n for n in out.notices)
    assert all(r["target"] != "[[Sam Rivera]]" for r in props(vault, SAM)["relationships"])


def test_a_note_that_links_to_itself_can_be_merged(vault: Path) -> None:
    put(vault, {SAMMY: SAMMY_TEXT.replace("target: Alex Chen}", 'target: "[[people/sammy-r]]"}'), SAM: "# Sam\n"})
    merge(vault, SAMMY, SAM)
    assert "type: manages" in text(vault, SAM)


def test_a_merge_makes_a_note_with_a_byte_order_mark_private(vault: Path) -> None:
    put(vault, {SAMMY: SAMMY_TEXT.replace("role:", "visibility: private\nrole:"), SAM: "\ufeff" + SAM_TEXT})
    merge(vault, SAMMY, SAM)
    assert text(vault, SAM).startswith("\ufeff---\n")
    assert classify(SAM, decode_head((vault / SAM).read_bytes()), load_policy(vault)).visibility == "private"


def test_an_index_without_a_note_leaves_the_first_one_alone() -> None:
    index = NameIndex.of({SAM: SAM_TEXT})
    index.without(SAMMY).add(Names(SAMMY, "Sam Rivera", ("Sam Rivera",)))
    assert index.owners("Sam Rivera") == {SAM} == index.by_name["Sam Rivera"]


# ----- what a review found -----------------------------------------------------------------------


def test_a_name_the_vault_ignores_is_refused(vault: Path) -> None:
    put(vault, {".gitignore": "knowledge-base/people/tmp*\n.scout-logs/\n.scout-cache/\n"})
    assert "gitignore" in refused(vault, "ignored", "Sam Rivera", "Tmp Person").message


def test_links_to_a_heading_both_notes_have_are_listed(vault: Path) -> None:
    more = f"{KB}people/priya-shah.md"
    links_ = "[[sammy-r#Role]]\n[[sammy-r#Lead]]\n[[sammy-r]]\n[r](sammy-r.md#role)\n[[sammy-r#^b1|x]]\n"
    put(
        vault,
        {
            more: text(vault, more) + "\n" + links_,
            SAMMY: SAMMY_TEXT + "\nSee [[#Role]]. ^b1\n",
            SAM: SAM_TEXT + "\nAlso. ^b1\n",
        },
    )
    at = text(vault, more).split("\n").index("[[sammy-r#Role]]") + 1
    change = kr.plan_merge(vault, SAMMY, SAM)
    assert [row for row in change.headings if row[0] == more] == [(more, at), (more, at + 3), (more, at + 4)]
    assert [rel for rel, _line in change.headings if rel != more] == [SAMMY]
    assert any("already has" in line for line in change.lines())
    assert kr.plan_rename(vault, SAMMY, "Samira").headings == []


def test_a_vault_that_changed_after_the_preview_is_refused(vault: Path) -> None:
    shown = kr.plan_rename(vault, SAM, "Samuel Rivera")
    put(vault, {f"{KB}people/new.md": "Ask [[Sam Rivera]].\n"})
    before = files(vault)
    with pytest.raises(kr.Refused) as e:
        kr.apply(vault, lambda: kr.plan_rename(vault, SAM, "Samuel Rivera"), env={}, shown=shown)
    assert e.value.code == "changed_since" and files(vault) == before
    again = kr.plan_rename(vault, SAM, "Samuel Rivera")
    assert kr.apply(vault, lambda: kr.plan_rename(vault, SAM, "Samuel Rivera"), env={}, shown=again).commit


MARKED = "scout: merged two notes\n\nScout-Notes: merge"
PRIVATE_SAM = SAM_TEXT.replace("role:", "visibility: private\nrole:")
PRIVATE_SAMMY = SAMMY_TEXT.replace("role:", "visibility: private\nrole:")


@pytest.mark.parametrize(
    ("first", "then"),
    [
        ({}, {SAM: PRIVATE_SAM}),
        ({}, {SAM: PRIVATE_SAM, SAMMY: None}),
        ({SAMMY: PRIVATE_SAMMY}, {SAM: PRIVATE_SAM, SAMMY: None}),
        ({}, {SAM: PRIVATE_SAM + SAMMY_TEXT.split("---\n", 2)[2], SAMMY: None}),
    ],
    ids=["nothing removed", "text not taken over", "private note removed", "privacy from neither note"],
)
def test_a_save_that_only_says_it_is_a_merge_is_undone_as_any_other(
    vault: Path, first: dict[str, str | None], then: dict[str, str | None]
) -> None:
    put(vault, {SAMMY: SAMMY_TEXT, **first})
    sha = put(vault, then, MARKED)
    assert (SAM, "would-open-up") in ku.preview(vault, [sha]).refused


def test_files_outside_go_back_only_when_nothing_but_links_changed_there(vault: Path) -> None:
    kept = SAM_TEXT + SAMMY_TEXT.split("---\n", 2)[2]
    today = text(vault, TODAY)
    put(vault, {SAMMY: SAMMY_TEXT})
    sha = put(vault, {SAM: kept, SAMMY: None, TODAY: today + "- [ ] New task\n"}, MARKED)
    out = ku.preview(vault, [sha])
    assert TODAY not in [f.path for f in out.files] and out.other_files == 1


def test_a_relationship_both_notes_have_stays_once(vault: Path) -> None:
    row = "  - type: works_with\n    target: '[[Priya Shah]]'\n"
    put(
        vault,
        {
            SAM: SAM_TEXT.replace("relationships:\n", "relationships:\n" + row),
            SAMMY: SAMMY_TEXT.replace("relationships:\n", "relationships:\n" + row),
        },
    )
    merge(vault, SAMMY, SAM)
    assert text(vault, SAM).count("[[Priya Shah]]") == 1


# ----- the rarer refusals and spellings ----------------------------------------------------------


PRIYA = f"{KB}people/priya-shah.md"


def test_one_name_for_two_notes_has_to_be_asked_for_by_path(vault: Path) -> None:
    put(vault, {f"{KB}people/other-sam.md": "---\nname: Sam Rivera\n---\n"})
    assert refused(vault, "ambiguous", "Sam Rivera", "Samira").paths == [f"{KB}people/other-sam.md", SAM]
    assert refused(vault, "not_found", "Nobody", "Samira").paths == []


def test_notes_that_are_links_or_unreadable_are_refused(vault: Path) -> None:
    put(vault, {f"{KB}people/bad.md": "---\nname: [a\n---\n\nText\n"})
    refused(vault, "unreadable", f"{KB}people/bad.md", "Samira")
    (vault / f"{KB}people/hard.md").hardlink_to(vault / PRIYA)
    refused(vault, "not_movable", PRIYA, "Samira")


def test_a_link_to_a_note_isnt_the_note(vault: Path) -> None:
    (vault / f"{KB}people/link.md").symlink_to(vault / PRIYA)
    refused(vault, "not_found", f"{KB}people/link.md", "Samira")


def test_a_note_never_saved_and_the_same_name_are_refused(vault: Path) -> None:
    (vault / f"{KB}people/new.md").write_text("# New\n")
    refused(vault, "unsaved_edits", f"{KB}people/new.md", "Samira")
    refused(vault, "nothing_to_do", SAM, "Sam Rivera")


def test_a_file_already_there_is_never_written_over(vault: Path) -> None:
    (vault / f"{KB}people/samira.md").mkdir()
    assert refused(vault, "taken", SAM, "Samira").paths == [f"{KB}people/samira.md"]


def test_only_the_top_folder_of_a_vault_and_its_owner(vault: Path) -> None:
    with pytest.raises(RepoSyncError, match="top folder"):
        kr.plan_rename(vault / "knowledge-base", SAM, "Samira")
    with pytest.raises(RepoSyncError, match="doesn't rename"):
        kr.plan_rename(vault, SAM, "Samira", reader="elsewhere")


def test_the_preview_words_what_stays_and_why(vault: Path) -> None:
    put(
        vault,
        {
            f"{KB}people/sams.md": "---\naliases: [Sam]\n---\n\n# Sams\n",
            f"{KB}topics/t.md": "[[Sam]] and [[Sam Rivera]]\n",
            f"{KB}topics/map.canvas": '{"file": "knowledge-base/people/sam-rivera.md"}\n',
            SAM: SAM_TEXT.replace("# Sam Rivera", "# Sam at work"),
        },
    )
    (vault / f"{KB}topics/latin.md").write_bytes(b"\xff [[people/sam-rivera]]\n")
    git(vault, "add", "-A")
    shown = "\n".join(kr.plan_rename(vault, SAM, "Samira Rivera").lines())
    assert "another note answers to the same name" in shown and "topics/t.md:1" in shown
    assert "topics/map.canvas: it holds the old path" in shown
    assert "topics/latin.md: it holds the old path" in shown
    assert "Its heading stays as it is: Sam at work" in shown
    same = "\n".join(kr.plan_rename(vault, SAM, "SAM RIVERA").lines())
    assert f"the file stays {SAM}" in same


@pytest.mark.parametrize(
    ("aliases", "want"),
    [
        ("aliases: Sam", ["Sam", "Sam Rivera", "sam-rivera"]),
        ("aliases: Sam  # short", ["Sam", "Sam Rivera", "sam-rivera"]),
        ("aliases: [Sam, Sam Rivera, sam-rivera]", ["Sam", "Sam Rivera", "sam-rivera"]),
        ("aliases:", ["Sam Rivera", "sam-rivera"]),
        ("aliases: [Sam, Rivs]  # both", ["Sam", "Rivs", "Sam Rivera", "sam-rivera"]),
        ("aliases:\n  - Sam\n  # last", ["Sam", "Sam Rivera", "sam-rivera"]),
    ],
)
def test_old_names_join_however_the_list_is_written(vault: Path, aliases: str, want: list[str]) -> None:
    put(vault, {SAM: SAM_TEXT.replace("aliases: [Sam]", aliases)})
    out = rename(vault, SAM, "Samira")
    assert props(vault, out.new)["aliases"] == want
    assert text(vault, out.new).count("#") == aliases.count("#") + SAM_TEXT.count("#")


def test_each_link_keeps_its_own_style(vault: Path) -> None:
    lines = {
        "[[sam-rivera.md]]": "[[samira.md]]",
        "[[sam-rivera|sam-rivera]]": "[[samira|samira]]",
        "[[knowledge-base/people/sam-rivera]]": "[[knowledge-base/people/samira]]",
        "[a](/knowledge-base/people/sam-rivera.md)": "[a](/knowledge-base/people/samira.md)",
        "[b](./sam-rivera.md)": "[b](./samira.md)",
        "[c](<sam-rivera.md#role>)": "[c](<samira.md#role>)",
        "[d]: sam-rivera.md": "[d]: samira.md",
        "%%privacy:allow sam-rivera%%": "%%privacy:allow samira%%",
        "[e](https://example.org/sam-rivera.md)": "[e](https://example.org/sam-rivera.md)",
    }
    put(vault, {f"{KB}people/links.md": "\n".join(lines) + "\n"})
    rename(vault, SAM, "Samira")
    assert text(vault, f"{KB}people/links.md").splitlines() == list(lines.values())


def test_a_merge_into_another_folder_rewrites_whole_paths(vault: Path) -> None:
    away = f"{KB}topics/old/sammy-r.md"
    links_ = "[[topics/old/sammy-r]] [[knowledge-base/topics/old/sammy-r]] [x](old/sammy-r.md)\n"
    put(vault, {away: "Text.\n", f"{KB}topics/t.md": links_})
    merge(vault, away, SAM)
    want = "[[people/sam-rivera]] [[knowledge-base/people/sam-rivera]] [x](../people/sam-rivera.md)\n"
    assert text(vault, f"{KB}topics/t.md") == want


def test_a_merge_keeps_comments_sources_and_fences(vault: Path) -> None:
    kept = SAM_TEXT.replace("role:", "source: slack\nrole:")
    away = (
        "---\n# lone\nname: Sammy R.  # nick\nsource: email\ntags: [a]\n"
        "role: |\n  ```\n  code\n  ```\nteam: core  # now\n---\n"
    )
    put(vault, {SAM: kept, SAMMY: away})
    merge(vault, SAMMY, SAM)
    out = text(vault, SAM)
    assert "````yaml" in out and "team: core  # now" in out and "# nick" in out and "# lone" in out
    assert props(vault, SAM)["source"] == ["slack", "email"] and props(vault, SAM)["team"] == "core"


def test_an_empty_note_leaves_only_its_names(vault: Path) -> None:
    put(vault, {SAMMY: "---\nname: Sammy R.\n---\n"})
    merge(vault, SAMMY, SAM)
    assert text(vault, SAM).split("---\n", 2)[2] == SAM_TEXT.split("---\n", 2)[2]
    assert "Sammy R." in props(vault, SAM)["aliases"]


def test_agents_named_by_either_note_are_only_those_in_both(vault: Path) -> None:
    put(
        vault,
        {
            SAM: SAM_TEXT.replace("role:", "delegate_scope: [hermes, duet]\nrole:"),
            SAMMY: SAMMY_TEXT.replace("role:", "delegate_scope: [duet]\nrole:"),
        },
    )
    before = files(vault)
    out = merge(vault, SAMMY, SAM)
    assert props(vault, SAM)["delegate_scope"] == ["duet"]
    assert undo(vault, out).undone and files(vault) == before


def test_a_long_merged_note_is_said(vault: Path) -> None:
    put(vault, {SAMMY: SAMMY_TEXT + "\nMore words here.\n" * 9000})
    assert any("over its" in n for n in kr.plan_merge(vault, SAMMY, SAM).notices)


def test_nothing_goes_on_when_git_cant_answer(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as m:
        m.setattr(kr.undo, "_dirty", lambda *_a: None)
        with pytest.raises(RepoSyncError, match="unsaved edits"):
            kr.plan_rename(vault, SAM, "Samira")
    with monkeypatch.context() as m:
        m.setattr(kr.actions, "_git_bytes", lambda *_a: None)
        with pytest.raises(RepoSyncError, match="history"):
            kr.plan_rename(vault, SAM, "Samira")
    git(vault, "checkout", "-q", "--detach")
    with pytest.raises(RepoSyncError, match="on no branch"):
        rename(vault, SAM, "Samira")


def test_a_failing_commit_script_is_said(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.action_items import retitle

    def fails(*_a: object, **_k: object) -> str:
        raise retitle.RetitleError("commit_failed", "no")

    monkeypatch.undo()
    monkeypatch.setattr(retitle, "git_safe_commit", fails)
    before = files(vault)
    with pytest.raises(RepoSyncError, match="put back"):
        kr.apply(vault, lambda: kr.plan_rename(vault, SAM, "Samira"), env={})
    assert files(vault) == before


def test_the_command_says_no_in_both_forms(vault: Path) -> None:
    assert run("rename", SAM, "Samira", "--reader", "elsewhere").exit_code == 1
    out = run("rename", SAM, "a/b", "--dry-run", "--json")
    assert out.exit_code == 1 and json.loads(out.stdout)["error"] == "bad_name"


def test_a_marked_save_with_other_files_is_an_ordinary_one(vault: Path) -> None:
    put(vault, {SAMMY: SAMMY_TEXT})
    kept = {SAM: SAM_TEXT + SAMMY_TEXT.split("---\n", 2)[2], SAMMY: None}
    assert ku._joint(vault, put(vault, {**kept, "a.txt": "x\n"}, MARKED)) is None
    assert ku._joint(vault, put(vault, {f"{KB}people/x.md": "x\n", f"{KB}people/y.md": "y\n"}, MARKED)) is None
    assert ku._joint(vault, put(vault, {SAM: SAM_TEXT})) is None


def test_a_file_named_with_spaces_keeps_spaces(vault: Path) -> None:
    put(vault, {f"{KB}people/Sam from work.md": "---\nname: Sam W.\n---\n"})
    assert rename(vault, "Sam W.", "Sam White").new == f"{KB}people/Sam White.md"
    refused(vault, "bad_name", SAM, "()")


def test_a_merge_with_an_unshared_note_is_shared_with_no_one(vault: Path) -> None:
    share = "privacy:\n  federation:\n    enabled: true\n"
    two_sams(vault, {"scout-config.yaml": share})
    put(vault, {SAM: SAM_TEXT.replace("role:", "federation_scope: org\nrole:")})
    before = files(vault)
    out = merge(vault, SAMMY, SAM)
    assert props(vault, SAM)["federation_scope"] == "none"
    assert undo(vault, out).undone and files(vault) == before


def test_a_linking_note_whose_properties_dont_read_is_named(vault: Path) -> None:
    note = f"{KB}topics/t.md"
    put(vault, {note: '---\nnote: "see [[sam-rivera]], open\n---\n'})
    assert refused(vault, "unreadable", SAM, "Samira").paths == [note]


def test_a_very_large_file_isnt_searched(vault: Path) -> None:
    (vault / f"{KB}topics").mkdir()
    (vault / f"{KB}topics/big.bin").write_bytes(b"people/sam-rivera " * 70_000)
    assert kr.plan_rename(vault, SAM, "Samira").skipped == []


@pytest.mark.parametrize(
    ("kept", "taken", "fine"),
    [
        ("", "delegate_scope: [duet]\n", True),
        ("", "", False),
        ("delegate_scope: [hermes, duet]\n", "delegate_scope: [hermes, duet]\n", False),
    ],
)
def test_an_undo_opens_a_note_only_to_who_the_merge_shut_out(vault: Path, kept: str, taken: str, fine: bool) -> None:
    before = {SAM: SAM_TEXT.replace("role:", kept + "role:"), SAMMY: SAMMY_TEXT.replace("role:", taken + "role:")}
    put(vault, {**before, f"{KB}people/seed.md": "x\n"})
    after = SAM_TEXT.replace("role:", "delegate_scope: [duet]\nrole:") + SAMMY_TEXT.split("---\n", 2)[2]
    sha = put(vault, {SAM: after, SAMMY: None}, MARKED)
    assert ((SAM, "would-open-up") not in ku.preview(vault, [sha]).refused) is fine


def test_a_commit_of_an_ignored_file_is_refused_before_it_is_written(vault: Path) -> None:
    put(vault, {".gitignore": "*.tmp.md\n.scout-logs/\n.scout-cache/\n"})
    op = kr._Op(f"{KB}x.tmp.md", b"x\n", 0o644, expect=("absent", b"", 0))
    with pytest.raises(RepoSyncError, match="gitignore"):
        ku.commit_ops(vault, [op], "scout: x", commit)
    assert not (vault / op.path).exists()


def test_the_command_can_be_answered_no(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout import cli

    monkeypatch.setattr(cli, "_interactive", lambda: True)
    put(vault, {SAMMY: SAMMY_TEXT + "\nMore.\n" * 500})
    before = files(vault)
    out = CliRunner().invoke(app, ["kb", "merge", SAMMY, SAM, "--repo", str(vault)], input="n\n")
    assert out.exit_code == 1 and "Nothing was written" in out.output and "isn't shown" in out.output
    assert files(vault) == before


def test_a_project_note_shared_with_all_says_when_it_no_longer_is(vault: Path) -> None:
    plan, away = f"{KB}projects/demo/plan.md", f"{KB}projects/demo/old-plan.md"
    put(
        vault,
        {
            "scout-config.yaml": "privacy:\n  federation:\n    enabled: true\n",
            plan: "---\nfederation_scope: org\n---\n\nPlan.\n",
            away: "---\nfederation_scope: none\n---\n\nOld.\n",
        },
    )
    assert any("fewer people" in n for n in kr.plan_merge(vault, away, plan).notices)


def test_a_save_with_text_that_isnt_utf8_is_an_ordinary_one(vault: Path) -> None:
    (vault / TODAY).write_bytes(b"\xff [[sam-rivera]]\n")
    put(vault, {}, "work: bytes")
    (vault / TODAY).write_bytes(b"\xff [[samira]]\n")
    assert ku._joint(vault, put(vault, {}, MARKED)) is None


def test_an_undo_stops_when_git_cant_say_what_is_ignored(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ku.da, "git", lambda *_a, **_k: subprocess.CompletedProcess([], 128, "", ""))
    op = kr._Op(f"{KB}x.md", b"x\n", 0o644, expect=("absent", b"", 0))
    with pytest.raises(RepoSyncError, match="which files the vault ignores"):
        ku.ignored(vault, [op])


def test_who_two_scopes_both_let_in() -> None:
    assert [kr._shared_by(a, b) for a, b in (("none", "org"), ("org", "none"), (("a",), "org"), (("a",), ("b",)))] == [
        "none",
        "none",
        ("a",),
        "none",
    ]


def test_short_names_and_odd_targets_are_left_alone() -> None:
    assert name_pattern(["Al", "-"]) is None
    index = NameIndex.of({SAM: SAM_TEXT})
    odd = "---\nrelationships:\n  - target: Sam Rivera: x\n  - target: 7\n---\n~~~\n[[Nobody]] [[sam-rivera]]\n~~~\n"
    assert uses(index, PLAN, odd, SAM) == []
    assert in_code(index, odd, SAM) == 1


def test_a_size_limit_that_cant_be_read_stops_nothing(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb import lint_config

    def fails(_vault: Path) -> object:
        raise ValueError("no")

    monkeypatch.setattr(lint_config, "load_lint_config", fails)
    assert kr.plan_rename(vault, SAM, "Samira").new == f"{KB}people/samira.md"
    assert not kr._exists(vault, "no-such-folder/x.md")


def test_an_undo_whose_history_cant_be_read_keeps_the_note_closed(vault: Path) -> None:
    put(vault, {SAMMY: SAMMY_TEXT})
    side = ku.actions._Side("100644", git(vault, "rev-parse", f"HEAD:{SAM}").strip())
    step, sha = ku._Step(SAM, SAM, side, side), git(vault, "rev-parse", "HEAD").strip()
    assert not ku._was_so(vault, sha, ku._Joint(), step)
    assert not ku._was_so(vault, sha, ku._Joint(f"{KB}people/gone.md", frozenset({SAM})), step)


# ----- what later runs are told --------------------------------------------------------------------


def test_an_undone_rename_or_merge_names_its_notes_and_none_whose_links_changed(vault: Path) -> None:
    from scout.kb.undone import undone

    two_sams(vault)
    undo(vault, merge(vault, "Sammy R.", "Sam Rivera"))
    assert {(r.path, r.change) for r in undone(vault, "autonomous")} == {(SAMMY, "deleted"), (SAM, "edited")}
    out = rename(vault, "Sam Rivera", "Samuel Rivera")
    assert len(out.files) > 1  # links in other notes changed too
    made = undo(vault, out)
    assert {(r.path, r.change) for r in undone(vault, "autonomous") if r.commit.startswith(made.commit or "-")} == {
        (SAM, "moved")
    }


def test_a_runs_link_edit_undone_together_with_a_rename_is_told(vault: Path) -> None:
    from scout.kb.undone import undone

    note, other = f"{KB}topics/links.md", f"{KB}topics/other.md"
    put(vault, {note: "See [[demo]].\n", other: "See [[Sam Rivera]].\n"})
    renamed = rename(vault, "Sam Rivera", "Samuel Rivera")
    edit = put(vault, {note: "See [[projects/demo/demo|demo]].\n"}, "consolidation: links")
    assert renamed.commit is not None and text(vault, other) != "See [[Sam Rivera]].\n"

    assert ku.undo(vault, [renamed.commit, edit], env={}, commit=commit).undone

    assert (text(vault, note), text(vault, other)) == ("See [[demo]].\n", "See [[Sam Rivera]].\n")
    assert {(r.path, r.change) for r in undone(vault, "autonomous")} == {(SAM, "moved"), (note, "edited")}


# ----- with notes that were imported -------------------------------------------------------------


def test_a_merged_import_is_not_brought_in_again(vault: Path, tmp_path: Path) -> None:
    from scout.kb import import_notes as im

    (vault / "scout-config.yaml").write_text("timezone: UTC\n")
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "work: x")
    folder = tmp_path / "Notes"
    folder.mkdir()
    for name in ("Kim Frost", "Kimberly Frost", "K Frost"):
        (folder / f"{name}.md").write_text(f"# {name}\n\nAbout {name}.\n")
    im.apply(im.plan_import(vault, folder), env={}, commit=commit)
    into = f"{KB}personal/imported/notes/"
    # a chain: the second is merged into the third, and that into the first
    merge(vault, f"{into}Kimberly Frost.md", f"{into}K Frost.md")
    last = merge(vault, f"{into}K Frost.md", f"{into}Kim Frost.md")
    plan = im.plan_import(vault, folder)
    assert not plan.writes and plan.edited == [f"{into}Kim Frost.md"] and not plan.gone
    merged = text(vault, f"{into}Kim Frost.md")
    assert "About K Frost." in merged and "About Kimberly Frost." in merged and "import_sha256" in merged
    assert "imported_from: K Frost.md" not in merged
    undo(vault, last)
    plan = im.plan_import(vault, folder)
    assert not plan.writes and plan.edited == [f"{into}K Frost.md"]


def test_merging_copies_of_two_imported_folders(vault: Path, tmp_path: Path) -> None:
    from scout.kb import import_notes as im

    (vault / "scout-config.yaml").write_text("timezone: UTC\n")
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "work: x")
    apple, notes = tmp_path / "Apple", tmp_path / "Notes"
    for folder, names in ((apple, ("Kim Frost", "Pears")), (notes, ("K Frost", "Plums"))):
        folder.mkdir()
        for name in names:
            (folder / f"{name}.md").write_text(f"# {name}\n\nAbout {name}.\n")
        im.apply(im.plan_import(vault, folder), env={}, commit=commit)
    into = f"{KB}personal/imported/"
    kept = f"{into}apple/Kim Frost.md"
    merge(vault, f"{into}notes/K Frost.md", kept)
    (notes / "Fresh.md").write_text("New.\n")
    (apple / "K Frost.md").write_text("Another K Frost.\n")
    plan = im.plan_import(vault, notes)
    assert [w.path for w in plan.writes] == [f"{into}notes/Fresh.md"] and plan.edited == [kept] and not plan.gone
    plan = im.plan_import(vault, apple)
    assert [w.source for w in plan.writes] == ["K Frost.md"] and plan.edited == [kept] and not plan.gone
    # A field the owner broke since doesn't bring the merged note back.
    for broken in ("bad: [x", "due: 2026-02-30", "- x"):
        was = text(vault, kept)
        (vault / kept).write_text(was.replace("---\n", f"---\n{broken}\n", 1))
        assert [w.source for w in im.plan_import(vault, notes).writes] == ["Fresh.md"], broken
        (vault / kept).write_text(was)
    (vault / kept).write_text(was.replace("also_imported:\n", "also_imported:\n# from the other folder\n", 1))
    assert "# from the" in text(vault, kept) and [w.source for w in im.plan_import(vault, notes).writes] == ["Fresh.md"]
    (vault / kept).write_text(was)
    # The other folder moves: the merged note is still known, now and at the imports after that.
    now = tmp_path / "moved" / "Stuff"
    now.parent.mkdir()
    notes.rename(now)
    plan = im.plan_import(vault, now, name="notes", moved=True)
    assert [w.source for w in plan.new] == ["Fresh.md"] and plan.edited == [kept]
    im.apply(plan, env={}, commit=commit)
    plan = im.plan_import(vault, now)
    assert not plan.writes and plan.edited == [kept]


def test_a_merged_note_doesnt_get_the_earlier_ids_of_the_copy_it_went_into(vault: Path, tmp_path: Path) -> None:
    from scout.kb import import_notes as im

    (vault / "scout-config.yaml").write_text("timezone: UTC\n")
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "work: x")
    apple, notes = tmp_path / "Apple", tmp_path / "Notes"
    for folder, names in ((apple, ("Lake", "Pears", "Trees")), (notes, ("Kiwi", "Plums"))):
        folder.mkdir()
        for name in names:
            (folder / f"{name}.md").write_text(f"About {name}.\n")
        im.apply(im.plan_import(vault, folder), env={}, commit=commit)
    into = f"{KB}personal/imported/"
    (vault / f"{into}apple/Lake.md").write_text(text(vault, f"{into}apple/Lake.md") + "Mine.\n")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-qam", "work: x")
    now = tmp_path / "moved" / "Apple"
    now.parent.mkdir()
    apple.rename(now)
    im.apply(im.plan_import(vault, now, name="apple", moved=True), env={}, commit=commit)
    merge(vault, f"{into}notes/Kiwi.md", f"{into}apple/Pears.md")
    (notes / "Lake.md").write_text("Another lake.\n")
    plan = im.plan_import(vault, notes)
    assert [w.source for w in plan.new] == ["Lake.md"] and plan.edited == [f"{into}apple/Pears.md"]


def test_only_links_that_change_are_counted(vault: Path) -> None:
    other = f"{KB}topics/x.md"
    put(vault, {other: "[[Sam]] and [[sam-rivera]]\n"})
    change = kr.plan_rename(vault, "Sam Rivera", "Samuel Rivers")
    (row,) = [f for f in change.files if f.path == other]
    assert row.diff is not None and "+[[Sam]] and [[samuel-rivers]]" in row.diff
    before = change.links
    put(vault, {other: "[[Sam]] and [[Sam]] and [[sam-rivera]]\n"})
    assert kr.plan_rename(vault, "Sam Rivera", "Samuel Rivers").links == before
