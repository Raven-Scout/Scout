"""``kb search`` ranks its files and ``kb files`` prints a bounded list (#926).

A search lists the files with the most matching lines first (counted in powers of
two), then the most recently changed; ``--order path`` keeps the old path order.
``kb files`` prints at most :data:`~scout.kb.read.FILES_MAX` paths, every folder
keeping a share, and says what it left out; ``--json`` stays complete.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from scout.cli import app
from scout.kb import read as kb_read
from scout.kb.ontology import clear_frontmatter_cache

runner = CliRunner()
OLD = 1_767_225_600  # 2026-01-01
NEW = OLD + 300 * 86_400


def _kb(vault: Path, *args: str, code: int = 0) -> Result:
    clear_frontmatter_cache()
    result = runner.invoke(app, ["kb", *args, "--repo", str(vault)])
    assert result.exit_code == code, result.output
    return result


def _write(vault: Path, rel: str, text: str, mtime: int | None = None) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))


@pytest.fixture(scope="module")
def ranked_vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    vault = tmp_path_factory.mktemp("kb-search-order")
    (vault / "scout-config.yaml").write_text("user:\n  name: Alex\n", encoding="utf-8")
    _write(vault, "knowledge-base/topics/a.md", "# A\nneedle\n", OLD)
    _write(vault, "knowledge-base/topics/b.md", "# B\n" + "needle\n" * 5, OLD)
    _write(vault, "knowledge-base/topics/c.md", "# C\nneedle\n", NEW)
    _write(vault, "knowledge-base/topics/d.md", "# D\n" + "needle\n" * 4, NEW)
    return vault


def _files_in_order(out: str) -> list[str]:
    seen: list[str] = []
    for line in out.splitlines():
        path = line.partition(":")[0]
        if not line.startswith("(") and path not in seen:
            seen.append(path)
    return [p.rsplit("/", 1)[-1] for p in seen]


@pytest.fixture(params=["rg", "python"])
def engine(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> str:
    if request.param == "python":
        monkeypatch.setattr(kb_read, "find_rg", lambda: None)
    elif kb_read.find_rg() is None:
        pytest.skip("rg not installed")
    return str(request.param)


def test_files_with_more_matches_come_first_then_the_newest(ranked_vault: Path, engine: str) -> None:
    # d (4 lines) and b (5) count alike (4-7); d changed later. Then c (1, new), then a (1, old).
    assert _files_in_order(_kb(ranked_vault, "search", "needle").stdout) == ["d.md", "b.md", "c.md", "a.md"]
    rows = json.loads(_kb(ranked_vault, "search", "needle", "--json").stdout)
    assert [r["path"].rsplit("/", 1)[-1] for r in rows][:4] == ["d.md"] * 4
    # a file's lines stay in line order
    assert [r["line"] for r in rows if r["path"].endswith("b.md")] == [2, 3, 4, 5, 6]


def test_order_path_keeps_the_old_order(ranked_vault: Path, engine: str) -> None:
    out = _kb(ranked_vault, "search", "needle", "--order", "path").stdout
    assert _files_in_order(out) == ["a.md", "b.md", "c.md", "d.md"]


def test_a_capped_search_keeps_the_best_ranked_files(ranked_vault: Path, engine: str) -> None:
    ranked = _kb(ranked_vault, "search", "needle", "--max-matches", "3").stdout
    assert _files_in_order(ranked) == ["d.md", "b.md", "c.md"]
    by_path = _kb(ranked_vault, "search", "needle", "--max-matches", "3", "--order", "path").stdout
    assert _files_in_order(by_path) == ["a.md", "b.md", "c.md"]
    assert "Showing 3 of 11 matching lines" in ranked


def test_a_bad_order_is_a_usage_error(ranked_vault: Path) -> None:
    assert "--order takes rank or path" in _kb(ranked_vault, "search", "needle", "--order", "newest", code=2).output
    _kb(ranked_vault, "search", "needle", "--ranked", "--order", "path", code=2)


# ----- kb files ---------------------------------------------------------------------

PROJECTS, PEOPLE, CONTEXT = 600, 30, 20


@pytest.fixture(scope="module")
def many_files(tmp_path_factory: pytest.TempPathFactory) -> Path:
    vault = tmp_path_factory.mktemp("kb-files-cap")
    (vault / "scout-config.yaml").write_text("user:\n  name: Alex\n", encoding="utf-8")
    for i in range(PROJECTS):
        _write(vault, f"knowledge-base/projects/p{i % 6}/note-{i:04d}.md", "# Note\n")
    for i in range(PEOPLE):
        _write(vault, f"knowledge-base/people/person-{i:02d}.md", "# Person\n")
    _write(vault, "knowledge-base/people/person-00.md", "---\nvisibility: private\n---\n# Private person\n")
    for i in range(CONTEXT):
        _write(vault, f"action-items/context/TAG-{i:02d}.md", "# Context\n")
    return vault


def _paths(out: str) -> list[str]:
    return [line for line in out.splitlines() if line and not line.startswith("(")]


def test_files_is_bounded_and_says_what_it_left_out(many_files: Path) -> None:
    out = _kb(many_files, "files").stdout
    paths = _paths(out)
    total = PROJECTS + PEOPLE + CONTEXT + 1  # scout-config.yaml is listed too
    assert len(paths) == kb_read.FILES_MAX
    assert paths == sorted(paths, key=lambda p: p.removeprefix("[private] "))
    # The small folder is not crowded out by the big one.
    assert sum(p.startswith("action-items/") for p in paths) == CONTEXT
    notice = [line for line in out.splitlines() if line.startswith("(")]
    assert notice[0] == f"(Showing {kb_read.FILES_MAX} of {total:,} files.)"
    assert notice[1] == f"(Left out, by folder: knowledge-base/ {total - kb_read.FILES_MAX}.)"
    assert "--glob" in notice[2] and "--max-files" in notice[2] and "--all" in notice[2]


def test_files_under_a_glob_share_by_the_next_folder_down(many_files: Path) -> None:
    out = _kb(many_files, "files", "--glob", "knowledge-base/**").stdout
    paths = _paths(out)
    assert len(paths) == kb_read.FILES_MAX
    assert sum("knowledge-base/people/" in p for p in paths) == PEOPLE
    assert "[private] knowledge-base/people/person-00.md" in paths
    left = PROJECTS + PEOPLE - kb_read.FILES_MAX
    assert f"(Left out, by folder: knowledge-base/projects/ {left}.)" in out


def test_files_caps_can_be_lifted_or_set(many_files: Path) -> None:
    total = PROJECTS + PEOPLE + CONTEXT + 1
    everything = _kb(many_files, "files", "--all").stdout
    assert len(everything.splitlines()) == total and "(" not in everything
    assert len(_kb(many_files, "files", "--max-files", "0").stdout.splitlines()) == total
    assert len(_paths(_kb(many_files, "files", "--max-files", "7").stdout)) == 7
    small = _kb(many_files, "files", "--glob", "action-items/**").stdout
    assert len(small.splitlines()) == CONTEXT and "(" not in small
    _kb(many_files, "files", "--max-files", "-1", code=2)


def test_files_json_is_complete_unless_a_cap_is_asked_for(many_files: Path) -> None:
    """The scripts that parse ``kb files --json`` (vault-freshness, recurring-task-status) get every file."""
    result = _kb(many_files, "files", "--json")
    rows = json.loads(result.stdout)
    assert len(rows) == PROJECTS + PEOPLE + CONTEXT + 1 and result.stderr == ""
    private = [r for r in rows if r["path"] == "knowledge-base/people/person-00.md"]
    assert private[0]["label"]["visibility"] == "private"

    capped = _kb(many_files, "files", "--json", "--max-files", "5")
    assert len(json.loads(capped.stdout)) == 5
    assert "(Showing 5 of" in capped.stderr


# ----- a flat folder over the cap, and what the closing lines may name -------------------

FLAT = 503
FLAT_PRIVATE = f"action-items/context/TAG-{FLAT - 1:04d}.md"


@pytest.fixture(scope="module")
def flat_folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A flat folder with more than 500 notes, the last of them private."""
    vault = tmp_path_factory.mktemp("kb-files-flat")
    (vault / "scout-config.yaml").write_text("user:\n  name: Alex\n", encoding="utf-8")
    for i in range(FLAT - 1):
        _write(vault, f"action-items/context/TAG-{i:04d}.md", "# Context\n")
    _write(vault, FLAT_PRIVATE, "---\nvisibility: private\n---\n# Private context\n")
    return vault


