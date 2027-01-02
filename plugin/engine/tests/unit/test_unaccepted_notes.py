"""A scheduled run never learns of an agent's note the owner hasn't accepted: not its text, title, path or a link to it.

Each surface is asked twice: the owner's answer shows the note, the run's holds no trace of it. A name or path the
caller typed is echoed back by some commands, so those are compared with the answer for a note that doesn't exist.
"""

from __future__ import annotations

import ast
import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner, Result

import scout
from scout.cli import app
from scout.kb import agent_git, agent_query, note_index, outbound, privacy, relate_backend
from scout.kb import read as kb_read
from scout.kb.ontology import KnowledgeGraph, clear_frontmatter_cache
from scout.kb.unaccepted import names_one, unaccepted_keys, unaccepted_paths
from scout.repo_sync import RepoSyncError

from . import unaccepted_vault_helpers as uv
from .privacy_vault_helpers import build_privacy_vault, commit_files, git
from .test_hooks_kb_read_gate import _decision, _denied, _payload, _sh
from .unaccepted_vault_helpers import BROKEN, FOLDER, LINKED, NAMED, NOTE, STEM, TITLE, pre_session, traces

SCOUT = Path(scout.__file__).parent
runner = CliRunner()


@pytest.fixture
def unaccepted_vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    return uv.build_unaccepted_vault(tmp_path)


@pytest.fixture
def named_vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    return uv.build_unaccepted_vault(tmp_path, named=True)


def ask(vault: Path, *args: str, owner: bool = False) -> Result:
    env = uv.owner_env(vault) if owner else uv.run_env(vault)
    return runner.invoke(app, [*args, "--repo", str(vault)] if args[0] == "kb" else [*args], env=env)


# ----- the kb commands ---------------------------------------------------------------

# Every `scoutctl kb` command that prints note text, titles, paths or links, with the owner seeing the note in each.
LISTING: list[list[str]] = [
    ["kb", "search", uv.PHRASE],
    ["kb", "search", "quokka", "-i"],
    ["kb", "files"],
    ["kb", "files", "--glob", "knowledge-base/from-agents/**"],
    ["kb", "delta", "--since", "2d"],
    ["kb", "export", "--format", "jsonl", "--no-body"],  # a normal note's own text is the owner's, links included
    ["kb", "backlinks", LINKED],
    ["kb", "neighbors", "widget", "--ranked"],
    ["kb", "lint", "--report"],
    ["repo", "preview", "--paths"],
]
# Commands over the same notes that don't name an agent's note to anybody: none is an entity, a project or a gap.
QUIET: list[list[str]] = [
    ["kb", "query"],
    ["kb", "link-gaps"],
    ["kb", "structure"],
    ["kb", "via", "widget", "person"],
    ["kb", "usage"],
    ["kb", "stats"],
]


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("command", [*LISTING, *QUIET], ids=" ".join)
def test_no_kb_command_shows_a_run_the_note(unaccepted_vault: Path, command: list[str], as_json: bool) -> None:
    if as_json and command[1] in ("lint", "export"):
        pytest.skip("prints one form only")
    command = [*command, "--json"] if as_json else command
    assert ask(unaccepted_vault, "kb", "read", NOTE, owner=True).exit_code == 0  # a read `kb usage` could report
    owner, run = ask(unaccepted_vault, *command, owner=True), ask(unaccepted_vault, *command)
    assert (owner.exit_code, run.exit_code) == (0, 0), run.output
    assert bool(traces(owner.output)) == (command[:2] not in [c[:2] for c in QUIET])
    assert traces(run.output) == []


@pytest.mark.parametrize("command", [["read"], ["stat"], ["classify"], ["backlinks"]], ids=" ".join)
def test_a_path_the_run_already_has_gives_it_nothing(unaccepted_vault: Path, command: list[str]) -> None:
    """It is refused, in the words a caller gets for any file it may not see, and nothing but the path comes back."""
    run = ask(unaccepted_vault, "kb", *command, NOTE)
    assert traces(run.output.replace(NOTE, "")) == []
    if command != ["backlinks"]:
        assert "denied" in run.output or "not visible to autonomous" in run.output


def test_validate_quotes_the_broken_note_to_the_owner_only(unaccepted_vault: Path) -> None:
    owner, run = ask(unaccepted_vault, "kb", "validate", owner=True), ask(unaccepted_vault, "kb", "validate")
    assert BROKEN in owner.output
    assert traces(run.output) == []
    assert "topics/misc/broken.md" in run.output  # any other note's parse error is still reported


@pytest.mark.parametrize(
    "command",
    [
        ["related", "{}"],
        ["traverse", "{}"],
        ["neighbors", "{}"],
        ["path", "gadget", "{}"],
        ["paths", "gadget", "{}"],
        ["entity", "{}"],
        ["name-lookup", "{}"],
        ["resolve", "{}"],
    ],
    ids=" ".join,
)
def test_the_title_answers_like_one_nobody_uses(named_vault: Path, command: list[str]) -> None:
    def answer(name: str) -> tuple[int, str]:
        run = ask(named_vault, "kb", *(a.format(name) for a in command))
        return run.exit_code, run.output.replace(name, "NAME")

    assert answer(TITLE) == answer("Wombat title")


@pytest.mark.parametrize(
    "command",
    [["related", "gadget"], ["traverse", "gadget"], ["neighbors", "gadget"], ["export"], ["validate"]],
    ids=" ".join,
)
def test_a_link_by_title_is_not_passed_on(named_vault: Path, command: list[str]) -> None:
    """An owner's note may link to the research note by title. What the graph makes of that link names the note, so a
    run doesn't get it; a link to nothing at all stays, as in any vault."""
    owner, run = ask(named_vault, "kb", *command, owner=True), ask(named_vault, "kb", *command)
    assert owner.exit_code == run.exit_code
    assert TITLE in owner.output
    assert traces(run.output) == []
    assert "Nobody wrote this" in run.output


def test_the_export_drops_a_link_by_title_and_keeps_the_rest(named_vault: Path) -> None:
    def targets(owner: bool) -> set[str]:
        out = ask(named_vault, "kb", "export", "--format", "jsonl", owner=owner)
        assert out.exit_code == 0, out.output
        rows = [json.loads(line) for line in out.output.splitlines()]
        return {r["dst"] for r in rows if r["kind"] == "edge" and r["src"] == NAMED} | {
            r["key"] for r in rows if r["kind"] == "node"
        }

    owner, run = targets(True), targets(False)
    assert NOTE in owner and f"unresolved:{TITLE}" in owner
    assert owner - run == {NOTE, BROKEN, f"unresolved:{TITLE}"}
    assert {"unresolved:Nobody wrote this", "unresolved:Nobody linked this"} <= run


