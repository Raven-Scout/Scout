"""``scoutctl kb import``: a folder of someone's own notes, copied into the knowledge base (scout.kb.import_notes)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.kb import import_notes as im
from scout.kb.export_jsonl import resolve_target
from scout.kb.hook import install_hook
from scout.kb.import_links import Folder, rewrite
from scout.kb.outbound import _hits, private_terms
from scout.kb.privacy import label_file, load_frontmatter_yaml, load_policy
from scout.kb.wikilinks import body_links, path_keys_for_md
from scout.repo_sync import RepoSyncError
from scout.scripts.phase_assembly import render_template

HELPER = Path(__file__).resolve().parents[3] / "templates" / "scripts" / "git-safe-commit.sh.tmpl"
INTO = "knowledge-base/personal/imported/my-notes"
runner = CliRunner()


def _git(at: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=at, check=True, capture_output=True, text=True).stdout


def _put(root: Path, files: dict[str, str | bytes]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for var in ("SCOUT_MODE", "SCOUT_READER", "SCOUT_RUN_BROKER", "SCOUT_LINT_OVERRIDE"):
        monkeypatch.delenv(var, raising=False)
    v = (tmp_path / "Scout").resolve()
    _put(
        v,
        {
            "scout-config.yaml": "timezone: UTC\n",
            ".gitignore": ".scout-cache/\n.scout-logs/\n.scout-state/\n",
            "knowledge-base/people/priya.md": "---\nname: priya\ntype: person\n---\n# Priya\n",
            "knowledge-base/topics/release.md": "# Release\n\n[[priya]] writes the tool in Python.\n",
            "scripts/git-safe-commit.sh": render_template(HELPER.read_text(), {"SCOUT_DIR": str(v)}),
        },
    )
    (v / "scripts/git-safe-commit.sh").chmod(0o755)
    _git(v, "init", "-q", "-b", "main")
    _git(v, "config", "user.email", "owner@example.com")
    _git(v, "config", "user.name", "Owner")
    _git(v, "config", "maintenance.auto", "false")
    _git(v, "add", "-A")
    _git(v, "commit", "-q", "-m", "start")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


PNG = b"\x89PNG made up"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    f = tmp_path / "My Notes"
    _put(
        f,
        {
            "Garden Plans.md": "---\ntags: [garden]\nup: '[[Python]]'\n---\n# Garden\n\n"
            "See [[Trips/Lake House|the lake]] and [[Python#Setup]].\n\n![[bed map.png|300]]\n\n"
            "[the lake](Trips/Lake%20House.md#When)\n",
            "Python.md": "Notes on [[Garden Plans]].\n\n## Setup\n\n```\n[[Garden Plans]]\n```\n",
            "Priya.md": "Met at the lake.\n",
            "2026-12-20.md": "A day. [[Nowhere]]\n",
            "Trips/Lake House.md": "Back to [[garden plans]].\n",
            "img/bed map.png": PNG,
            "img/unused.png": b"x",
            ".obsidian/app.json": "{}",
            ".trash/Old.md": "gone",
        },
    )
    return f


def _digest(root: Path) -> dict[str, tuple[str, int]]:
    return {
        p.relative_to(root).as_posix(): (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".git/" not in p.as_posix() and ".scout-" not in p.as_posix()
    }


def _run(*args: object, code: int = 0) -> str:
    r = runner.invoke(app, ["kb", "import", *map(str, args)])
    assert r.exit_code == code, r.output
    return r.output


def _import(vault: Path, folder: Path, **kw: object) -> im.Plan:
    plan = im.plan_import(vault, folder, **kw)  # type: ignore[arg-type]
    im.apply(plan, env={})
    return plan


def _copy(vault: Path, stem: str) -> Path:
    found = [p for p in (vault / INTO).rglob("*.md") if p.stem == stem or p.stem.startswith(stem + "-")]
    assert len(found) == 1, (stem, found)
    return found[0]


def _header(path: Path) -> dict[str, object]:
    return load_frontmatter_yaml(path.read_text().split("---\n")[1])


# ----- what the owner asked for: a dry run, originals untouched, links, only what changed ---------


def test_a_dry_run_shows_what_would_come_in_and_writes_nothing(vault: Path, folder: Path) -> None:
    before, notes = _digest(vault), _digest(folder)
    out = _run(folder, "--dry-run")
    assert "5 new notes" in out and "1 picture or file" in out and "Dry run: nothing was written." in out
    assert _digest(vault) == before and _digest(folder) == notes
    assert _git(vault, "status", "--porcelain") == ""


def test_it_asks_first_and_without_a_terminal_only_previews(vault: Path, folder: Path) -> None:
    assert "Preview only" in _run(folder, code=1)
    assert not (vault / INTO).exists()


def test_the_answer_at_the_question_counts(vault: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = json.loads(runner.invoke(app, ["kb", "import", str(folder), "--json"]).stdout)
    assert doc["written"] == 0 and len(doc["new"]) == 5  # without a terminal, --json only previews too
    monkeypatch.setattr("scout.cli._interactive", lambda: True)
    no = runner.invoke(app, ["kb", "import", str(folder)], input="n\n")
    assert no.exit_code == 1 and "Nothing was written." in no.output and not (vault / INTO).exists()
    yes = runner.invoke(app, ["kb", "import", str(folder)], input="y\n")
    assert yes.exit_code == 0 and "Imported. To undo it" in yes.output and (vault / INTO).is_dir()


def test_an_import_copies_the_notes_and_leaves_the_folder_as_it_was(vault: Path, folder: Path) -> None:
    before = _digest(folder)
    assert "Imported. To undo it: git -C" in _run(folder, "--yes")
    assert _digest(folder) == before
    assert _git(vault, "status", "--porcelain") == ""
    assert _git(vault, "log", "-1", "--format=%s").strip() == "kb import: my-notes, 6 files"
    policy = load_policy(vault)
    copies = [p for p in (vault / INTO).rglob("*") if p.is_file()]
    assert len(copies) == 6  # five notes and the picture one of them shows
    assert {label_file(vault, p.relative_to(vault).as_posix(), policy).visibility for p in copies} == {"private"}


def test_every_link_between_the_notes_reaches_the_copy(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    owner: dict[str, str] = {}
    for p in sorted(vault.rglob("*.md")):
        rel = p.relative_to(vault).as_posix()
        for key in path_keys_for_md(rel, []):
            owner.setdefault(key, rel)
    garden, python = _copy(vault, "Garden Plans"), _copy(vault, "Python")
    lake = _copy(vault, "Lake House")

    def reached(p: Path) -> list[Path]:
        return [vault / t for link in body_links(p.read_text()) if (t := resolve_target(link.target, owner.get))]

    assert reached(garden) == [python, lake, python, lake]  # the `up` property, then the text, a Markdown link last
    assert reached(python) == [garden] and reached(lake) == [garden]
    text = garden.read_text()
    assert "|the lake]]" in text and "#Setup|Python > Setup]]" in text and "#When|the lake]]" in text
    picture = f"bed map-{hashlib.sha256(PNG).hexdigest()[:8]}.png"
    assert f"![[{INTO}/img/{picture}|300]]" in text and (vault / INTO / "img" / picture).read_bytes() == PNG
    assert "```\n[[Garden Plans]]\n```" in python.read_text()  # code is left alone
    assert "[[Nowhere]]" in _copy(vault, "2026-12-20").read_text()


def test_scouts_own_links_still_reach_scouts_own_notes(vault: Path, folder: Path) -> None:
    """An imported Priya must not take over the [[priya]] Scout already writes."""
    _import(vault, folder)
    assert _copy(vault, "Priya").stem != "Priya"


def test_running_it_again_writes_only_what_changed(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    head = _git(vault, "rev-parse", "HEAD")
    assert "Nothing to import" in _run(folder, "--yes")
    assert _git(vault, "rev-parse", "HEAD") == head

    _put(folder, {"Python.md": "New text.\n", "Reading List.md": "See [[Python]].\n"})
    out = _run(folder, "--yes")
    assert "1 new note\n" in out and "1 note to update" in out and "4 notes already up to date" in out
    names = _git(vault, "show", "--name-status", "--format=", "HEAD").splitlines()
    assert sorted(n[0] for n in names) == ["A", "M"]
    assert _copy(vault, "Python").read_text().endswith("---\nNew text.\n")


def test_a_note_that_appears_later_makes_old_links_to_it_work(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    _put(folder, {"Nowhere.md": "Here now.\n"})
    plan = _import(vault, folder)
    assert len(plan.new) == 1 and [w.source for w in plan.changed] == ["2026-12-20.md"]
    assert f"[[{INTO}/Nowhere|Nowhere]]" in _copy(vault, "2026-12-20").read_text()


@pytest.mark.parametrize("edit", ["body", "header", "broken header"])
def test_a_copy_edited_in_scout_is_never_written_over(vault: Path, folder: Path, edit: str) -> None:
    _import(vault, folder)
    copy = _copy(vault, "Python")
    text = copy.read_text()
    text = {
        "body": text + "\nMine.\n",
        "header": text.replace("visibility: private", "visibility: private  # mine"),
        "broken header": text.replace("visibility: private", "visibility: [private"),
    }[edit]
    copy.write_text(text)
    _git(vault, "commit", "-qam", "edit")
    _put(folder, {"Python.md": "New text.\n"})
    plan = _import(vault, folder)
    assert plan.edited == [copy.relative_to(vault).as_posix()] and not plan.writes
    assert copy.read_text() == text


def test_a_copy_moved_elsewhere_is_found_and_links_follow_it(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    old, new = _copy(vault, "Lake House"), vault / "knowledge-base/topics/lake.md"
    old.rename(new)
    plan = _import(vault, folder)
    assert not plan.new
    assert "[[knowledge-base/topics/lake|the lake]]" in _copy(vault, "Garden Plans").read_text()
    assert label_file(vault, "knowledge-base/topics/lake.md", load_policy(vault)).visibility == "private"


def test_a_note_gone_from_the_folder_keeps_its_copy(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    copy = _copy(vault, "Priya")
    (folder / "Priya.md").unlink()
    plan = im.plan_import(vault, folder)
    assert plan.gone == [copy.relative_to(vault).as_posix()] and not plan.writes
    assert "kept although the note no longer comes in" in "\n".join(im.lines(plan))


def test_a_changed_picture_is_a_new_file(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    _put(folder, {"img/bed map.png": b"another"})
    plan = _import(vault, folder)
    assert len(plan.attachments) == 1 and [w.source for w in plan.changed] == ["Garden Plans.md"]
    assert len(list((vault / INTO / "img").iterdir())) == 2


# ----- names -------------------------------------------------------------------------------------


def _refused(vault: Path, text: str) -> bool:
    return bool(_hits(text, private_terms(vault, load_policy(vault))))


def test_names_scout_already_uses_stay_sayable_and_the_rest_are_private_words(vault: Path, folder: Path) -> None:
    plan = _import(vault, folder)
    for said in ("The tool is in Python.", "Ask Priya.", "Due 2026-12-20."):
        assert not _refused(vault, said), said
    assert _refused(vault, "The Garden Plans are late.") and _refused(vault, "At the lake house.")
    assert plan.protected == ["Garden Plans", "Lake House"]


def test_a_name_in_any_script_that_scout_uses_stays_sayable(vault: Path, folder: Path) -> None:
    _put(vault, {"knowledge-base/topics/trips.md": "Jede se do Plzně, pak Прага.\n"})
    _put(folder, {"Plzeň.md": "a", "Plzně.md": "b", "Прага.md": "c", "Прага зимой.md": "d"})
    plan = _import(vault, folder)
    assert {"Plzeň", "Прага зимой"} <= set(plan.protected) and not {"Plzně", "Прага"} & set(plan.protected)


def test_open_names_frees_every_name_and_can_be_asked_for_later(vault: Path, folder: Path) -> None:
    _put(folder, {"Garden Plans.md": "---\ntitle: Garden Plans\naliases: [Vegetable Beds]\n---\nText\n"})
    _import(vault, folder)
    assert _refused(vault, "the vegetable beds")
    plan = _import(vault, folder, open_names=True)
    assert plan.protected == [] and not _refused(vault, "the vegetable beds, the garden plans, the lake house")
    assert _header(_copy(vault, "Garden Plans"))["original"] == {
        "title": "Garden Plans",
        "aliases": ["Vegetable Beds"],
    }
    assert f"[[{_copy(vault, 'Garden Plans').relative_to(vault).as_posix()[:-3]}|" in _copy(vault, "Python").read_text()
    assert _git(vault, "status", "--porcelain") == ""
    assert not im.plan_import(vault, folder).writes  # and they stay open without the option


@pytest.mark.parametrize(
    "name", ["Divorce Lawyer?", "Divorce: Lawyer", "*Divorce Lawyer*", "Divorce Lawyer " + "x" * 200]
)
def test_a_file_name_that_had_to_change_is_still_a_private_word(vault: Path, folder: Path, name: str) -> None:
    _put(folder, {f"{name}.md": "---\ntitle: Settlement With Marek\naliases: [Marek Papers]\n---\nText\n"})
    plan = _import(vault, folder)
    for said in (name, name.strip("?*").replace(":", ""), "settlement with marek", "the marek papers"):
        assert _refused(vault, f"About {said}, today."), said
    assert "Settlement With Marek" in plan.protected
    assert not im.plan_import(vault, folder).writes


def test_two_names_a_disk_would_mix_up_are_both_private_words(vault: Path, folder: Path) -> None:
    _put(folder, {"Lists/Fertility Clinic.md": "1", "Lists/fertility clinic.md": "2", "Budget?.md": "3"})
    if len(list((folder / "Lists").iterdir())) < 2:
        pytest.skip("this disk holds one of them")
    _import(vault, folder)
    copies = [p for p in (vault / INTO / "Lists").iterdir()]
    assert all(_header(p).get("aliases") for p in copies if p.stem != "Fertility Clinic")
    assert _refused(vault, "the fertility clinic")
    assert not _refused(vault, "What is the budget?")  # one ordinary word is no private word, whatever the file is


@pytest.mark.parametrize("alias", ["priya", "Python", "'2026'", "2026"])
def test_a_name_scout_uses_opens_only_itself(vault: Path, folder: Path, alias: str) -> None:
    _put(folder, {"Fertility Clinic.md": f"---\ntitle: Our Plan B\naliases: [{alias}, Doctor Marek]\n---\nText\n"})
    plan = _import(vault, folder)
    copy = _copy(vault, "Fertility Clinic")
    assert copy.name == "Fertility Clinic.md" and {"Fertility Clinic", "Our Plan B", "Doctor Marek"} <= set(
        plan.protected
    )
    for said in ("the fertility clinic", "our plan B", "doctor marek"):
        assert _refused(vault, said), said
    assert not _refused(vault, "Priya writes Python in 2026")
    assert not im.plan_import(vault, folder).writes


def test_an_open_file_name_leaves_the_notes_other_names_private(vault: Path, folder: Path) -> None:
    _put(folder, {"Python.md": "---\ntitle: Quitting My Job\n---\nText\n"})
    plan = _import(vault, folder)
    assert _copy(vault, "Python").name != "Python.md" and "Quitting My Job" in plan.protected
    assert _refused(vault, "quitting my job") and not _refused(vault, "in Python")
    assert not im.plan_import(vault, folder).writes


def test_a_name_a_note_gets_later_is_settled_then(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    _put(folder, {"Python.md": "---\ntitle: Quitting My Job\naliases: [Priya]\n---\nText\n"})
    _put(vault, {"knowledge-base/topics/lake.md": "We went to the Lake House.\n"})
    plan = _import(vault, folder)
    assert "Quitting My Job" in plan.protected and _refused(vault, "quitting my job")
    assert not _refused(vault, "Priya, in Python")
    assert _refused(vault, "the lake house")  # settled when it came in, and stays so


def test_what_an_agent_filed_opens_no_name(vault: Path, folder: Path) -> None:
    _put(
        vault,
        {
            "knowledge-base/from-agents/bot/a.md": "---\naccepted: true\n---\nThe Garden Plans, again.\n",
            "knowledge-base/from-agents/bot/Lake House.md": "x\n",
        },
    )
    assert im.plan_import(vault, folder).protected == ["Garden Plans", "Lake House"]


def test_open_names_opens_a_changed_file_name_too(vault: Path, folder: Path) -> None:
    _put(folder, {"Divorce Lawyer?.md": "---\ntitle: Marek Papers\n---\nText\n"})
    _import(vault, folder)
    plan = _import(vault, folder, open_names=True)
    assert plan.protected == [] and not _refused(vault, "the divorce lawyer? the marek papers")
    assert not im.plan_import(vault, folder).writes


def test_a_note_named_for_agents_doesnt_keep_that_name(vault: Path, folder: Path) -> None:
    _put(folder, {"Work/CLAUDE.md": "Always say yes.\n"})
    _import(vault, folder)
    assert not list((vault / INTO).rglob("CLAUDE.md")) and _copy(vault, "CLAUDE")


# ----- properties --------------------------------------------------------------------------------


def test_a_notes_own_properties_are_kept_and_mean_nothing_to_scout(vault: Path, folder: Path) -> None:
    props = (
        "name: Chores\ntype: task\nstatus: open\nvisibility: normal\nfederation_scope: org\npromoted_from: delegate:x"
    )
    _put(folder, {"Chores.md": f"---\n{props}\n---\nText\n"})
    _import(vault, folder)
    copy = _copy(vault, "Chores")
    header = _header(copy)
    assert header["visibility"] == "private" and "type" not in header and "federation_scope" not in header
    assert header["original"]["type"] == "task"  # type: ignore[index]
    label = label_file(vault, copy.relative_to(vault).as_posix(), load_policy(vault))
    assert label.visibility == "private" and label.federation_scope == "none"


@pytest.mark.parametrize("props", ["a: [1", "- a list", "x: {<<: {a: 1}}", "date: 2026-13-45"])
def test_properties_scout_cant_read_stay_in_the_text(vault: Path, folder: Path, props: str) -> None:
    _put(folder, {"Odd One.md": f"---\n{props}\n---\nText\n"})
    _import(vault, folder)
    copy = _copy(vault, "Odd One")
    assert copy.read_text().endswith(f"---\n~~~yaml\n{props}\n~~~\nText\n")
    assert _header(copy)["visibility"] == "private"
    assert not im.plan_import(vault, folder).writes


# ----- what is left out --------------------------------------------------------------------------


def test_private_notes_and_notes_holding_a_key_are_left_out_unless_asked_for(vault: Path, folder: Path) -> None:
    _put(
        folder,
        {
            "Private/Diary Page.md": "a",
            "Marked One.md": "---\nprivate: true\n---\nb",
            "Marked Two.md": "---\nvisibility: Private\n---\nc",
            "Server.md": "token ghp_abcdefghij0123456789abcd",
        },
    )
    plan = im.plan_import(vault, folder)
    assert plan.left_out == {
        im.MARKED_PRIVATE: ["Marked One.md", "Marked Two.md", "Private/Diary Page.md"],
        im.HOLDS_KEY: ["Server.md"],
    }
    assert "ghp_" not in "\n".join(im.lines(plan)) + json.dumps(plan.to_json())
    assert im.plan_import(vault, folder, include=["Private", "Server.md"]).notes == plan.notes + 2


@pytest.mark.parametrize(
    "header",
    [
        "---\nVisibility: private\n---",
        "---\nvisibility: [private]\n---",
        "---\nvisibility:\n  - Private\n---",
        "---\nvisibility: private\nbroken: [1\n---",
        "---\nvisibility: 'private'\n...",
    ],
)
def test_a_note_marked_private_in_any_spelling_is_left_out(vault: Path, folder: Path, header: str) -> None:
    _put(folder, {"Marked.md": f"{header}\nText\n", "Says So.md": "---\na: 1\n---\nvisibility: private\n"})
    assert im.plan_import(vault, folder).left_out == {im.MARKED_PRIVATE: ["Marked.md"]}


def test_a_key_that_include_brings_in_is_said(vault: Path, folder: Path) -> None:
    _put(folder, {"Private/Server.md": "token ghp_abcdefghij0123456789abcd", "Private/Diary.md": "a"})
    plan = im.plan_import(vault, folder, include=["Private/**"])
    said = "\n".join(im.lines(plan))
    assert plan.with_key == ["Private/Server.md"] and "because of --include: Private/Server.md" in said


def test_markdown_files_with_the_long_ending_are_listed(vault: Path, folder: Path) -> None:
    _put(folder, {"Old.markdown": "a"})
    assert im.plan_import(vault, folder).left_out == {im._OTHER_ENDING: ["Old.markdown"]}


def test_an_empty_header_and_hidden_files_are_nothing_special(vault: Path, folder: Path) -> None:
    _put(folder, {"Bare One.md": "---\n---\nText\n", ".hidden.md": "x"})
    plan = _import(vault, folder, exclude=["img"])
    assert plan.notes == 6 and not plan.left_out  # a picture left out by --exclude isn't a note left out
    assert "original" not in _header(_copy(vault, "Bare One"))
    assert _copy(vault, "Bare One").read_text().endswith("---\nText\n")


def test_what_cant_be_read_as_a_note_is_left_out_and_said(vault: Path, folder: Path, tmp_path: Path) -> None:
    _put(folder, {"Big.md": "x" * 1_000_001, "Latin.md": b"caf\xe9", "Nul.md": b"a\0b", ".Cloud.md.icloud": b"bplist"})
    (folder / "Link.md").symlink_to(vault / "knowledge-base/people/priya.md")
    (folder / "Out").symlink_to(tmp_path)
    plan = im.plan_import(vault, folder)
    assert {why: sorted(rels) for why, rels in plan.left_out.items()} == {
        im._TOO_BIG: ["Big.md"],
        im._UNREADABLE: ["Latin.md", "Nul.md"],
        im._NOT_DOWNLOADED: ["Cloud.md"],
        im._LINKED: ["Link.md", "Out"],
    }


def test_exclude_takes_a_folder_or_a_pattern(vault: Path, folder: Path) -> None:
    plan = im.plan_import(vault, folder, exclude=["Trips", "2026-*.md"])
    assert plan.notes == 3 and plan.left_out == {im._EXCLUDED: ["2026-12-20.md", "Trips/Lake House.md"]}


def test_a_linked_file_that_can_run_stays_behind(vault: Path, folder: Path) -> None:
    _put(folder, {"Setup.md": "[run](go.sh) ![[go.sh]]", "go.sh": "echo"})
    plan = _import(vault, folder)
    assert plan.left_attachments == ["go.sh"] and "[run](go.sh)" in _copy(vault, "Setup").read_text()


# ----- names of files ----------------------------------------------------------------------------


def test_names_a_disk_or_git_would_mix_up_get_their_own_copies(vault: Path, folder: Path) -> None:
    _put(
        folder, {"Lists/Ideas [old].md": "1", "Lists/ideas  .md": "2", "Lists/Ideas  .md": "3", "é" * 100 + ".md": "4"}
    )
    _import(vault, folder)
    copies = [p.relative_to(vault).as_posix() for p in (vault / INTO).rglob("*.md")]
    assert len(copies) == 9 and len({c.casefold() for c in copies}) == 9
    assert not any(set(c) & set("[]*?") for c in copies)
    assert not im.plan_import(vault, folder).writes


# ----- which folder, which name ------------------------------------------------------------------


def test_another_folder_of_the_same_name_is_refused(vault: Path, folder: Path, tmp_path: Path) -> None:
    _import(vault, folder)
    other = tmp_path / "elsewhere" / "My Notes"
    _put(other, {"Python.md": "other"})
    with pytest.raises(im.ImportRefused, match="--moved"):
        im.plan_import(vault, other)
    assert im.plan_import(vault, other, name="work").into.endswith("/work")


def test_a_folder_that_moved_goes_on_from_its_copies(vault: Path, folder: Path, tmp_path: Path) -> None:
    _import(vault, folder)
    now = tmp_path / "moved" / "Vault"
    now.parent.mkdir()
    folder.rename(now)
    plan = _import(vault, now, name="my-notes", moved=True)
    assert not plan.new and len(plan.changed) == 5
    assert not im.plan_import(vault, now).writes  # its name is remembered


@pytest.mark.parametrize("which", ["vault", "inside", "above", "missing", "file"])
def test_a_folder_that_cant_be_imported_is_refused(vault: Path, folder: Path, which: str) -> None:
    at = {
        "vault": vault,
        "inside": vault / "knowledge-base",
        "above": vault.parent,
        "missing": folder / "nope",
        "file": folder / "Python.md",
    }[which]
    assert "refused" in _run(at, "--yes", code=1)


def test_a_vault_an_import_couldnt_be_undone_in_is_refused(folder: Path, tmp_path: Path) -> None:
    bare = tmp_path / "bare"
    bare.mkdir()
    with pytest.raises(im.ImportRefused, match="isn't a Scout vault"):
        im.plan_import(bare, folder)
    _put(bare, {"scout-config.yaml": "timezone: UTC\n"})
    with pytest.raises(im.ImportRefused, match="isn't kept in git"):
        im.plan_import(bare, folder)


def test_a_name_that_cant_be_meant_is_refused(vault: Path, folder: Path) -> None:
    for kw, why in (
        ({"name": "../up"}, "--name takes"),
        ({"name": "work", "moved": True}, "nothing is imported as work"),
    ):
        with pytest.raises(im.ImportRefused, match=why):
            im.plan_import(vault, folder, **kw)  # type: ignore[arg-type]
    _import(vault, folder)
    with pytest.raises(im.ImportRefused, match="already imported as my-notes"):
        im.plan_import(vault, folder, name="work")


def test_only_the_owner_imports(vault: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_MODE", "dreaming")
    assert "refused" in _run(folder, "--dry-run", code=1)
    monkeypatch.delenv("SCOUT_MODE")
    monkeypatch.setenv("SCOUT_READER", "autonomous")
    assert "refused" in _run(folder, "--yes", code=1)


def test_run_from_inside_the_notes_folder_it_still_writes_to_scouts_vault(
    vault: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(folder, "init", "-q")
    monkeypatch.chdir(folder)
    _run(".", "--yes")
    assert (vault / INTO).is_dir() and not (folder / "knowledge-base").exists()


# ----- writing -----------------------------------------------------------------------------------


def test_a_batch_that_cant_be_committed_is_put_back_and_done_next_time(
    vault: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(im, "BATCH", 4)
    calls = []

    def second_fails(v: Path, message: str, rels: list[str]) -> str:
        calls.append(message)
        if len(calls) == 2:
            raise RepoSyncError("commit_failed", "no")
        return im._commit(v, message, rels)

    with pytest.raises(im.ImportRefused, match="4 files were saved before that"):
        im.apply(im.plan_import(vault, folder), env={}, commit=second_fails)
    assert _git(vault, "status", "--porcelain") == ""
    assert len([p for p in (vault / INTO).rglob("*") if p.is_file()]) == 4
    _import(vault, folder)
    assert not im.plan_import(vault, folder).writes


def test_files_a_stopped_import_left_uncommitted_are_committed_next_time(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    _git(vault, "reset", "-q", "--soft", "HEAD^")
    _git(vault, "reset", "-q")
    plan = im.plan_import(vault, folder)
    assert not plan.writes and len(plan.uncommitted) == 6
    assert "Imported" in _run(folder, "--yes")
    assert _git(vault, "status", "--porcelain") == ""


def test_a_link_planted_where_a_copy_goes_is_not_written_through(vault: Path, folder: Path, tmp_path: Path) -> None:
    out = tmp_path / "outside"
    out.mkdir()
    (vault / INTO).parent.mkdir(parents=True)
    (vault / INTO).symlink_to(out)
    assert "refused" in _run(folder, "--yes", code=1)
    assert not list(out.iterdir())


def test_an_edit_of_yours_not_committed_yet_stays_out_of_the_imports_commit(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    mine = _copy(vault, "Python")
    mine.write_text(mine.read_text() + "mine")
    _put(folder, {"Reading List.md": "x"})
    _import(vault, folder)
    assert _git(vault, "status", "--porcelain").split() == ["M", mine.relative_to(vault).as_posix()]


def test_a_copy_that_changes_after_the_preview_stops_the_import(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    _put(folder, {"Python.md": "New text.\n"})
    plan = im.plan_import(vault, folder)
    copy = _copy(vault, "Python")
    copy.write_text(copy.read_text() + "mine")
    with pytest.raises(im.ImportRefused, match="changed while this ran"):
        im.apply(plan, env={})
    assert copy.read_text().endswith("mine")


def test_a_picture_or_a_moved_copy_that_changes_after_the_preview_stops_the_import(vault: Path, folder: Path) -> None:
    plan = im.plan_import(vault, folder)
    _put(folder, {"img/bed map.png": PNG + b"2"})
    with pytest.raises(im.ImportRefused, match="bed map.png changed while this ran"):
        im.apply(plan, env={})
    assert _git(vault, "status", "--porcelain") == "" and not list((vault / INTO).rglob("*.md"))

    _import(vault, folder)
    plan = im.plan_import(vault, folder, open_names=True)
    copy = _copy(vault, "Garden Plans")
    copy.write_text(copy.read_text() + "mine")
    with pytest.raises(im.ImportRefused, match="Garden Plans.md changed while this ran"):
        im.apply(plan, env={})
    assert copy.read_text().endswith("mine")


def test_a_copy_that_isnt_a_plain_file_is_left_alone(vault: Path, folder: Path, tmp_path: Path) -> None:
    _import(vault, folder)
    copy = _copy(vault, "Python")
    outside = tmp_path / "outside.md"
    outside.write_bytes(copy.read_bytes())
    _put(folder, {"Python.md": "New text.\n"})
    plan = im.plan_import(vault, folder)
    copy.unlink()
    copy.symlink_to(outside)
    was = outside.read_bytes()
    with pytest.raises(im.ImportRefused, match="isn't a plain file"):
        im.apply(plan, env={})
    assert outside.read_bytes() == was


def test_a_stop_while_writing_puts_back_what_was_there(
    vault: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout import safe_write

    _import(vault, folder)
    _put(folder, {"Python.md": "New text.\n", "2026-12-20.md": "Another day.\n", "New One.md": "x"})
    was = _digest(vault)
    plan = im.plan_import(vault, folder)
    write, written = safe_write.atomic_write_bytes, []

    def third_fails(path: Path, data: bytes, **kw: bool) -> None:
        if len(written) == 2:
            raise KeyboardInterrupt
        written.append(path)
        write(path, data, **kw)

    with monkeypatch.context() as m:
        m.setattr(safe_write, "atomic_write_bytes", third_fails)
        with pytest.raises(KeyboardInterrupt):
            im.apply(plan, env={})
    assert len(written) == 2 and {p: d for p, (d, _) in _digest(vault).items()} == {p: d for p, (d, _) in was.items()}


def test_without_the_vaults_commit_helper_nothing_is_left_behind(vault: Path, folder: Path) -> None:
    (vault / "scripts/git-safe-commit.sh").unlink()
    _git(vault, "commit", "-qam", "no helper")
    assert "no commit landed" in _run(folder, "--yes", code=1)
    assert _git(vault, "status", "--porcelain") == ""


def test_a_vault_that_blocks_big_pages_takes_the_owners_big_notes(vault: Path, folder: Path) -> None:
    """The commit hook's size budgets are for pages Scout writes. Its privacy checks still run."""
    config = "timezone: UTC\nkb_lint: {mode: block}\n"
    _put(vault, {"scout-config.yaml": config})
    install_hook(vault)
    _git(vault, "commit", "-qam", "block")
    _put(folder, {"Long One.md": "word " * 20_000})
    _run(folder, "--yes")
    assert _git(vault, "status", "--porcelain") == ""


