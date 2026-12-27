"""``scoutctl kb rename`` and ``kb merge``: every link follows, nothing is guessed, opened up or lost, and one undo
takes it all back."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.kb import rename as kr
from scout.kb import undo as ku
from scout.kb.name_uses import NameIndex, Names, links, mask_code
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