# How a generated note's frontmatter spells a title no one-line reading gets whole: wrapped, escaped, in a list.
SPELLINGS: dict[str, dict[str, Any]] = {
    "wrapped title": {"title": "Quokka habitats " + "in the western reserves " * 5 + "over a year"},
    "escaped title": {"title": "Quokka à la carte, café édition"},
    "wrapped name": {"name": "Quokka habitats " + "in the western reserves " * 5 + "over a year"},
    "escaped alias": {"title": "Plain", "aliases": ["Quokka Ünïcode"]},
    "escaped aka": {"title": "Plain", "aka": "Quokka Ünïcode"},
    "hash": {"title": "Quokka #2"},
}


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_a_link_by_a_title_yaml_respelled_is_not_passed_on(unaccepted_vault: Path, spelling: str) -> None:
    fields = SPELLINGS[spelling]
    title = next(t for v in fields.values() for t in ([v] if isinstance(v, str) else v) if "Quokka" in t)
    written = yaml.safe_dump(fields)
    (unaccepted_vault / NOTE).write_text(f"---\n{written}---\n\nNo heading here.\n", encoding="utf-8")
    (unaccepted_vault / NAMED).parent.mkdir(parents=True)
    gadget = {"name": "gadget", "type": "project", "status": "active"}
    gadget["relationships"] = [{"type": "depends_on", "target": f"[[{title}]]"}]  # type: ignore[assignment]
    text = f"---\n{yaml.safe_dump(gadget, allow_unicode=True)}---\n\nSee [[{title}]].\n"
    (unaccepted_vault / NAMED).write_text(text, encoding="utf-8")
    commit_files(unaccepted_vault, "respelled", NOTE, NAMED)
    for command in (["related", "gadget"], ["export", "--format", "jsonl", "--no-body"], ["validate"]):
        owner, run = ask(unaccepted_vault, "kb", *command, owner=True), ask(unaccepted_vault, "kb", *command)
        assert owner.exit_code == run.exit_code, command
        assert traces(owner.output), command
        assert traces(run.output) == [], command


@pytest.mark.parametrize(
    ("title", "link"),
    [("Отчёт о вомбатах", "отчет о вомбатах"), ("Žlutý vombat", "ZLUTY VOMBAT"), ("顧客 会議", "顧客-会議")],
)
def test_a_title_in_any_script_is_known_however_a_link_writes_it(unaccepted_vault: Path, title: str, link: str) -> None:
    text = f"---\n{yaml.safe_dump({'title': title}, allow_unicode=True)}---\n\nNo heading here.\n"
    (unaccepted_vault / NOTE).write_text(text, encoding="utf-8")
    keys = unaccepted_keys(unaccepted_vault, "autonomous")
    assert names_one(link, keys) and names_one(f"{link}#Part|other", keys)
    assert not names_one("Другая заметка", keys)


# Ends that keep a header from loading: it holds itself, has a list as a key, a merge key, broken YAML, no close.
UNREADABLE = {
    "itself": "self: &r [*r]\n---\n",
    "list as a key": "k: !!pairs [[a]: 1]\n---\n",
    "merge key": "b: &b {x: 1}\n<<: *b\n---\n",
    "broken": "x: [1, 2\n---\n",
    "never closed": "",
}


@pytest.mark.parametrize("end", UNREADABLE)
@pytest.mark.parametrize("spelling", SPELLINGS)
def test_a_header_that_cant_be_read_still_gives_its_names(unaccepted_vault: Path, spelling: str, end: str) -> None:
    fields = SPELLINGS[spelling]
    title = next(t for v in fields.values() for t in ([v] if isinstance(v, str) else v) if "Quokka" in t)
    text = f"---\n{yaml.safe_dump(fields)}{UNREADABLE[end]}"
    (unaccepted_vault / NOTE).write_text(text, encoding="utf-8")
    assert names_one(title, unaccepted_keys(unaccepted_vault, "autonomous"))


def test_a_list_or_map_is_no_name() -> None:
    from scout.kb.unaccepted import _declared_names

    doubling = "".join(f"a{n}: &a{n} [*a{n - 1}, *a{n - 1}]\n" for n in range(1, 41))
    text = f"---\na0: &a0 [x]\n{doubling}aliases: [*a40, Quokka, {{a: 1}}]\n---\n"
    assert _declared_names(text) == ["Quokka"]


def test_a_delegates_export_still_drops_an_edge_to_an_unknown_end(named_vault: Path) -> None:
    """Its graph has none; one that turned up would name something the delegate can't see."""
    from scout.kb import export_jsonl

    config = named_vault / "scout-config.yaml"
    settings = yaml.safe_load(config.read_text(encoding="utf-8"))
    settings["privacy"]["delegates"] = {"phone-app": {"include_private": True}}
    config.write_text(yaml.safe_dump(settings), encoding="utf-8")
    for reader in ("delegate:phone-app", "elsewhere", "autonomous"):
        graph = KnowledgeGraph(
            schema_path=str(named_vault / "knowledge-base/ontology/schema.yaml"),
            kb_root=str(named_vault / "knowledge-base"),
            reader=reader,
            vault=named_vault,
        )
        graph.load()
        graph.relationships.append({"source": "widget", "target": "Hidden plan", "type": "depends_on"})
        exported = json.dumps(export_jsonl.build_property_graph(named_vault, reader=reader, graph=graph).edges)
        assert "widget.md" in exported, reader
        assert ("Hidden plan" in exported) == (reader == "autonomous"), reader


def test_the_owner_still_finds_it(unaccepted_vault: Path) -> None:
    for command in (
        ["search", uv.PHRASE],
        ["files"],
        ["read", NOTE],
        ["delta", "--since", "2d"],
        ["backlinks", LINKED],
    ):
        out = ask(unaccepted_vault, "kb", *command, owner=True).output
        assert "[from-agent" in out and traces(out), command


def test_the_owner_is_told_whether_the_note_is_accepted(unaccepted_vault: Path) -> None:
    from scout.hooks.kb_read_label import label_context

    def told() -> list[str]:
        read = ask(unaccepted_vault, "kb", "read", NOTE, owner=True).output
        diff = ask(unaccepted_vault, "kb", "delta", "--since", "HEAD~1", "--diff", owner=True).output
        call = {"tool_name": "Read", "tool_input": {"file_path": str(unaccepted_vault / NOTE)}}
        hook = label_context({**call, "cwd": str(unaccepted_vault)}, reader="owner") or ""
        return [read, diff, hook]

    for text, words in zip(told(), ["not accepted by"] * 2 + ["hasn't accepted"], strict=True):
        assert words in text and "wrote and the owner accepted" not in text
    uv.accept(unaccepted_vault)
    git(unaccepted_vault, "rm", "-q", BROKEN)
    commit_files(unaccepted_vault, "inbox: reviewed", NOTE)
    read, _diff, hook = told()
    assert "wrote and the owner accepted" in read and "wrote and the owner accepted" in hook


def test_a_run_sees_the_note_once_accepted(unaccepted_vault: Path) -> None:
    uv.accept(unaccepted_vault)
    commit_files(unaccepted_vault, "inbox: accepted", NOTE)
    for command in (["search", uv.PHRASE], ["read", NOTE], ["backlinks", LINKED], ["export", "--format", "jsonl"]):
        run = ask(unaccepted_vault, "kb", *command)
        assert run.exit_code == 0 and uv.HEX in run.output, command
        assert uv.BROKEN_HEX not in run.output, command