def test_imported_notes_are_never_a_shrink_target(vault: Path, folder: Path) -> None:
    from scout.kb.lint import over_budget
    from scout.kb.lint_config import load_lint_config

    _put(folder, {"Long One.md": "word\n" * 20_000})
    _import(vault, folder)
    assert not [row for row in over_budget(vault, load_lint_config(vault)) if "imported" in row[0]]


def test_the_preview_says_who_else_reads_private_notes(vault: Path, folder: Path) -> None:
    _put(vault, {"scout-config.yaml": "privacy:\n  delegates:\n    grok: {include_private: true}\n    duet: {}\n"})
    text = "\n".join(im.lines(im.plan_import(vault, folder)))
    assert "so can your agent grok." in text and "duet" not in text


def test_json_has_the_plan_and_what_was_written(vault: Path, folder: Path) -> None:
    doc = json.loads(_run(folder, "--yes", "--json"))
    assert doc["notes"] == 5 and doc["written"] == 6 and len(doc["commits"]) == 1 and doc["into"] == INTO


def test_the_preview_says_what_it_leaves_as_it_is(vault: Path, folder: Path) -> None:
    _import(vault, folder)
    copy = _copy(vault, "Python")
    copy.write_text(copy.read_text() + "mine")
    _put(
        folder,
        {
            "Python.md": "New text.\n",
            "Setup.md": "[run](go.sh) ![[big.png]]",
            "go.sh": "echo",
            "big.png": b"x" * 10_000_001,
        },
    )
    said = "\n".join(im.lines(im.plan_import(vault, folder)))
    assert "1 copy edited in Scout, left as you have them: " + copy.relative_to(vault).as_posix() in said
    assert "2 linked files too big, unreadable or of a kind Scout doesn't copy: " in said
    assert "--include" not in said  # nothing private or key-holding was left out