def _no_unmarked_private(out: str, private: str) -> None:
    named = [line for line in out.splitlines() if private.rsplit("/", 1)[-1] in line]
    assert all(line == f"[private] {private}" for line in named), named


def test_the_left_out_line_names_folders_never_a_file(flat_folder: Path) -> None:
    out = _kb(flat_folder, "files", "--glob", "action-items/context/*.md").stdout
    assert len(_paths(out)) == kb_read.FILES_MAX
    _no_unmarked_private(out, FLAT_PRIVATE)
    assert f"(Left out, by folder: action-items/context/ {FLAT - kb_read.FILES_MAX}.)" in out


def test_the_listing_the_phases_give_gets_a_whole_flat_folder(flat_folder: Path) -> None:
    out = _kb(flat_folder, "files", "--all", "--glob", "action-items/context/*.md").stdout
    assert len(out.splitlines()) == FLAT and "(" not in out
    assert f"[private] {FLAT_PRIVATE}" in out.splitlines()


PLUGIN = Path(__file__).resolve().parents[3]
_KB_FILES = re.compile(r"kb files([^`\n]*)")


def test_every_one_folder_listing_in_the_brain_asks_for_every_file() -> None:
    """A phase or skill that lists one folder needs all of it; ``**`` listings stay bounded on purpose."""
    docs = [*PLUGIN.glob("phases/**/*.md"), *PLUGIN.glob("skills/*/SKILL.md")]
    found: list[str] = []
    for doc in docs:
        for args in _KB_FILES.findall(doc.read_text(encoding="utf-8")):
            globs = re.findall(r"--glob\s+'([^']*)'", args)
            if globs and not any("**" in g for g in globs):
                found.append(f"{doc.relative_to(PLUGIN)}: kb files{args}")
    assert found, "no one-folder kb files listing found: the pattern is stale"
    assert [f for f in found if "--all" not in f and "--json" not in f] == []


def test_the_search_notice_names_no_top_level_file(tmp_path: Path) -> None:
    """A top-level private file left out of a capped search isn't named in the closing lines."""
    vault = tmp_path / "vault"
    (vault / "action-items").mkdir(parents=True)
    (vault / "scout-config.yaml").write_text("user:\n  name: Alex\n", encoding="utf-8")
    for i in range(3):
        _write(vault, f"action-items/day-{i}.md", "needle\n" * 4)
    _write(vault, "secret-note.md", "---\nvisibility: private\n---\nneedle\n")
    out = _kb(vault, "search", "needle", "--max-matches", "1").stdout
    _no_unmarked_private(out, "secret-note.md")
    assert "(top level) 1" in out