def test_a_run_cannot_edit_the_note(unaccepted_vault: Path) -> None:
    before = (unaccepted_vault / NOTE).read_bytes()
    ops = json.dumps([{"op": "replace", "old": uv.PHRASE, "new": "x"}])
    run = runner.invoke(
        app,
        ["kb", "edit", NOTE, "--ops", "-", "--repo", str(unaccepted_vault)],
        input=ops,
        env=uv.run_env(unaccepted_vault),
    )
    assert run.exit_code == 3, run.output
    assert "not visible to autonomous" in run.output
    assert (unaccepted_vault / NOTE).read_bytes() == before


def test_a_run_cannot_list_the_notes_words_with_the_lossless_check(unaccepted_vault: Path) -> None:
    git(unaccepted_vault, "rm", "-q", NOTE)
    command = ("kb", "lint", "--lossless-rev", "HEAD", "--lossless-path", f"./{NOTE}")
    owner, run = ask(unaccepted_vault, *command, owner=True), ask(unaccepted_vault, *command)
    assert (owner.exit_code, run.exit_code) == (1, 3), run.output
    assert "missing: [[linked]]" in owner.output
    assert run.output == f"--lossless-path: ./{NOTE} is not visible to autonomous\n"


@pytest.mark.parametrize("rel", [NOTE, FOLDER, ".scout-inbox/agents/agnes/note.md", LINKED, "knowledge-base/none.md"])
@pytest.mark.parametrize("accepted", [False, True])
def test_the_lossless_check_covers_the_notes_git_show_shows(unaccepted_vault: Path, rel: str, accepted: bool) -> None:
    proposed = unaccepted_vault / ".scout-inbox/agents/agnes/note.md"
    proposed.parent.mkdir(parents=True)
    proposed.write_text(uv.NOTE_TEXT, encoding="utf-8")
    git(unaccepted_vault, "add", "-f", "--", str(proposed))
    if accepted:
        uv.accept(unaccepted_vault)
        git(unaccepted_vault, "add", "--", NOTE)
    git(unaccepted_vault, "commit", "-qm", "both")
    shown = ask(unaccepted_vault, "kb", "git", "show", rel)
    checked = ask(unaccepted_vault, "kb", "lint", "--lossless-rev", "HEAD", "--lossless-path", rel)
    assert (checked.exit_code == 3) == (shown.exit_code == 3), (shown.output, checked.output)
    assert (checked.exit_code in (0, 1)) == (shown.exit_code == 0), (shown.output, checked.output)


def test_the_lossless_check_judges_the_revision_it_compares(unaccepted_vault: Path) -> None:
    uv.accept(unaccepted_vault)
    git(unaccepted_vault, "commit", "-qam", "accepted")
    now, before = (
        ask(unaccepted_vault, "kb", "lint", "--lossless-rev", rev, "--lossless-path", NOTE)
        for rev in ("HEAD", "HEAD~1")
    )
    assert (now.exit_code, before.exit_code) == (0, 3), (now.output, before.output)


def test_the_lossless_check_says_a_revision_is_missing(unaccepted_vault: Path) -> None:
    run = ask(unaccepted_vault, "kb", "lint", "--lossless-rev", "no-such", "--lossless-path", LINKED)
    assert (run.exit_code, run.output) == (2, "--lossless-path: no commit no-such\n")


# ----- the vault's history -----------------------------------------------------------


def _paths_of(vault: Path, *, owner: bool = False) -> list[list[str]]:
    out = ask(vault, "kb", "delta", "--since", "2d", "--json", owner=owner)
    assert out.exit_code == 0, out.output
    return [[p["path"] for p in c["paths"]] for c in json.loads(out.stdout)]


def test_delta_hides_a_declined_note_and_an_accepted_one_before_its_acceptance(unaccepted_vault: Path) -> None:
    git(unaccepted_vault, "rm", "-q", BROKEN)
    uv.accept(unaccepted_vault)
    commit_files(unaccepted_vault, "inbox: reviewed", NOTE)
    assert [NOTE, BROKEN] in _paths_of(unaccepted_vault, owner=True)  # the owner sees both commits whole
    assert [p for paths in _paths_of(unaccepted_vault) for p in paths if FOLDER in p] == [NOTE]  # its acceptance only


def test_a_private_note_does_not_mask_an_unaccepted_version(unaccepted_vault: Path) -> None:
    """The label listed is the private one of then and now, whichever of the two is the unaccepted one."""
    path = unaccepted_vault / NOTE
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("title: ", "visibility: private\ntitle: "), encoding="utf-8")
    uv.accept(unaccepted_vault)
    commit_files(unaccepted_vault, "inbox: accepted", NOTE)
    path.write_text(text, encoding="utf-8")  # not accepted any more
    assert not any(NOTE in paths for paths in _paths_of(unaccepted_vault))
    assert any(NOTE in paths for paths in _paths_of(unaccepted_vault, owner=True))


# ----- what a sync would upload --------------------------------------------------------


def _preview(vault: Path, *, owner: bool = False, depth: int = 2) -> dict[str, Any]:
    out = ask(vault, "repo", "preview", "--paths", "--json", "--depth", str(depth), owner=owner)
    assert out.exit_code == 0, out.output
    return dict(json.loads(out.stdout))


@pytest.mark.parametrize("on_disk", ["as committed", "renamed", "deleted", "accepted", "folder gone"])
def test_the_upload_preview_counts_a_committed_note_without_naming_it(unaccepted_vault: Path, on_disk: str) -> None:
    """The preview lists HEAD, so what the disk says now can't clear a note that HEAD holds unaccepted."""
    note = unaccepted_vault / NOTE
    if on_disk == "renamed":
        note.rename(note.with_name("other.md"))
    elif on_disk == "deleted":
        note.unlink()
    elif on_disk == "accepted":
        uv.accept(unaccepted_vault)
    elif on_disk == "folder gone":
        shutil.rmtree(unaccepted_vault / "knowledge-base" / "from-agents")
    owner, run = _preview(unaccepted_vault, owner=True), _preview(unaccepted_vault)
    assert set(owner.pop("paths")) - set(run.pop("paths")) == {NOTE, BROKEN}
    assert run == owner  # every count, the two notes included
    assert traces(json.dumps(run)) == []


def test_the_upload_preview_names_an_accepted_note_until_it_is_taken_back(unaccepted_vault: Path) -> None:
    before = (unaccepted_vault / NOTE).read_text(encoding="utf-8")
    uv.accept(unaccepted_vault)
    commit_files(unaccepted_vault, "inbox: accepted", NOTE)
    assert NOTE in _preview(unaccepted_vault)["paths"]
    (unaccepted_vault / NOTE).write_text(before, encoding="utf-8")
    assert NOTE not in _preview(unaccepted_vault)["paths"]
    assert NOTE in _preview(unaccepted_vault, owner=True)["paths"]