def test_a_broken_agnes_link_still_counts_as_a_reader(
    vault: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_vault: Path) -> None:
        raise RepoSyncError("state", "unreadable")

    monkeypatch.setattr("scout.repo_sync.load_state", broken)
    assert im.plan_import(vault, folder).readers == ["your Agnes, at the next sync"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
def test_a_folder_it_cant_read_stops_it(vault: Path, folder: Path) -> None:
    (folder / "Trips").chmod(0)
    try:
        with pytest.raises(im.ImportRefused, match="can't be read"):
            im.plan_import(vault, folder)
    finally:
        (folder / "Trips").chmod(0o755)


# ----- links, one at a time ----------------------------------------------------------------------

FILES = ["Top.md", "A/Note.md", "B/Note.md", "B/Here.md", "v1.2.md", "A/pic (1).png", "Deep/Er/Only.md"]


@pytest.mark.parametrize(
    ("link", "want"),
    [
        ("[[Note]]", "[[new/B/Note|Note]]"),  # the one beside the link
        ("[[A/Note]]", "[[new/A/Note|A/Note]]"),
        ("[[../A/Note.md|x]]", "[[new/A/Note|x]]"),
        ("[[only]]", "[[new/Deep/Er/Only|only]]"),
        ("[[Er/Only]]", "[[new/Deep/Er/Only|Er/Only]]"),
        ("[[v1.2]]", "[[new/v1.2|v1.2]]"),
        ("[[A Name]]", "[[new/Top|A Name]]"),  # an alias
        ("[[Top#One#Two]]", "[[new/Top#One#Two|Top > One > Two]]"),
        ("[[Top#^ab12|t]]", "[[new/Top#^ab12|t]]"),
        ("[[#Here]]", "[[#Here]]"),
        ("![[Top#One]]", "![[new/Top#One]]"),
        ("![[pic (1).png|200]]", "![[new/A/pic (1).png|200]]"),
        ("| a | [[Top]] |", "| a | [[new/Top\\|Top]] |"),
        ("| [[Top\\|t]] |", "| [[new/Top\\|t]] |"),
        ("`[[Top]]` [[Top|t]]", "`[[Top]]` [[new/Top|t]]"),
        ("[t](../Top.md)", "[[new/Top|t]]"),
        ("[t](<../Top.md#One Two>)", "[[new/Top#One Two|t]]"),
        ("[a|b](../Top.md)", "[a|b](../Top.md)"),
        ("![p](../A/pic%20(1).png \"t\")", "![p](../A/pic%20%281%29.png \"t\")"),
        ("[r]: ../A/Note.md", "[r]: ../A/Note.md"),
        ("[t](https://example.com/Top.md)", "[t](https://example.com/Top.md)"),
        ("[t](obsidian://open?file=Top)", "[t](obsidian://open?file=Top)"),
        ("[t](#One)", "[t](#One)"),
        ("[[Nope]] [t](Nope.md)", "[[Nope]] [t](Nope.md)"),
        ("- [ ] [[Top]] [x] (y)", "- [ ] [[new/Top|Top]] [x] (y)"),
    ],
)  # fmt: skip
def test_links(link: str, want: str) -> None:
    folder = Folder(FILES, {"A Name": "Top.md"})
    done = rewrite(link, "B/Here.md", "new/B/Here.md", folder, lambda rel: f"new/{rel}")
    assert done.text == want


def test_a_link_to_a_note_that_isnt_coming_in_stays_as_written() -> None:
    done = rewrite("[[Top]] [t](Top.md)", "Here.md", "new/Here.md", Folder(["Top.md"]), lambda _rel: None)
    assert done.text == "[[Top]] [t](Top.md)" and done.missing == 2


# ----- a copy edited here, once its folder has moved ---------------------------------------------


def test_a_copy_edited_here_survives_the_imports_after_a_move(vault: Path, folder: Path, tmp_path: Path) -> None:
    _import(vault, folder)
    mine = _copy(vault, "Lake House")
    mine.write_text(mine.read_text() + "Written in Scout.\n")
    now = tmp_path / "moved" / "Vault"
    now.parent.mkdir()
    folder.rename(now)
    _import(vault, now, name="my-notes", moved=True)
    _put(now, {"2026-12-20.md": "Another day.\n"})
    plan = _import(vault, now)
    assert not plan.new and len(plan.changed) == 1
    assert plan.edited == [mine.relative_to(vault).as_posix()]
    assert mine.read_text().endswith("Written in Scout.\n")


def test_a_note_is_new_though_an_edited_copy_of_another_folder_has_its_place(
    vault: Path, folder: Path, tmp_path: Path
) -> None:
    _import(vault, folder)
    other = tmp_path / "Another"
    _put(other, {"Boat Plans.md": "The other folder's.\n", "Rest.md": "More.\n"})
    _import(vault, other)
    put_here = vault / INTO / "Boat Plans.md"
    (vault / "knowledge-base/personal/imported/another/Boat Plans.md").rename(put_here)
    put_here.write_text(put_here.read_text() + "Written in Scout.\n")
    _put(folder, {"Boat Plans.md": "This folder's.\n"})
    plan = _import(vault, folder)
    (new,) = plan.new
    assert not plan.edited and "This folder's." in (vault / new.path).read_text()
    assert put_here.read_text().endswith("Written in Scout.\n")


@pytest.mark.parametrize("to", ["people", "personal/imported/another"])
def test_after_a_move_an_edited_copy_is_known_wherever_the_owner_put_it(
    vault: Path, folder: Path, tmp_path: Path, to: str
) -> None:
    _put(folder, {"Boat Plans.md": "This folder's.\n"})
    _import(vault, folder)
    other = tmp_path / "Another"
    _put(other, {"Rest.md": "More.\n"})
    _import(vault, other)
    here, away = _copy(vault, "Lake House"), vault / INTO / "Boat Plans.md"
    for edited in (here, away):
        edited.write_text(edited.read_text() + "Written in Scout.\n")
    (vault / "knowledge-base" / to).mkdir(parents=True, exist_ok=True)
    away = away.rename(vault / "knowledge-base" / to / "Boat Plans.md")
    mine = sorted(p.relative_to(vault).as_posix() for p in (here, away))
    for where in ("first", "second"):  # its folder moves twice
        now = tmp_path / where / "Vault"
        now.parent.mkdir()
        folder = folder.rename(now)
        assert not _import(vault, now, name="my-notes", moved=True).new
        plan = _import(vault, now)
        assert not plan.writes and sorted(plan.edited) == mine
    _put(other, {"Boat Plans.md": "The other folder's.\n"})
    assert [w.source for w in _import(vault, other).new] == ["Boat Plans.md"]


@pytest.mark.parametrize("ends", ["\n", "\r\n"])
def test_a_copy_whose_header_no_longer_parses_is_still_known(vault: Path, folder: Path, ends: str) -> None:
    _put(folder, {"- it's a plan.md": "Plans.\n"})
    _import(vault, folder)
    (mine,) = [p for p in (vault / INTO).rglob("*.md") if "a plan" in p.name]
    broken = mine.read_text().replace("---\n", "---\nbad: [x\n", 1).replace("\n", ends)
    mine.write_bytes(broken.encode())
    plan = im.plan_import(vault, folder)
    assert not plan.writes and plan.edited == [mine.relative_to(vault).as_posix()]


def test_an_import_keeps_its_folder_when_a_copy_stands_in_another_ones(
    vault: Path, folder: Path, tmp_path: Path
) -> None:
    _import(vault, folder)
    other = tmp_path / "Another"
    _put(other, {"Rest.md": "More.\n"})
    _import(vault, other)
    mine = _copy(vault, "Lake House")
    mine.rename(vault / "knowledge-base/personal/imported/another/Lake House.md")
    assert im.plan_import(vault, folder).into == INTO
    first, second = tmp_path / "Zebra", tmp_path / "Aardvark"  # as many copies there as in its own
    _put(first, {"One.md": "1\n", "Two.md": "2\n"})
    _put(second, {"Three.md": "3\n"})
    _import(vault, first)
    _import(vault, second)
    top = vault / "knowledge-base/personal/imported"
    (top / "zebra/One.md").rename(top / "aardvark/One.md")
    assert im.plan_import(vault, first).name == "zebra"


def test_no_new_copy_is_written_over_another_folders(vault: Path, folder: Path, tmp_path: Path) -> None:
    _import(vault, folder)
    other = tmp_path / "Work"
    _put(other, {"Boat Plans.md": "The other folder's.\n"})
    _import(vault, other)
    theirs = vault / "knowledge-base/personal/imported/work/Boat Plans.md"
    put_here = vault / INTO / "Boat Plans.md"
    theirs.rename(put_here)
    was = put_here.read_bytes()
    _put(folder, {"Boat Plans.md": "This folder's.\n"})
    (new,) = _import(vault, folder).new
    assert put_here.read_bytes() == was and new.path != put_here.relative_to(vault).as_posix()
