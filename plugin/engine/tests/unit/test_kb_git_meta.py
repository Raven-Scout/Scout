"""``scoutctl kb git``: HEAD, status, diff and a file at HEAD, narrowed per reader (scout.kb.git_meta).

Over the privacy fixture vault: ``sam.md`` and ``task-renew-permit.md`` are private, ``priya.md`` is normal. Each
test works on its own copy, since it changes the working tree.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from scout.cli import app
from scout.kb import git_meta
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.read import UsageError
from tests.unit.privacy_vault_helpers import CANARIES, build_privacy_vault, git

runner = CliRunner()
AGENT = "agent:person:priya@example.com"
SAM = "knowledge-base/people/sam.md"  # private
PRIYA = "knowledge-base/people/priya.md"  # normal
PERMIT = "knowledge-base/personal/task-renew-permit.md"  # private


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_privacy_vault(tmp_path_factory.mktemp("kb-git-built"))


@pytest.fixture
def vault(built: Path, tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    copy = tmp_path / "vault"
    shutil.copytree(built, copy, symlinks=True)
    return copy


def kb(vault: Path, *args: str, reader: str | None = None) -> Result:
    env = {"SCOUT_READER": reader, "SCOUT_DATA_DIR": str(vault)} if reader else {}
    return runner.invoke(app, ["kb", "git", *args, "--repo", str(vault)], env=env)


def _append(vault: Path, rel: str, text: str) -> None:
    with (vault / rel).open("a", encoding="utf-8") as fh:
        fh.write(text)


# -- head ---------------------------------------------------------------------------------------------------------


def test_head_names_the_commit_and_branch(vault: Path) -> None:
    sha = git(vault, "rev-parse", "HEAD").strip()
    branch = git(vault, "symbolic-ref", "--short", "HEAD").strip()
    r = kb(vault, "head", "--json", reader="autonomous")
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout) == {"head": sha, "branch": branch}
    assert kb(vault, "head").stdout.strip() == f"{sha} {branch}"


def test_head_gives_an_agent_reader_nothing(vault: Path) -> None:
    assert git_meta.cmd_head(vault, AGENT).data == {"head": None, "branch": None}


# -- status -------------------------------------------------------------------------------------------------------


def test_status_labels_entries_and_hides_what_the_reader_cant_see(vault: Path) -> None:
    _append(vault, SAM, "\nmore\n")
    _append(vault, PRIYA, "\nmore\n")
    (vault / "action-items" / "new-a.md").write_text("a\n", encoding="utf-8")
    owner = kb(vault, "status", "--json")
    assert owner.exit_code == 0, owner.output
    rows = {r["path"]: r for r in json.loads(owner.stdout)}
    assert rows[SAM]["xy"] == " M" and rows[SAM]["labels"][SAM]["visibility"] == "private"
    assert rows[PRIYA]["labels"][PRIYA]["visibility"] == "normal"
    assert rows["action-items/new-a.md"]["xy"] == "??"
    text = kb(vault, "status").stdout
    assert f" M [private] {SAM}" in text and f" M {PRIYA}" in text
    elsewhere = json.loads(kb(vault, "status", "--json", reader="elsewhere").stdout)
    assert {r["path"] for r in elsewhere} >= {PRIYA} and SAM not in {r["path"] for r in elsewhere}
    assert json.loads(kb(vault, "status", "--json", reader=AGENT).stdout) == []


def test_status_of_named_paths_with_every_untracked_file(vault: Path) -> None:
    (vault / "action-items" / "new-a.md").write_text("a\n", encoding="utf-8")
    (vault / "action-items" / "new-b.md").write_text("b\n", encoding="utf-8")
    _append(vault, PRIYA, "\nmore\n")
    r = kb(vault, "status", "-u", "action-items/")
    assert r.exit_code == 0, r.output
    assert r.stdout.splitlines() == ["?? action-items/new-a.md", "?? action-items/new-b.md"]


def test_status_shows_a_move_only_when_both_ends_are_visible(vault: Path) -> None:
    git(vault, "mv", PRIYA, "knowledge-base/people/priya-moved.md")
    git(vault, "mv", SAM, "knowledge-base/people/sam-moved.md")
    owner = kb(vault, "status").stdout
    assert f"R  {PRIYA} -> knowledge-base/people/priya-moved.md" in owner
    assert f"R  [private] {SAM} -> [private] knowledge-base/people/sam-moved.md" in owner
    other = kb(vault, "status", reader="elsewhere").stdout
    assert "priya-moved.md" in other and "sam" not in other


def test_a_pathspec_is_literal(vault: Path) -> None:
    _append(vault, PRIYA, "\nmore\n")
    assert kb(vault, "status", "knowledge-base/people/*").stdout == ""
    assert kb(vault, "status", ":(glob)**").stdout == ""


def test_a_path_outside_the_vault_is_refused(vault: Path) -> None:
    r = kb(vault, "status", "../elsewhere")
    assert r.exit_code == 2 and "not a path in the vault" in r.output


# -- diff ---------------------------------------------------------------------------------------------------------


def test_diff_of_a_visible_path(vault: Path) -> None:
    _append(vault, PRIYA, "\nADDED-LINE\n")
    r = kb(vault, "diff", PRIYA, reader="elsewhere")
    assert r.exit_code == 0, r.output
    assert r.stdout.startswith(f"diff --git a/{PRIYA} b/{PRIYA}") and "+ADDED-LINE" in r.stdout
    assert kb(vault, "diff", "--cached", PRIYA).stdout == ""
    git(vault, "add", PRIYA)
    assert "+ADDED-LINE" in kb(vault, "diff", "--cached", PRIYA).stdout


def test_diff_with_a_path_the_reader_cant_see_prints_no_diff(vault: Path) -> None:
    _append(vault, PRIYA, "\nADDED-LINE\n")
    _append(vault, SAM, "\nSAM-LINE\n")
    r = kb(vault, "diff", PRIYA, SAM, reader="elsewhere")
    assert r.exit_code == 3
    assert "ADDED-LINE" not in r.output and "SAM-LINE" not in r.output and CANARIES[SAM] not in r.output
    assert json.loads(r.stdout.splitlines()[0]) == {"path": SAM, "denied": True, "reason": "not visible to elsewhere"}
    agent = kb(vault, "diff", PRIYA, reader=AGENT)
    assert agent.exit_code == 3 and "ADDED-LINE" not in agent.output
    owner = kb(vault, "diff", PRIYA, SAM)
    assert owner.exit_code == 0 and "+SAM-LINE" in owner.stdout


def test_diff_of_a_note_made_private_since_head_is_denied(vault: Path) -> None:
    """A path's label is the private one of now and HEAD: making a note private hides its old text too."""
    note = vault / PRIYA
    note.write_text(note.read_text(encoding="utf-8").replace("---\n", "---\nvisibility: private\n", 1), "utf-8")
    assert kb(vault, "diff", PRIYA, reader="elsewhere").exit_code == 3