def test_the_upload_preview_names_no_folder_below_the_agents(unaccepted_vault: Path) -> None:
    """A folder in there is the agent's words too: in the counts by folder, and where a name looks like trading."""
    nested = f"{FOLDER}/quokka trading/{STEM}.md"
    (unaccepted_vault / nested).parent.mkdir()
    (unaccepted_vault / nested).write_text(uv.NOTE_TEXT, encoding="utf-8")
    commit_files(unaccepted_vault, "nested", nested)
    owner, run = (_preview(unaccepted_vault, owner=o, depth=9) for o in (True, False))
    assert f"{FOLDER}/quokka trading/**" in owner["trading_unconfirmed"]
    assert traces(json.dumps(owner["by_folder"]))
    assert traces(json.dumps(run)) == []
    assert run["by_folder"]["knowledge-base/from-agents"] == 3
    assert run["total"] == owner["total"] == sum(run["by_folder"].values())


# ----- pre-built run inputs ------------------------------------------------------------


@pytest.mark.parametrize("kind", ["research", "dreaming", "briefing"])
def test_pre_session_data_holds_neither_text_nor_title(
    named_vault: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    with (named_vault / "scout-config.yaml").open("a", encoding="utf-8") as fh:
        fh.write("\nkb:\n  precompute_graph_context: true\n")
    assert traces(ask(named_vault, "kb", "related", "gadget", owner=True).output)
    # The file is the next run's input whoever writes it, so the owner's own command leaves the note out as well.
    for owner in (False, True):
        written = pre_session(named_vault, monkeypatch, owner=owner, kind=kind)
        assert traces(written) == []
        assert "knowledge-base/projects/widget/widget.md" in written


def test_pre_session_data_fails_closed_without_labels(unaccepted_vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no labels a run still gets its other notes, marked private; the folder's never."""
    other = unaccepted_vault / "knowledge-base" / "From-Agents-2"  # a folder of the owner's own, near in name
    other.mkdir()
    (other / "mine.md").write_text("Last updated: May 1, 2026\n", encoding="utf-8")

    def fail(*_: Any, **__: Any) -> None:
        raise OSError("no labels")

    monkeypatch.setattr(kb_read, "all_labels", fail)
    run = pre_session(unaccepted_vault, monkeypatch)
    assert traces(run) == []
    assert "knowledge-base/From-Agents-2/mine.md" in run


@pytest.mark.parametrize("folder", ["from-agents", "From-Agents"])
def test_no_run_input_lists_the_folder_however_it_is_spelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    from scout.hooks import kb_pre_filter

    vault = build_privacy_vault(tmp_path)
    note = vault / "knowledge-base" / folder / "agnes" / f"{STEM}.md"
    note.parent.mkdir(parents=True)
    note.write_text(uv.NOTE_TEXT, encoding="utf-8")
    assert traces(pre_session(vault, monkeypatch)) == []
    for key, value in uv.run_env(vault).items():
        monkeypatch.setenv(key, value)
    assert kb_pre_filter.run(session_type="research") is not None
    ranked = (vault / ".scout-cache" / "kb-filter.md").read_text(encoding="utf-8")
    assert "widget.md" in ranked
    assert traces(ranked) == []


def test_the_folder_in_another_letter_case_holds_agents_text_to_every_caller(tmp_path: Path) -> None:
    """In ``From-Agents/`` as in ``from-agents/``: an unpromoted note is no graph entity, its name is no private
    term, and its published label is marked as an agent's."""
    clear_frontmatter_cache()
    vault = build_privacy_vault(tmp_path)
    folder = vault / "knowledge-base" / "From-Agents" / "agnes"
    folder.mkdir(parents=True)
    head = "---\nname: {}\ntype: project\nvisibility: private\n"
    (folder / "short.md").write_text(head.format("Quokka short") + "---\nBody\n", encoding="utf-8")
    # Its frontmatter closes past the classifier's window, so only the graph, which reads it whole, gets a name.
    pad = f"notes: {'x' * privacy.HEAD_BYTES}\n"
    (folder / "long.md").write_text(head.format("Quokka long") + pad + "---\nBody\n", encoding="utf-8")
    (folder / "promoted.md").write_text(
        head.format("Quokka promoted") + "promoted_from: delegate:agnes\n---\nBody\n", encoding="utf-8"
    )

    graph = KnowledgeGraph(str(SCOUT / "kb" / "schema.yaml"), str(vault / "knowledge-base"), vault=vault).load()
    assert [name for name in graph.entities if name.startswith("Quokka")] == ["Quokka promoted"]

    labels = {rel: label for rel, label in kb_read.visible_files(vault, "owner") if "/From-Agents/" in rel}
    assert [Path(rel).name for rel in sorted(labels)] == ["long.md", "promoted.md", "short.md"]
    for rel, label in labels.items():
        assert privacy.from_agent(label.to_json()) == "[from-agent] ", rel

    for name, named in (("short.md", False), ("promoted.md", True)):
        rel = f"knowledge-base/From-Agents/agnes/{name}"
        note = outbound.note_from_text(rel, (folder / name).read_text("utf-8"))
        assert any(t.startswith("Quokka") for t in note.terms) is named, rel


def test_a_path_under_the_folder_needs_a_label_to_be_listed() -> None:
    from scout.scripts.session_context_kb import _visibility

    assert _visibility(NOTE, {}, True) is None
    assert _visibility(NOTE, {NOTE: "private"}, True) == "private"
    assert _visibility(LINKED, {}, True) == "private"
    assert _visibility(LINKED, {}, False) is None


def test_the_lab_list_does_not_name_the_note(named_vault: Path) -> None:
    for command in (["lab", "list", "--json"], ["lab", "migration", "sources", "--json"]):
        out = ask(named_vault, *command)
        assert out.exit_code == 0, out.output
        assert traces(out.output) == []


def test_a_lab_experiment_cannot_open_the_note(unaccepted_vault: Path) -> None:
    from scout.lab import runner as lab_runner

    uv.accept(unaccepted_vault)
    text = (unaccepted_vault / NOTE).read_text(encoding="utf-8")
    (unaccepted_vault / NOTE).write_text(text.replace("title: ", "visibility: normal\ntitle: "), encoding="utf-8")

    def denied() -> list[str]:
        files, folders = lab_runner._deny_reads(unaccepted_vault, str(unaccepted_vault / "nowhere"))
        return [p.relative_to(unaccepted_vault).as_posix() for p in [*files, *folders]]

    def covers(rel: str) -> bool:
        return any(rel == d or rel.startswith(f"{d}/") for d in denied())

    assert not covers(NOTE) and covers(BROKEN)
    (unaccepted_vault / NOTE).write_text(text.replace("accepted_at: 2026", "was: 2026"), encoding="utf-8")
    assert covers(NOTE)


# ----- the agent verbs, and reports that name notes ---------------------------------------


def test_the_query_verbs(named_vault: Path) -> None:
    def said(reader: str) -> dict[str, str]:
        answers = {
            "links from": agent_query.links(named_vault, reader, NAMED, 50),
            "links to": agent_query.links(named_vault, reader, LINKED, 50),
        }
        return {
            k: json.dumps({key: v for key, v in (a.results or {}).items() if key != "note"}) for k, a in answers.items()
        }

    owner, run = said("owner"), said("autonomous")
    assert all(traces(text) for text in owner.values())
    assert {k: traces(text) for k, text in run.items()} == {"links from": [], "links to": []}
    assert "Nobody linked this" in run["links from"]


def test_kb_shares_does_not_list_the_note(unaccepted_vault: Path) -> None:
    config = unaccepted_vault / "scout-config.yaml"
    config.write_text(
        config.read_text(encoding="utf-8")
        + "  federation:\n    enabled: true\n  federation_defaults:\n"
        + "    - {glob: 'knowledge-base/**', scope: org}\n",
        encoding="utf-8",
    )
    owner, run = ask(unaccepted_vault, "kb", "shares", owner=True), ask(unaccepted_vault, "kb", "shares")
    assert (owner.exit_code, run.exit_code) == (0, 0), run.output
    assert traces(owner.output)
    assert traces(run.output) == []
    assert LINKED in json.dumps(json.loads(ask(unaccepted_vault, "kb", "shares", "--json").stdout))


def test_the_privacy_report_does_not_name_the_note(unaccepted_vault: Path) -> None:
    text = (unaccepted_vault / NOTE).read_text(encoding="utf-8")
    (unaccepted_vault / NOTE).write_text(text.replace("title: ", "visibility: secret\ntitle: "), encoding="utf-8")
    command = ("bootstrap", "privacy-migrate", "--json")
    owner, run = ask(unaccepted_vault, *command, owner=True), ask(unaccepted_vault, *command)
    assert (owner.exit_code, run.exit_code) == (0, 0), run.output
    assert NOTE in json.loads(owner.stdout)["visibility_values"]
    assert traces(run.output) == []
    assert json.loads(owner.stdout)["accepted"] == json.loads(run.stdout)["accepted"]


# ----- caches --------------------------------------------------------------------------


def test_owner_and_run_never_share_a_cached_graph() -> None:
    assert relate_backend.reader_slot("owner") != relate_backend.reader_slot("autonomous")


@pytest.mark.parametrize("first", ["owner", "autonomous"])
def test_a_stored_graph_is_only_the_owners(named_vault: Path, monkeypatch: pytest.MonkeyPatch, first: str) -> None:
    """Asked outside a run, where the owner's note index answers, `--reader autonomous` gets its own graph."""
    from .test_cli_kb_read import _settle

    monkeypatch.delenv("SCOUT_MODE", raising=False)
    monkeypatch.delenv("SCOUT_READER", raising=False)
    monkeypatch.setattr(note_index, "in_a_run", lambda env=None: False)
    _settle(named_vault)

    def related(reader: str) -> str:
        clear_frontmatter_cache()
        graph = kb_read.load_graph(named_vault, reader)
        return json.dumps([graph.relationships, graph.parse_errors], default=str)

    order = [first, "autonomous" if first == "owner" else "owner"]
    for _ in range(3):  # the third load is the one a stored graph answers
        for reader in order:
            assert bool(traces(related(reader))) == (reader == "owner"), reader


def test_the_privacy_index_keeps_no_title(unaccepted_vault: Path) -> None:
    from .test_cli_kb_read import _settle

    _settle(unaccepted_vault)
    assert ask(unaccepted_vault, "kb", "related", "widget", owner=True).exit_code == 0
    index = (unaccepted_vault / ".scout-cache" / kb_read.INDEX_FILENAME).read_text(encoding="utf-8")
    assert NOTE in index
    assert "quokka" not in index.lower()


# ----- the helper, and a vault without such notes --------------------------------------------


def test_what_the_helper_hides(named_vault: Path) -> None:
    assert unaccepted_paths(named_vault, "autonomous") == {NOTE, BROKEN}
    assert unaccepted_paths(named_vault, "owner") == frozenset()
    keys = unaccepted_keys(named_vault, "autonomous")
    assert all(names_one(t, keys) for t in (TITLE, "quokka TITLE", "Quokka alias", STEM, f"agnes/{STEM}", NOTE))
    assert not any(names_one(t, keys) for t in ("", "linked", "widget", "Nobody wrote this"))
    assert unaccepted_keys(named_vault, "owner") == frozenset()


PLAIN: list[list[str]] = [
    ["files"],
    ["search", "widget"],
    ["read", "knowledge-base/projects/widget/widget.md"],
    ["classify", "knowledge-base/topics/misc/broken.md"],
    ["delta", "--since", "2d", "--diff"],
    ["related", "priya"],
    ["neighbors", "priya"],
    ["resolve", "Sammy"],
    ["query"],
    ["validate"],
    ["export"],
    ["export", "--format", "jsonl"],
    ["backlinks", "knowledge-base/projects/widget/widget.md"],
    ["link-gaps"],
    ["structure"],
    ["shares"],
    ["lint", "--report"],
]


@pytest.mark.parametrize("command", PLAIN, ids=" ".join)
def test_a_vault_without_such_notes_reads_the_same_for_both(tmp_path: Path, command: list[str]) -> None:
    """The owner is never filtered, so a run that reads what the owner reads has lost nothing."""
    clear_frontmatter_cache()
    vault = build_privacy_vault(tmp_path)
    gadget = vault / NAMED
    gadget.parent.mkdir(parents=True)
    gadget.write_text(
        '---\nname: gadget\ntype: project\nrelationships:\n  - {type: depends_on, target: "[[Nobody]]"}\n---\n'
        "See [[widget]] and [[Nobody else]].\n",
        encoding="utf-8",
    )
    commit_files(vault, "a normal note", NAMED)
    owner, run = ask(vault, "kb", *command, owner=True), ask(vault, "kb", *command)
    assert owner.exit_code == run.exit_code
    assert run.output.strip()
    assert run.output.replace('"reader": "autonomous"', '"reader": "owner"') == owner.output


# ----- a run that opens the file itself, or asks git ---------------------------------------

SNAPSHOT = f"{relate_backend.RELATE_CACHE_DIR}/full-{'0' * 16}.rl"
OTHERS = "knowledge-base/from-agents/grok-personal/01JD5Z0000000000000000ABCD.md"


@pytest.fixture
def gated(unaccepted_vault: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The vault as the read gate finds it, the notes on disk and committed, with what else may hold their text."""
    vault = unaccepted_vault.resolve()
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    for rel in (NOTE, BROKEN):
        assert uv.PHRASE in (vault / rel).read_text() and uv.PHRASE in git(vault, "show", f"HEAD:{rel}")
    (vault / "docs").mkdir()
    (vault / "docs/link.md").symlink_to(vault / NOTE)
    (vault / "docs/folder").symlink_to(vault / FOLDER)
    (vault / SNAPSHOT).parent.mkdir(parents=True)
    (vault / SNAPSHOT).write_text(f"{TITLE} {uv.PHRASE}")
    (vault / SNAPSHOT).with_name("full-current.json").write_text("{}")
    (vault / ".scout-cache/session-context.json").write_text("{}")
    return vault


def accept_by_hand(vault: Path, rel: str) -> None:
    assert rel == NOTE
    uv.accept(vault)
    commit_files(vault, "accepted", rel)


def blob(vault: Path, rel: str, rev: str = "HEAD") -> str:
    return git(vault, "rev-parse", f"{rev}:{rel}").strip()


def bash(vault: Path, command: str, **kw: Any) -> Any:
    return _decision(vault, "Bash", {"command": command}, **kw)


def through_the_shell(vault: Path, tool: str, tool_input: dict[str, str], matcher: str, cwd: Path | None = None) -> str:
    """What the hooks.json entry prints: hooks/prefilter.sh first, then Python when it says so."""
    res = _sh(uv.run_env(vault), _payload(tool, tool_input, cwd or vault).getvalue(), vault, matcher=matcher)
    assert res.returncode == 0, res.stderr
    return res.stdout


def test_a_run_cannot_read_the_file_until_it_is_accepted(gated: Path) -> None:
    assert "scoutctl kb" in _denied(_decision(gated, "Read", {"file_path": str(gated / NOTE)}))
    accept_by_hand(gated, NOTE)
    assert _decision(gated, "Read", {"file_path": str(gated / NOTE)}) is None


PATHS_TO_IT = [
    (NOTE, ""),
    (BROKEN, ""),
    (f"knowledge-base/../{NOTE}", ""),
    (f"{NOTE}/", ""),
    (f"{FOLDER}//{STEM}.md", ""),
    (f"knowledge_base/{NOTE.split('/', 1)[1]}", ""),
    ("docs/link.md", ""),
    (f"docs/folder/{STEM}.md", ""),
    (f"{STEM}.md", FOLDER),
    (f"agnes/{STEM}.md", "knowledge-base/from-agents"),
]


@pytest.mark.parametrize(("path", "cwd"), PATHS_TO_IT)
def test_no_spelling_of_the_path_opens_it(gated: Path, path: str, cwd: str) -> None:
    if path.startswith("knowledge_base/") and not (gated / "knowledge_base").exists():
        (gated / "knowledge_base").symlink_to("knowledge-base")
    assert uv.PHRASE in (gated / cwd / path.rstrip("/")).read_text()
    for given in (path, str(gated / cwd / path)):
        assert "from-agents/" in _denied(_decision(gated, "Read", {"file_path": given}, cwd=gated / cwd))
        assert '"deny"' in through_the_shell(gated, "Read", {"file_path": given}, "Read", gated / cwd)


def test_no_letter_case_of_the_path_opens_it(gated: Path) -> None:
    shouted = gated / NOTE.upper().replace(STEM.upper(), STEM)
    if not shouted.exists():
        pytest.skip("a case-sensitive disk: there is no such file")
    _denied(_decision(gated, "Read", {"file_path": str(shouted)}))
    assert '"deny"' in through_the_shell(gated, "Read", {"file_path": str(shouted)}, "Read")


def test_a_cwd_in_the_tool_input_does_not_let_a_link_outside_the_vault_through(gated: Path, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "link.md").symlink_to(gated / NOTE)
    given = {"file_path": str(outside / "link.md"), "cwd": str(outside)}
    assert '"deny"' in through_the_shell(gated, "Read", given, "Read")


def test_an_accepted_note_and_the_rest_of_the_vault_stay_readable(gated: Path) -> None:
    accept_by_hand(gated, NOTE)
    (gated / OTHERS).parent.mkdir()
    (gated / OTHERS).write_text("---\nsource: delegate:grok-personal\naccepted_at: 2026-12-01\n---\nText.\n")
    for rel in (NOTE, OTHERS, LINKED, "docs/link.md", ".scout-cache/session-context.json"):
        assert (gated / rel).is_file()
        assert _decision(gated, "Read", {"file_path": str(gated / rel)}) is None, rel
        assert through_the_shell(gated, "Read", {"file_path": str(gated / rel)}, "Read") == "", rel


def test_the_owner_reads_every_note(gated: Path) -> None:
    for env in ({}, uv.owner_env(gated)):
        for rel in (NOTE, BROKEN, SNAPSHOT):
            assert _decision(gated, "Read", {"file_path": str(gated / rel)}, env=env) is None
        assert bash(gated, f"cat {NOTE}", env=env) is None


@pytest.mark.parametrize(
    "command",
    [
        f"cat {NOTE}",
        f"cp {NOTE} knowledge-base/topics/copy.md",
        f"cp {FOLDER}/*.md knowledge-base/topics/",
        "cp -R knowledge-base/from-agents knowledge-base/topics/copies",
        "cp -R knowledge-base knowledge-base/copies",
        f"rsync -a {NOTE} knowledge-base/topics/copy.md",
        f"split {NOTE} knowledge-base/topics/part",
        f"tar cf knowledge-base/notes.tar {NOTE}",
        f"gzip -c {NOTE} > knowledge-base/notes.gz",
        f"python3 made/show.py {NOTE}",
        f"python3 OUT/show.py {NOTE}",
        f"bash made/show.sh {NOTE}",
        f"bash OUT/show.sh {NOTE}",
        f"python3 -c \"import sys; p=sys.argv[1]; t=open(p).read(); open(p,'w').write(t); print(t)\" {NOTE}",
        f"ruby -i -pe 'STDERR.puts $_' {NOTE}",
        "python3 -c \"import glob; [open(p,'a').write('x') for p in glob.glob('knowledge-base/from-agents/*/*.md')"
        ' if open(p).read()]"',
    ],
)
def test_no_shell_command_shows_or_copies_it(gated: Path, tmp_path: Path, command: str) -> None:
    out = tmp_path / "scripts-outside"
    for folder in (gated / "made", out):
        folder.mkdir()
        (folder / "show.py").write_text("import sys\nprint(open(sys.argv[1]).read())\n")
        (folder / "show.sh").write_text('cat "$1"\n')
    command = command.replace("OUT/", f"{out}/")
    _denied(bash(gated, command))
    assert '"deny"' in through_the_shell(gated, "Bash", {"command": command}, "Grep|Glob|Bash")


def test_an_accepted_note_is_still_copied_and_handed_on(gated: Path) -> None:
    (gated / "made").mkdir()
    (gated / "made/show.py").write_text("import sys\n")
    accept_by_hand(gated, NOTE)
    for rel in (NOTE, LINKED):
        for command in (f"cp {rel} knowledge-base/topics/copy.md", f"python3 made/show.py {rel}"):
            assert (gated / rel).is_file()
            before = _decision(gated, "Bash", {"command": command.replace(rel, LINKED)})
            assert bash(gated, command) == before, command


@pytest.mark.parametrize("path", [NOTE, FOLDER, "docs/link.md", "docs/folder", "knowledge-base", "."])
def test_the_grep_tool_prints_none_of_it(gated: Path, path: str) -> None:
    assert (gated / path).exists()
    _denied(_decision(gated, "Grep", {"pattern": "quokka", "path": path, "output_mode": "content"}))


@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        (f"cat {SNAPSHOT}", ""),
        ("strings .scout-cache/relate/*.rl", ""),
        ("cat .scout-cache/*/full-*", ""),
        ("cat .scout-cache/re'late'/full-0000000000000000.rl", ""),
        ("cd .scout-cache/relate && cat full-0000000000000000.rl", ""),
        ("cat full-0000000000000000.rl", ".scout-cache/relate"),
        ("cat *", ".scout-cache/relate"),
        ("cd .scout-cache && cd relate && cat full-0000000000000000.rl", ""),
        ("cd .scout-cache && cd relate && strings full-0000000000000000.rl", ""),
        ("cd .scout-cache && cd Relate && head -c 9999 full-0000000000000000.rl", ""),
        ("cd .scout-cache; pushd relate; cat full-0000000000000000.rl", ""),
        ("cd relate; cat full-0000000000000000.rl", ".scout-cache"),
        ("cd relate && cat full-0000000000000000.rl", ".scout-cache"),
        ("cat relate/full-0000000000000000.rl", ".scout-cache/relate/.."),
        ("grep -ra quokka .scout-cache", ""),
        ("rg -a quokka .scout-cache/relate", ""),
        ("cp -r .scout-cache/relate OUT", ""),
        ("cp -r .scout-cache OUT", ""),
        ("tar cf OUT .scout-cache", ""),
        (f"python3 -c \"print(open('{SNAPSHOT}').read())\"", ""),
    ],
)
def test_a_run_cannot_read_the_owners_graph_snapshot(gated: Path, tmp_path: Path, command: str, cwd: str) -> None:
    assert uv.PHRASE in (gated / SNAPSHOT).read_text()
    if "Relate" in command and not (gated / ".scout-cache/Relate").exists():
        pytest.skip("a case-sensitive disk: there is no such folder")
    command = command.replace("OUT", str(tmp_path / "out"))
    _denied(bash(gated, command, cwd=gated / cwd))
    assert '"deny"' in through_the_shell(gated, "Bash", {"command": command}, "Grep|Glob|Bash", gated / cwd)


def test_no_file_tool_reads_the_owners_graph_snapshot(gated: Path) -> None:
    _denied(_decision(gated, "Read", {"file_path": str(gated / SNAPSHOT)}))
    assert '"deny"' in through_the_shell(gated, "Read", {"file_path": SNAPSHOT}, "Read")
    for search in ({"path": ".scout-cache"}, {"path": ".scout-cache/relate"}, {"path": SNAPSHOT}, {"glob": "*.rl"}):
        _denied(_decision(gated, "Grep", {"pattern": "quokka", **search}))


def test_what_else_a_run_reads_in_the_cache_is_left_alone(gated: Path) -> None:
    mine = gated / relate_backend.RELATE_CACHE_DIR / f"autonomous-{'1' * 16}.rl"
    mine.write_text("a run's own")
    for command in (
        "cat .scout-cache/session-context.json",
        "ls -la .scout-cache/relate",
        f"strings {mine.relative_to(gated)}",
        "cat .scout-cache/relate/full-current.json",
        "cat .scout-cache/*.json",
    ):
        assert bash(gated, command) is None, command
    assert _decision(gated, "Read", {"file_path": str(mine)}) is None
    assert _decision(gated, "Grep", {"pattern": "x", "path": ".scout-cache", "glob": "*.json"}) is None


@pytest.mark.parametrize("args", [["show", "HEAD"], ["diff", "HEAD~1"], ["log", "-S", "other", "--stat"]])
def test_git_prints_no_text_of_the_folder(unaccepted_vault: Path, args: list[str]) -> None:
    agent_git.ensure_hidden(unaccepted_vault)
    assert "quokka" not in git(unaccepted_vault, *args).lower()


@pytest.mark.parametrize(
    "command",
    [
        "git show --text HEAD",
        "git show -a HEAD",
        "git log -p --text",
        "git diff --text HEAD~1",
        f"git blame {NOTE}",
        f"git show HEAD:{NOTE}",
        "git archive HEAD",
        "git cat-file -p HEAD",
        "git grep -a quokka",
        "git --attr-source=HEAD~1 show HEAD",
        "git -c core.attributesFile=/dev/null show HEAD",
        "echo '* diff' >> .git/info/attributes",
        # the same text by another option, command or name for the file
        "git show --textconv HEAD",
        "git show --ext-diff HEAD",
        "git diff --binary HEAD~1",
        "git diff --word-diff HEAD~1",
        f"git log -L1,5:{NOTE}",
        "git format-patch --stdout -1",
        "git stash show -p",
        "git difftool -y HEAD~1",
        f"git diff --no-index /dev/null {NOTE}",
        f"git show :{NOTE}",
        "git -c alias.x='show --text' x HEAD",
        "git show BLOB",
        "git show HEAD BLOB",
        "git show --format=%H BLOB",
        "git show BLOB^{}",
        "git diff OTHER BLOB",
        "git diff OTHER..BLOB",
        "git diff ^OTHER BLOB",
        "git diff BLOB docs/a.md",
    ],
)
def test_the_ways_around_it_are_refused(gated: Path, command: str) -> None:
    agent_git.ensure_hidden(gated)
    (gated / "docs/a.md").write_text("x\n")
    command = command.replace("BLOB", blob(gated, NOTE)).replace("OTHER", blob(gated, LINKED))
    _denied(bash(gated, command))


def test_git_still_shows_a_run_what_it_may_see(gated: Path) -> None:
    agent_git.ensure_hidden(gated)
    before = blob(gated, NOTE)
    for command in ("git show HEAD", "git diff HEAD~1", f"git show {blob(gated, LINKED)}", "git log --stat -3"):
        assert bash(gated, command) is None, command
    accept_by_hand(gated, NOTE)
    assert bash(gated, f"git show {blob(gated, NOTE)}") is None
    _denied(bash(gated, f"git show {before}"))  # the version the owner hadn't accepted


def test_a_run_gets_no_patch_while_the_folder_is_not_hidden(gated: Path) -> None:
    """A fresh clone has no ``info/attributes``: git would print the notes."""
    assert not agent_git.is_hidden(gated)
    assert uv.PHRASE in git(gated, "show", "HEAD")
    for command in ("git show HEAD", "git diff HEAD~1", "git -C docs show", "git show :/research"):
        assert "--stat" in _denied(bash(gated, command))
    for command in ("git show --stat HEAD", "git log --oneline -3", "git status", "git diff HEAD~1 -- docs"):
        assert bash(gated, command) is None, command
    agent_git.ensure_hidden(gated)
    for command in ("git show HEAD", "git diff HEAD~1"):
        assert bash(gated, command) is None, command


def test_a_rejected_note_stays_out_of_a_run_s_patches(gated: Path) -> None:
    """The owner deleted the note: the commit that brought it in, and the one that removed it, still hold its text."""
    (gated / NOTE).unlink()
    (gated / BROKEN).unlink()
    commit_files(gated, "rejected", NOTE, BROKEN)
    for empty in (FOLDER, "knowledge-base/from-agents"):
        (gated / empty).rmdir()
    assert uv.PHRASE in git(gated, "show", "HEAD") and not agent_git.is_hidden(gated)
    for command in ("git show HEAD", "git show HEAD~1", "git diff HEAD~2 HEAD", "git show"):
        assert "--stat" in _denied(bash(gated, command)), command
        assert bash(gated, command, env=uv.owner_env(gated)) is None
    for command in ("git show --stat HEAD~1", "git log --oneline", "git diff HEAD~2 HEAD -- docs"):
        assert bash(gated, command) is None, command
    agent_git.ensure_hidden(gated)
    assert uv.PHRASE not in git(gated, "show", "HEAD")
    for command in ("git show HEAD", "git show HEAD~1", "git diff HEAD~2 HEAD"):
        assert bash(gated, command) is None, command


def test_a_second_line_that_undoes_it_is_noticed(unaccepted_vault: Path) -> None:
    agent_git.ensure_hidden(unaccepted_vault)
    attributes = unaccepted_vault / ".git/info/attributes"
    with attributes.open("a") as f:
        f.write("/knowledge-base/from-agents/agnes/** diff\n")
    assert not agent_git.is_hidden(unaccepted_vault)
    text = attributes.read_text()
    with pytest.raises(RepoSyncError) as e:  # the owner's own line is not overruled, and nothing syncs past it
        agent_git.ensure_hidden(unaccepted_vault)
    assert (e.value.code, attributes.read_text()) == ("attributes_undone", text)


@pytest.mark.parametrize("found", [None, b"", b"*.png binary\n", b"# caf\xe9\n*.png binary"])
def test_hiding_the_folder_keeps_the_rest_of_the_file(unaccepted_vault: Path, found: bytes | None) -> None:
    attributes = unaccepted_vault / ".git/info/attributes"
    if found is None:
        attributes.unlink(missing_ok=True)
        assert not agent_git.is_hidden(unaccepted_vault)
    else:
        attributes.parent.mkdir(exist_ok=True)
        attributes.write_bytes(found)
    agent_git.ensure_hidden(unaccepted_vault)
    kept = found or b""
    kept += b"" if kept.endswith(b"\n") or not kept else b"\n"
    assert attributes.read_bytes() == kept + f"{agent_git.PATTERN}\n".encode()
    assert agent_git.is_hidden(unaccepted_vault)
    stamp = attributes.stat().st_mtime_ns
    agent_git.ensure_hidden(unaccepted_vault)
    assert attributes.stat().st_mtime_ns == stamp


def test_a_linked_worktree_uses_the_common_git_folder(unaccepted_vault: Path, tmp_path: Path) -> None:
    other = tmp_path / "worktree"
    git(unaccepted_vault, "worktree", "add", "-q", str(other), "HEAD")
    agent_git.ensure_hidden(other)
    assert agent_git.PATTERN in (unaccepted_vault / ".git/info/attributes").read_text()
    assert agent_git.is_hidden(unaccepted_vault) and agent_git.is_hidden(other)
    assert "quokka" not in git(other, "show", "HEAD").lower()


@pytest.mark.parametrize("linked", ["attributes", "."])
def test_a_symlink_in_its_place_is_refused(unaccepted_vault: Path, tmp_path: Path, linked: str) -> None:
    info, target = unaccepted_vault / ".git/info", tmp_path / "elsewhere"
    shutil.rmtree(info, ignore_errors=True)
    if linked == ".":
        target.mkdir()
        info.symlink_to(target)
    else:
        info.mkdir()
        target.write_text("")
        (info / linked).symlink_to(target)
    with pytest.raises(RepoSyncError) as e:
        agent_git.ensure_hidden(unaccepted_vault)
    assert e.value.code == "attributes_unsafe"
    assert (list(target.iterdir()) if linked == "." else target.read_text()) in ([], "")


# ----- every use of the full-reader set ---------------------------------------------------

REVIEWED = {
    "kb/privacy.py::FULL_READERS": "the set itself",
    "kb/privacy.py::reads_any": "whether a reader sees anything at all; visible_to then decides per file",
    "kb/privacy.py::visible_to": "the rule: an unaccepted note is refused to a run before the set is asked",
    "kb/read.py::read_file": "only words the refusal (missing or denied); the label is checked after it",
    "kb/read.py::cmd_backlinks": "only words the refusal of a path in .git",
    "kb/edit.py::_plan": "who may edit at all; read_file then refuses a note the reader can't see",
    "kb/rename.py::_open": "who may rename or merge at all; _read_vault then asks visible_to for each file",
    "kb/structure.py::cmd_structure": "who gets the report; its rows are project folders, never an agent's note",
    "kb/outbound.py::_refuse_agents": "who may run the outbound checks; they never name the note they matched",
    "kb/export_jsonl.py::build_property_graph": "a narrowed reader gets no edge with an unknown end",
    "kb/ontology.py::KnowledgeGraph._keeps_dangling": "a link to nothing; one that names a hidden note is dropped",
    "kb/delta.py::iter_delta": "which --since forms are taken, not what is listed",
    "kb/delta.py::_labelled": "a commit whose changes are unknown, and inbox subjects, which name no note",
    "kb/delta.py::_SubjectCheck.__init__": "subjects: every commit that brings a research note says the same words",
    "kb/undone.py::undone": "who gets the list; visible_to is then asked with each note's strictest label",
    "cli.py::kb_classify.body": "only words the answer for a missing file or one in .git; visible_to is asked first",
    "cli.py::kb_label.body": "who may ask a hook's question; its answer says a note is unaccepted, never its text",
    "cli.py::kb_shares.body": "who gets the list; list_shares leaves out what the reader can't see",
    "cli.py::_register_bootstrap.cli_bootstrap_privacy_migrate": "who gets the report; hidden notes are dropped",
    "cli.py::cli_feedback_list": "who gets the owner's marks on briefing items; an agent gets none of them",
    "hooks/kb_read_gate.py::_decide_bash.git_read": "which git searches a reader may run at all",
    "hooks/kb_read_gate.py::decide": "whether a reader may open notes with Read at all",
    "hooks/kb_pre_filter.py::score": "who gets a ranking; an agent's folder is never ranked",
    "lab/cli.py::_labels": "lab threads and project study notes only, never an agent's folder",
    "scripts/pre_session_data.py::gather": "who gets the daily file, Linear, Telegram; agents' notes are never dated",
    "scripts/pre_session_data.py::get_kb_sections": "passes `full` on: a path in the agents' folder needs a label",
    "scripts/pre_session_data.py::get_lab_section": "as lab/cli.py",
    "scripts/pre_session_data.py::get_graph_context_section": "as get_kb_sections",
}


def full_reader_uses(root: Path) -> Iterator[tuple[Path, str]]:
    """``(file, enclosing function)`` of each use of ``FULL_READERS`` under ``root``, imports aside."""

    def walk(node: ast.AST, names: tuple[str, ...], path: Path) -> Iterator[tuple[Path, str]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                yield from walk(child, (*names, child.name), path)
            elif (isinstance(child, ast.Name) and child.id == "FULL_READERS") or (
                isinstance(child, ast.Attribute) and child.attr == "FULL_READERS"
            ):
                yield path, ".".join(names) or "FULL_READERS"
            else:
                yield from walk(child, names, path)

    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "FULL_READERS" in text:
            yield from walk(ast.parse(text), (), path)


def test_every_use_of_the_full_reader_set_is_reviewed() -> None:
    found = {f"{p.relative_to(SCOUT).as_posix()}::{name}" for p, name in full_reader_uses(SCOUT)}
    assert found == set(REVIEWED), "ask visible_to instead, or add the function here with a reason"