def test_diff_follows_the_repositorys_attributes(vault: Path) -> None:
    _append(vault, PRIYA, "\nHIDDEN-BY-ATTRIBUTE\n")
    info = Path(git(vault, "rev-parse", "--git-path", "info/attributes").strip())
    info = info if info.is_absolute() else vault / info
    info.parent.mkdir(parents=True, exist_ok=True)
    info.write_text("/knowledge-base/people/** -diff\n", encoding="utf-8")
    r = kb(vault, "diff", PRIYA)
    assert r.exit_code == 0 and "HIDDEN-BY-ATTRIBUTE" not in r.stdout and "Binary files" in r.stdout


def test_diff_refuses_a_delegate_and_a_diff_too_large(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _append(vault, PRIYA, "\nx\n" * 50)
    with pytest.raises(UsageError, match="delegate reader"):
        git_meta.cmd_diff(vault, "delegate:duet", [PRIYA], cached=False)
    monkeypatch.setattr(git_meta, "MAX_DIFF_BYTES", 64)
    with pytest.raises(UsageError, match="over the 64"):
        git_meta.cmd_diff(vault, "owner", [PRIYA], cached=False)
    with pytest.raises(UsageError, match="one or more paths"):
        git_meta.cmd_diff(vault, "owner", [], cached=False)


# -- show ---------------------------------------------------------------------------------------------------------


def test_show_prints_head_exactly_so_a_redirect_restores_it(vault: Path) -> None:
    before = (vault / PRIYA).read_bytes()
    (vault / PRIYA).write_text("scribbled over\n", encoding="utf-8")
    r = kb(vault, "show", PRIYA, reader="autonomous")
    assert r.exit_code == 0, r.output
    assert r.stdout.encode() == before
    assert r.stderr == ""  # a normal note has no label line


def test_show_puts_a_private_label_on_stderr(vault: Path) -> None:
    r = kb(vault, "show", SAM, reader="autonomous")
    assert r.exit_code == 0
    assert r.stdout.encode() == (vault / SAM).read_bytes()
    assert r.stderr.strip() == f"[private] {SAM}"


def test_show_denies_what_the_reader_cant_see(vault: Path) -> None:
    for reader in ("elsewhere", AGENT):
        r = kb(vault, "show", SAM, reader=reader)
        assert r.exit_code == 3 and CANARIES[SAM] not in r.output


def test_show_refuses_a_path_head_lacks_and_a_file_too_large(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r = kb(vault, "show", "knowledge-base/people/nobody.md")
    assert r.exit_code == 2 and "HEAD has no file" in r.output
    monkeypatch.setattr(git_meta, "MAX_SHOW_BYTES", 8)
    with pytest.raises(UsageError, match="over the 8 bytes"):
        git_meta.cmd_show(vault, "owner", PRIYA)


def test_not_a_repository(tmp_path: Path) -> None:
    with pytest.raises(UsageError, match="not a git repository"):
        git_meta.cmd_head(tmp_path, "owner")


def test_parse_status_reads_renames_and_skips_short_records() -> None:
    data = b" M a.md\0R  new.md\0old.md\0?? dir/\0x\0"
    assert git_meta.parse_status(data) == [
        git_meta.StatusEntry(" M", "a.md"),
        git_meta.StatusEntry("R ", "new.md", "old.md"),
        git_meta.StatusEntry("??", "dir/"),
    ]


def test_path_limits(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(UsageError, match="an empty path"):
        git_meta.cmd_status(vault, "owner", [""], untracked_all=False)
    monkeypatch.setattr(git_meta, "MAX_PATHS", 1)
    with pytest.raises(UsageError, match="at most 1 paths"):
        git_meta.cmd_status(vault, "owner", [PRIYA, SAM], untracked_all=False)


def test_status_keeps_to_a_delegates_view(vault: Path) -> None:
    _append(vault, PRIYA, "\nmore\n")
    assert git_meta.cmd_status(vault, "elsewhere", [], untracked_all=False, shown=frozenset()).data == []


@pytest.mark.parametrize("listing", [True, False])
def test_a_git_failure_is_a_usage_error(vault: Path, monkeypatch: pytest.MonkeyPatch, listing: bool) -> None:
    real = git_meta._git
    _append(vault, PRIYA, "\nmore\n")

    def failing(root: Path, *args: str) -> Any:
        listed = "--name-only" in args
        if args[0] == "status" or (args[0] == "diff" and listed == listing) or args[:2] == ("cat-file", "blob"):
            return subprocess.CompletedProcess(args, 128, b"", b"fatal: broken")
        return real(root, *args)

    monkeypatch.setattr(git_meta, "_git", failing)
    with pytest.raises(UsageError, match="git status failed: fatal: broken"):
        git_meta.cmd_status(vault, "owner", [], untracked_all=False)
    with pytest.raises(UsageError, match="git diff failed: fatal: broken"):
        git_meta.cmd_diff(vault, "owner", [PRIYA], cached=False)
    with pytest.raises(UsageError, match="can't read .* at HEAD"):
        git_meta.cmd_show(vault, "owner", PRIYA)


def test_show_before_the_first_commit_and_of_a_file_that_isnt_text(tmp_path: Path, vault: Path) -> None:
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    git(fresh, "init", "-q")
    with pytest.raises(UsageError, match="no commits yet"):
        git_meta.cmd_show(fresh, "owner", "a.md")
    data = b"\xff\xfe not utf-8\n\x00\x01"
    (vault / "notes.bin").write_bytes(data)
    _commit(vault, "notes.bin")
    shown = git_meta.cmd_show(vault, "owner", "notes.bin").out
    assert shown.raw == data and shown.data["content"] is None and shown.data["bytes"] == len(data)
    r = kb(vault, "show", "notes.bin")
    assert r.exit_code == 0 and r.stdout_bytes == data  # byte for byte: a binary file restores too


def test_an_agents_unaccepted_note_is_hidden_from_a_scheduled_run(vault: Path) -> None:
    """A note under from-agents/ the owner hasn't accepted: an autonomous reader sees none of it, here as in
    ``kb read``; the owner sees it."""
    rel = "knowledge-base/from-agents/agnes/finding.md"
    (vault / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / rel).write_text("---\ntitle: Finding\n---\n\nUNACCEPTED-TEXT\n", encoding="utf-8")
    git(vault, "add", rel)
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "agent note")
    _append(vault, rel, "MORE-UNACCEPTED\n")
    run = [kb(vault, *a, reader="autonomous") for a in (("status",), ("diff", rel), ("show", rel))]
    assert rel not in run[0].stdout
    assert [r.exit_code for r in run[1:]] == [3, 3]
    assert all("UNACCEPTED" not in r.output for r in run)
    assert kb(vault, "status").stdout.count(rel) == 1
    assert "UNACCEPTED-TEXT" in kb(vault, "show", rel).stdout


def _commit(vault: Path, *rels: str) -> None:
    git(vault, "add", "--", *rels)
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "x")


# -- every path a call covers is judged ---------------------------------------------------------------------------


@pytest.mark.parametrize("cached", [False, True])
def test_a_folder_diff_judges_every_file_below_it(vault: Path, cached: bool) -> None:
    _append(vault, SAM, "\nSAM-DIFF-TEXT\n")
    _append(vault, PRIYA, "\nPRIYA-DIFF-TEXT\n")
    if cached:
        git(vault, "add", "--", SAM, PRIYA)
    flag = ["--cached"] if cached else []
    for folder in ("knowledge-base", "knowledge-base/people", "."):
        r = kb(vault, "diff", *flag, folder, reader="elsewhere")
        assert r.exit_code == 3 and "SAM-DIFF-TEXT" not in r.output and "PRIYA-DIFF-TEXT" not in r.output, folder
        assert SAM in r.stdout
    owner = kb(vault, "diff", *flag, "knowledge-base", "--json")
    data = json.loads(owner.stdout)
    assert data["paths"] == [PRIYA, SAM] and "SAM-DIFF-TEXT" in data["diff"]
    assert kb(vault, "diff", *flag, PRIYA, reader="elsewhere").exit_code == 0


def test_a_folder_diff_hides_an_unaccepted_note_from_a_scheduled_run(vault: Path) -> None:
    rel = "knowledge-base/from-agents/agnes/finding.md"
    (vault / rel).parent.mkdir(parents=True, exist_ok=True)
    (vault / rel).write_text("---\ntitle: Finding\n---\n\nfirst\n", encoding="utf-8")
    _commit(vault, rel)
    _append(vault, rel, "UNACCEPTED-DIFF\n")
    for flag in ([], ["--cached"]):
        if flag:
            git(vault, "add", "--", rel)
        r = kb(vault, "diff", *flag, "knowledge-base/from-agents", reader="autonomous")
        assert r.exit_code == 3 and "UNACCEPTED-DIFF" not in r.output


def test_an_empty_folder_diff_prints_nothing(vault: Path) -> None:
    r = kb(vault, "diff", "knowledge-base", "--json", reader="elsewhere")
    assert r.exit_code == 0 and json.loads(r.stdout) == {"paths": [], "labels": [], "diff": ""}


def test_a_diff_covering_too_many_files_is_refused(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _append(vault, SAM, "\nx\n")
    _append(vault, PRIYA, "\nx\n")
    monkeypatch.setattr(git_meta, "MAX_PATHS", 1)
    with pytest.raises(UsageError, match="covers 2 files"):
        git_meta.cmd_diff(vault, "owner", ["knowledge-base"], cached=False)


def test_the_index_copy_is_labelled_too(vault: Path) -> None:
    """A note made private only in the index: neither its staged diff nor its work-tree diff (whose - side is the
    index's) is printed to a reader the private label keeps out."""
    original = (vault / PRIYA).read_text(encoding="utf-8")
    (vault / PRIYA).write_text(original.replace("---\n", "---\nvisibility: private\n", 1) + "INDEX-ONLY\n")
    git(vault, "add", "--", PRIYA)
    (vault / PRIYA).write_text(original, encoding="utf-8")
    for flag in ([], ["--cached"]):
        r = kb(vault, "diff", *flag, PRIYA, reader="elsewhere")
        assert r.exit_code == 3 and "INDEX-ONLY" not in r.output


def test_an_untracked_folder_is_listed_only_when_every_file_below_it_may_be(vault: Path) -> None:
    folder = vault / "knowledge-base" / "drafts-new"
    (folder / "deep").mkdir(parents=True)
    (folder / "deep" / "kit.md").write_text("---\ntitle: Kit\nvisibility: private\n---\n\nx\n", encoding="utf-8")
    (folder / "plain.md").write_text("---\ntitle: Plain\n---\n\nx\n", encoding="utf-8")
    entry = "knowledge-base/drafts-new/"
    assert entry not in kb(vault, "status", reader="elsewhere").stdout
    assert entry in kb(vault, "status").stdout
    (folder / "deep" / "kit.md").unlink()
    assert entry in kb(vault, "status", reader="elsewhere").stdout


def test_an_untracked_folder_with_too_many_files_is_hidden(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = vault / "action-items" / "pile"
    folder.mkdir()
    for i in range(3):
        (folder / f"{i}.md").write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(git_meta, "MAX_FOLDER_ENTRIES", 2)
    rows = git_meta.cmd_status(vault, "owner", [], untracked_all=False).data
    assert "action-items/pile/" not in [r["path"] for r in rows]


def test_an_untracked_folder_with_too_many_folders_is_hidden(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = vault / "action-items" / "tree"
    for name in ("a", "b", "c"):
        (folder / name).mkdir(parents=True)
    (folder / "a" / "x.md").write_text("x\n", encoding="utf-8")
    monkeypatch.setattr(git_meta, "MAX_FOLDER_ENTRIES", 3)
    assert git_meta._files_below(vault, "action-items/tree/") is None
    monkeypatch.setattr(git_meta, "MAX_FOLDER_ENTRIES", 10)
    assert git_meta._files_below(vault, "action-items/tree/") == ["action-items/tree/a/x.md"]


def test_the_walk_never_follows_a_folder_that_became_a_symlink(vault: Path, tmp_path: Path) -> None:
    (vault / "action-items" / "swapped").symlink_to(vault / "knowledge-base" / "people")
    assert git_meta._files_below(vault, "action-items/swapped/") is None
    assert git_meta._files_below(vault, "action-items/gone/") is None


def test_a_walk_error_hides_the_folder(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (vault / "action-items" / "locked" / "inner").mkdir(parents=True)

    def walk(top: Any, onerror: Any = None) -> Any:
        onerror(PermissionError(13, "Permission denied"))
        yield from ()

    monkeypatch.setattr(git_meta.os, "walk", walk)
    assert git_meta._files_below(vault, "action-items/locked/") is None


def test_a_scheduled_reader_never_sees_the_agent_text_folder(vault: Path) -> None:
    rel = ".scout-inbox/agents/priya/2026-12-19-note.md"
    (vault / rel).parent.mkdir(parents=True)
    (vault / rel).write_text("AGENT-TEXT\n", encoding="utf-8")
    run = kb(vault, "status", "-u", reader="autonomous")
    assert run.exit_code == 0 and ".scout-inbox/agents" not in run.stdout
    assert rel in kb(vault, "status", "-u").stdout  # the owner's
    _commit(vault, rel)
    _append(vault, rel, "MORE-AGENT-TEXT\n")
    for args in (("diff", rel), ("diff", ".scout-inbox"), ("show", rel)):
        r = kb(vault, *args, reader="autonomous")
        assert r.exit_code == 3 and "AGENT-TEXT" not in r.output, args


def test_show_refuses_a_symlink_a_folder_and_a_path_through_a_symlink(vault: Path) -> None:
    (vault / "alias.md").symlink_to("knowledge-base/people/sam.md")
    (vault / "kb-link").symlink_to("knowledge-base/people")
    _commit(vault, "alias.md", "kb-link")
    for path in ("alias.md", "knowledge-base/people", "kb-link/sam.md", ".", str(vault)):
        r = kb(vault, "show", path)
        assert r.exit_code != 0 and "Sam" not in r.stdout, path
    r = kb(vault, "show", "kb-link/sam.md", reader="elsewhere")
    assert r.exit_code != 0 and "CANARY" not in r.output


def test_git_runs_with_no_inherited_git_variables_config_hooks_or_filters(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "ran"
    script = tmp_path / "probe.sh"
    script.write_text(f'#!/bin/sh\necho "$0 $*" >> {marker}\ncat\n', encoding="utf-8")
    script.chmod(0o755)
    config = tmp_path / "gitconfig"
    config.write_text(
        f'[core]\n\tfsmonitor = {script}\n[filter "probe"]\n\tclean = {script}\n\tsmudge = {script}\n',
        encoding="utf-8",
    )
    (vault / "knowledge-base" / "people" / ".gitattributes").write_text("* filter=probe\n", encoding="utf-8")
    _append(vault, PRIYA, "\nmore\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_LITERAL_PATHSPECS", "1")  # would make :(literal)… a plain name and match nothing
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    rows = git_meta.cmd_status(vault, "owner", [PRIYA], untracked_all=False).data
    assert [r["path"] for r in rows] == [PRIYA]
    assert "more" in git_meta.cmd_diff(vault, "owner", [PRIYA], cached=False).data["diff"]
    assert not marker.exists()


def test_a_misspelled_path_is_refused_with_the_spelling_on_disk(vault: Path) -> None:
    _append(vault, PRIYA, "\nmore\n")
    for given in ("Knowledge-Base/people/priya.md", "knowledge_base/people/priya.md"):
        try:
            rel = git_meta._rels(vault, vault.resolve(), [given])
        except UsageError as e:
            assert f"give it as {PRIYA}" in str(e), str(e)
        else:
            assert rel == [PRIYA]  # a file system or alias that already gives the spelling on disk
    nfd = "knowledge-base/people/re\u0301sume\u0301.md"
    (vault / "knowledge-base" / "people" / "r\u00e9sum\u00e9.md").write_text("x\n", encoding="utf-8")
    try:
        git_meta._rels(vault, vault.resolve(), [nfd])
    except UsageError as e:
        assert "give it as" in str(e) or "not a path" in str(e)


def test_delta_never_shows_the_agent_text_folder_to_a_scheduled_reader(vault: Path) -> None:
    from scout.kb.delta import cmd_delta

    rel = ".scout-inbox/agents/priya/2026-12-19-note.md"
    (vault / rel).parent.mkdir(parents=True)
    (vault / rel).write_text("AGENT-DELTA-TEXT\n", encoding="utf-8")
    _commit(vault, rel)
    run = cmd_delta(vault, "autonomous", "1w", True)
    assert rel not in json.dumps(run.data) and "AGENT-DELTA-TEXT" not in json.dumps(run.data)
    owner = cmd_delta(vault, "owner", "1w", True)
    assert rel in json.dumps(owner.data)


def test_every_flag_of_the_index_copy_counts(vault: Path) -> None:
    """A note only the index's copy marks as holding shared-in content (normal, not private): an elsewhere reader gets
    neither its staged nor its work-tree diff."""
    original = (vault / PRIYA).read_text(encoding="utf-8")
    (vault / PRIYA).write_text(original.replace("---\n", "---\nsource: shared:alex\n", 1) + "INDEX-LOCAL\n")
    git(vault, "add", "--", PRIYA)
    (vault / PRIYA).write_text(original, encoding="utf-8")
    for flag in ([], ["--cached"]):
        r = kb(vault, "diff", *flag, PRIYA, reader="elsewhere")
        assert r.exit_code == 3 and "INDEX-LOCAL" not in r.output


def test_merge_labels_keeps_each_flags_most_restrictive_value() -> None:
    from scout.kb.delta import merge_labels
    from scout.kb.privacy import Label

    a = Label(path="n.md", visibility="normal", visibility_source="default", delegate_scope=("x", "y"))
    b = Label(
        path="n.md", visibility="normal", visibility_source="default", local_only=True, shared_source=True,
        delegate_source=True, delegate_scope=("y", "z"), delegate_author="delegate:x", unaccepted=True,
    )  # fmt: skip
    m = merge_labels([a, b])
    assert (m.local_only, m.shared_source, m.delegate_source, m.unaccepted) == (True, True, True, True)
    assert m.delegate_scope == ("y",) and m.delegate_author == "delegate:x" and m.visibility == "normal"
    assert merge_labels([a]).delegate_scope == ("x", "y")
