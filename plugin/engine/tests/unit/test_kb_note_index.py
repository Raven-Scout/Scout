"""The note index (one SQLite file per vault in the owner's own folder, #940): backlinks and graph snapshots.

Every answer from the index is checked against the uncached path it replaces (the property-graph
export for backlinks, ``KnowledgeGraph.load`` for the graph), for the owner and for a reader that
doesn't see private notes.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.errors import KBError, KBSchemaError
from scout.kb import hook_paths, note_index, owner_folder, timing
from scout.kb.backend import FilesBackend
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.read import load_graph

OWNER = "owner"
ELSEWHERE = "elsewhere"
PRIVATE = "knowledge-base/people/sam.md"  # private by frontmatter: nothing in its name says so
SETTLED = time.time() - 86_400


def _write(vault: Path, rel: str, text: str, *, settled: bool = True) -> Path:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if settled:
        os.utime(path, (SETTLED, SETTLED))
    return path


def _settle(vault: Path) -> None:
    for p in (vault / "knowledge-base").rglob("*"):
        if p.is_file():
            os.utime(p, (SETTLED, SETTLED))


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    v = tmp_path / "vault"
    notes = {
        "knowledge-base/people/priya.md": (
            "---\nname: Priya\ntype: person\naliases:\n  - P. R.\nrelationships:\n"
            '  - type: works_with\n    target: "[[Sam]]"\n---\n# Priya\n\n## Work\n'
            "With [[sam]] and [[Widgets]] and [[projects/widgets/widgets#Plan|the plan]].\n"
            "```\n[[sam]] in code\n```\n`[[sam]]` inline, [[#anchor]] alone.\n"
        ),
        PRIVATE: (
            "---\nname: Sam\ntype: person\nvisibility: private\naliases: [Samuel]\n---\n# Sam\n\n"
            "Private notes: [[priya]], [[widgets]], [[shared]], [[PROJ-1234]], [[diagram.png]].\n"
        ),
        "knowledge-base/projects/widgets/widgets.md": (
            "---\nname: Widgets\ntype: project\nstatus: Active\n---\n# Widgets\n\n## Team\n"
            "[[priya]] leads; [[P. R.]] again; [[Samuel]] helps.\n## Notes\n[[shared]] | [[ghost]]\n"
        ),
        "knowledge-base/notes/shared.md": "# Shared (notes)\n[[priya\\|in a table]]\n",
        "knowledge-base/topics/shared.md": "# Shared (topics)\n[[knowledge-base/people/priya.md]]\n",
        "knowledge-base/topics/binary.md": "",
    }
    for rel, text in notes.items():
        _write(v, rel, text)
    (v / "knowledge-base/topics/binary.md").write_bytes(b"x\x00[[priya]]")
    (v / "knowledge-base/notes/diagram.png").write_bytes(b"\x89PNG stand-in")
    _settle(v)
    return v


def _all_notes(vault: Path) -> list[str]:
    return sorted(p.relative_to(vault).as_posix() for p in vault.rglob("*.md"))


def _uncached(vault: Path, reader: str, rel: str) -> list[dict[str, Any]]:
    backend = FilesBackend(vault, reader)
    backend._ensure_property_graph()  # a built graph answers instead of the index
    return backend.backlinks(rel)


def _indexed(vault: Path, reader: str, rel: str) -> list[dict[str, Any]]:
    rows = note_index.backlinks(vault.resolve(), reader, rel)
    assert rows is not None, "the index should have answered"
    return rows


def _assert_parity(vault: Path) -> None:
    for reader in (OWNER, ELSEWHERE):
        for rel in [*_all_notes(vault), "knowledge-base/notes/diagram.png", "knowledge-base/missing.md"]:
            assert _indexed(vault, reader, rel) == _uncached(vault, reader, rel), (reader, rel)


def _reread(vault: Path, rel: str = "knowledge-base/people/priya.md") -> int:
    with timing.recording() as t:
        _indexed(vault, OWNER, rel)
    value = t.counts["note_index_reread"]
    assert isinstance(value, int)
    return value


# ----- backlinks -------------------------------------------------------------------


def test_backlinks_match_the_uncached_path_for_every_note_and_reader(vault: Path) -> None:
    _assert_parity(vault)
    rows = _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    assert [r["source"] for r in rows] == [
        "knowledge-base/notes/shared.md",
        PRIVATE,
        "knowledge-base/projects/widgets/widgets.md",
        "knowledge-base/topics/shared.md",
    ]
    widgets = next(r for r in rows if r["source"].endswith("widgets.md"))
    assert widgets["count"] == 2 and widgets["sections"] == ["Team"]  # [[priya]] and the alias [[P. R.]]
    # [[shared]] names two notes: the first by path wins, and the link says it is ambiguous.
    to_shared = _indexed(vault, OWNER, "knowledge-base/notes/shared.md")
    assert to_shared and all(r["ambiguous"] for r in to_shared)
    assert _indexed(vault, OWNER, "knowledge-base/topics/shared.md") == []


def test_a_private_note_is_no_backlink_for_a_reader_who_cant_see_it(vault: Path) -> None:
    owner_rows = _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    private_row = next(r for r in owner_rows if r["source"] == PRIVATE)
    assert private_row["label"]["visibility"] == "private"
    sources = {r["source"] for r in _indexed(vault, ELSEWHERE, "knowledge-base/people/priya.md")}
    assert PRIVATE not in sources and sources
    assert _indexed(vault, ELSEWHERE, PRIVATE) == []
    # Links through a private note's alias resolve to nothing for that reader.
    widgets = _indexed(vault, ELSEWHERE, "knowledge-base/projects/widgets/widgets.md")
    assert all(r["source"] != PRIVATE for r in widgets)


def test_cli_backlinks_marks_a_private_source_and_hides_it_from_others(vault: Path) -> None:
    runner = CliRunner()
    args = ["kb", "backlinks", "knowledge-base/people/priya.md", "--repo", str(vault)]
    owner = runner.invoke(app, args)
    assert owner.exit_code == 0, owner.output
    assert f"[private] {PRIVATE} (1 link in Sam)" in owner.stdout
    other = runner.invoke(app, [*args, "--reader", ELSEWHERE])
    assert other.exit_code == 0, other.output
    assert PRIVATE not in other.stdout and "sam" not in other.stdout.lower()
    assert note_index.index_path(vault.resolve()).is_file()


def test_a_note_that_shares_a_key_with_a_hidden_note_answers_a_narrowed_reader(vault: Path) -> None:
    # The private note is first by path for the key "sam-notes"; for a reader who can't see it,
    # the visible one is the link's target.
    _write(vault, "knowledge-base/a/sam-notes.md", "---\nvisibility: private\n---\n# A\n")
    _write(vault, "knowledge-base/b/sam-notes.md", "# B\n")
    _write(vault, "knowledge-base/c/linker.md", "# C\n[[sam-notes]]\n")
    _assert_parity(vault)
    assert _indexed(vault, OWNER, "knowledge-base/b/sam-notes.md") == []
    assert [r["source"] for r in _indexed(vault, ELSEWHERE, "knowledge-base/b/sam-notes.md")] == [
        "knowledge-base/c/linker.md"
    ]


def test_edit_rename_and_delete_refresh_only_what_changed(vault: Path) -> None:
    assert _reread(vault) == len(_all_notes(vault))
    assert _reread(vault) == 0

    widgets = vault / "knowledge-base/projects/widgets/widgets.md"
    _write(vault, "knowledge-base/projects/widgets/widgets.md", widgets.read_text() + "More [[priya]].\n")
    os.utime(widgets, (SETTLED + 60, SETTLED + 60))
    assert _reread(vault) == 1
    _assert_parity(vault)

    shared = vault / "knowledge-base/notes/shared.md"
    renamed = vault / "knowledge-base/notes/common.md"
    shared.rename(renamed)
    assert _reread(vault) == 1  # the new path; the old one's rows are dropped
    _assert_parity(vault)
    assert _indexed(vault, OWNER, "knowledge-base/notes/shared.md") == []

    renamed.unlink()
    assert _reread(vault) == 0
    _assert_parity(vault)
    with sqlite3.connect(note_index.index_path(vault.resolve())) as con:
        paths = {p for (p,) in con.execute("SELECT path FROM notes")}
        sources = {p for (p,) in con.execute("SELECT DISTINCT src FROM links")}
    assert "knowledge-base/notes/common.md" not in paths | sources
    assert "knowledge-base/notes/shared.md" not in paths | sources


def test_rows_another_process_commits_during_a_refresh_are_checked_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another process with an older view of the vault commits a note's old rows while this one
    parses: they are compared again under the write lock, so no reader sees the old content."""
    secret = "knowledge-base/notes/plans.md"
    _write(vault, secret, "---\nvisibility: private\n---\n# Plans\n## Secret plans\n[[priya]]\n")
    _reread(vault)
    with sqlite3.connect(note_index.index_path(vault.resolve())) as con:
        old = {
            t: con.execute(f"SELECT * FROM {t} WHERE {c} = ?", (secret,)).fetchall()
            for t, c in (("notes", "path"), ("keys", "path"), ("links", "src"))
        }
    _write(vault, secret, "# Plans\nNothing secret now.\n")
    os.utime(vault / secret, (SETTLED + 60, SETTLED + 60))
    assert _reread(vault) == 1  # public now, and without the link

    widgets = vault / "knowledge-base/projects/widgets/widgets.md"
    _write(vault, "knowledge-base/projects/widgets/widgets.md", widgets.read_text() + "More.\n")
    os.utime(widgets, (SETTLED + 120, SETTLED + 120))
    real = note_index._parse

    def stale_commit_meanwhile(path: Path, rel: str) -> Any:
        if rel.endswith("widgets.md"):
            with sqlite3.connect(note_index.index_path(vault.resolve())) as other:
                for t, c in (("notes", "path"), ("keys", "path"), ("links", "src")):
                    other.execute(f"DELETE FROM {t} WHERE {c} = ?", (secret,))
                    marks = ",".join("?" * len(old[t][0]))
                    other.executemany(f"INSERT INTO {t} VALUES ({marks})", old[t])
        return real(path, rel)

    monkeypatch.setattr(note_index, "_parse", stale_commit_meanwhile)
    with timing.recording() as t:
        rows = _indexed(vault, ELSEWHERE, "knowledge-base/people/priya.md")
    assert t.counts["note_index_reread"] == 2  # widgets, and the note written meanwhile
    assert secret not in {r["source"] for r in rows}
    monkeypatch.setattr(note_index, "_parse", real)
    assert rows == _uncached(vault, ELSEWHERE, "knowledge-base/people/priya.md")
    _assert_parity(vault)


def test_a_note_written_in_the_last_seconds_is_read_again_next_time(vault: Path) -> None:
    _reread(vault)
    _write(vault, "knowledge-base/notes/fresh.md", "# Fresh\n[[priya]]\n", settled=False)
    assert _reread(vault) == 1
    assert _reread(vault) == 1  # still inside the racy window: not trusted yet
    _assert_parity(vault)


def test_deleting_the_index_is_safe(vault: Path) -> None:
    before = _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    path = note_index.index_path(vault.resolve())
    for p in path.parent.glob(path.name + "*"):
        p.unlink()
    assert _indexed(vault, OWNER, "knowledge-base/people/priya.md") == before


def test_a_corrupt_index_is_rebuilt(vault: Path) -> None:
    before = _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    path = note_index.index_path(vault.resolve())
    path.write_bytes(b"not a database, just bytes" * 100)
    assert _indexed(vault, OWNER, "knowledge-base/people/priya.md") == before
    with sqlite3.connect(path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == note_index.SCHEMA_VERSION


def test_an_index_of_another_schema_version_is_rebuilt(vault: Path) -> None:
    path = note_index.index_path(vault.resolve())
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as con:
        con.execute("CREATE TABLE notes (path TEXT, stale INTEGER)")
        con.execute("CREATE TABLE counter (id INTEGER PRIMARY KEY AUTOINCREMENT)")  # makes sqlite_sequence
        con.execute("INSERT INTO counter DEFAULT VALUES")
        con.execute("CREATE VIEW old_view AS SELECT path FROM notes")
        con.execute("INSERT INTO notes VALUES ('knowledge-base/people/priya.md', 1)")
        con.execute("PRAGMA user_version = 99")
    _assert_parity(vault)
    with sqlite3.connect(path) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == note_index.SCHEMA_VERSION
        assert not con.execute("SELECT name FROM sqlite_master WHERE name = 'old_view'").fetchall()


def test_an_index_found_corrupt_mid_query_is_rebuilt(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    want = _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    real = note_index._backlinks
    calls: list[int] = []

    def once_malformed(*args: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.DatabaseError("database disk image is malformed")
        return real(*args)

    monkeypatch.setattr(note_index, "_backlinks", once_malformed)
    with timing.recording() as t:
        assert _indexed(vault, OWNER, "knowledge-base/people/priya.md") == want
    assert len(calls) == 2 and t.counts["note_index_reread"] == len(_all_notes(vault))


def test_a_corrupt_index_that_stays_corrupt_falls_back(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_args: Any) -> Any:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(note_index, "_connect", broken)
    assert note_index.backlinks(vault.resolve(), OWNER, "knowledge-base/people/priya.md") is None
    rows = FilesBackend(vault, OWNER).backlinks("knowledge-base/people/priya.md")
    assert rows == _uncached(vault, OWNER, "knowledge-base/people/priya.md") and rows


def test_a_busy_index_falls_back_without_waiting_long(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    monkeypatch.setattr(note_index, "BUSY_TIMEOUT_MS", 50)
    _write(vault, "knowledge-base/notes/new.md", "# New\n[[priya]]\n")  # a change: the call must write
    holder = sqlite3.connect(note_index.index_path(vault.resolve()), isolation_level=None)
    try:
        holder.execute("BEGIN IMMEDIATE")
        start = time.monotonic()
        assert note_index.backlinks(vault.resolve(), OWNER, "knowledge-base/people/priya.md") is None
        assert time.monotonic() - start < 30  # a hang's backstop: about 0.3 s on a dev Mac
        rows = FilesBackend(vault, OWNER).backlinks("knowledge-base/people/priya.md")
        assert "knowledge-base/notes/new.md" in {r["source"] for r in rows}
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert _indexed(vault, OWNER, "knowledge-base/people/priya.md") == rows


def test_readers_and_writers_at_once_all_get_the_right_answer(vault: Path) -> None:
    for i in range(30):
        _write(vault, f"knowledge-base/bulk/n{i:02d}.md", f"# N{i}\n[[priya]] [[n{(i + 1) % 30:02d}]]\n")
    want = _uncached(vault, OWNER, "knowledge-base/people/priya.md")
    results: list[Any] = []

    def ask() -> None:
        results.append(FilesBackend(vault, OWNER).backlinks("knowledge-base/people/priya.md"))

    threads = [threading.Thread(target=ask) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [want] * 6


def test_the_index_is_outside_the_vault_in_an_owner_only_folder(vault: Path, tmp_path: Path) -> None:
    _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    path = note_index.index_path(vault.resolve())
    home = Path(os.environ["HOME"])
    assert path.parent == home / ".local" / "state" / "scout" / hook_paths.NOTE_INDEX_NAME
    assert path.is_file() and not path.is_relative_to(vault.resolve())
    assert not [p for p in vault.rglob("*") if p.suffix == ".sqlite" or "note-index" in p.name]
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600
    assert sorted(p.name for p in path.parent.iterdir()) == [path.name]  # no journal left beside it
    path.chmod(0o644)  # made by another umask
    path.parent.chmod(0o755)
    _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    other = tmp_path / "other-vault"
    other.mkdir()
    assert note_index.index_path(other.resolve()) != path  # one file per vault


def test_the_note_index_folder_is_protected_from_runs(vault: Path) -> None:
    folder = note_index.index_path(vault.resolve()).parent
    assert hook_paths.NOTE_INDEX_NAME in hook_paths.OWNER_STATE_NAMES
    assert hook_paths.protected_write(folder / "x.sqlite", vault, os.environ) == hook_paths.OWNER_STATE
    assert hook_paths.protected_token(f"ln victim ~/.local/state/scout/{hook_paths.NOTE_INDEX_NAME}/x")


@pytest.mark.parametrize(
    ("variable", "value", "sandboxed"),
    [("SCOUT_MODE", "consolidation", False), ("SCOUT_READER", "autonomous", False), (None, None, True)],
    ids=["scheduled", "another-reader", "sandboxed"],
)
def test_a_run_never_opens_or_writes_the_index(
    vault: Path, monkeypatch: pytest.MonkeyPatch, variable: str | None, value: str | None, sandboxed: bool
) -> None:
    """Review of #1031: a run's engine answers uncached by its own check, not by the kernel's refusal, so with no
    kernel sandbox it doesn't write the owner's index, and it never walks for labels it then throws away."""
    from scout.kb import read
    from scout.sandbox import backend

    path = _clear_index(vault)
    if variable is not None:
        monkeypatch.setenv(variable, value or "")
    monkeypatch.setattr(backend, "current", lambda: SimpleNamespace(inside=lambda: sandboxed))
    walks: list[Path] = []
    real = read.all_labels
    monkeypatch.setattr(read, "all_labels", lambda v, *a, **k: walks.append(v) or real(v, *a, **k))
    assert note_index.in_a_run()
    assert note_index.backlinks(vault.resolve(), OWNER, "knowledge-base/people/priya.md") is None
    assert walks == []
    monkeypatch.setattr(note_index, "_kb_notes", lambda *a: pytest.fail("walked for a graph snapshot"))
    for _ in range(3):
        assert _load(vault)[1] == "loaded"
    # And whatever asks the index directly (a stored graph's save) never opens it.
    assert note_index._with_index(vault.resolve(), "x", lambda con: pytest.fail("opened the index")) is None
    assert not list(path.parent.iterdir())


def test_the_owner_is_not_taken_for_a_run(monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.sandbox import backend

    monkeypatch.delenv("SCOUT_MODE", raising=False)
    monkeypatch.delenv("SCOUT_READER", raising=False)
    monkeypatch.setattr(backend, "current", lambda: SimpleNamespace(inside=lambda: False))
    assert not note_index.in_a_run()
    assert note_index.in_a_run({"SCOUT_MODE": "dream"})


def _falls_back_uncached(vault: Path) -> None:
    assert note_index.backlinks(vault.resolve(), OWNER, "knowledge-base/people/priya.md") is None
    rows = FilesBackend(vault, OWNER).backlinks("knowledge-base/people/priya.md")
    assert rows == _uncached(vault, OWNER, "knowledge-base/people/priya.md") and rows


def _clear_index(vault: Path) -> Path:
    path = note_index.index_path(vault.resolve())
    path.parent.mkdir(parents=True, exist_ok=True)
    for p in path.parent.glob(path.name + "*"):
        p.unlink()
    return path


def test_the_index_is_never_written_through_a_symlink(vault: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere.sqlite"
    elsewhere.write_bytes(b"")
    _clear_index(vault).symlink_to(elsewhere)
    _falls_back_uncached(vault)
    assert elsewhere.read_bytes() == b""


def test_a_symlink_in_place_of_the_folder_is_not_followed(vault: Path, tmp_path: Path) -> None:
    folder = _clear_index(vault).parent
    folder.rmdir()
    attacker = tmp_path / "attacker"
    attacker.mkdir()
    folder.symlink_to(attacker)
    _falls_back_uncached(vault)
    assert list(attacker.iterdir()) == []


def test_a_folder_of_another_user_on_the_way_is_refused(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(note_index.owner_folder.os, "geteuid", lambda: os.getuid() + 1)
    assert note_index.backlinks(vault.resolve(), OWNER, "knowledge-base/people/priya.md") is None
    monkeypatch.undo()
    assert not note_index.index_path(vault.resolve()).exists()


def test_a_journal_of_its_own_left_beside_the_index_is_used(vault: Path) -> None:
    before = _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    path = note_index.index_path(vault.resolve())
    journal = path.with_name(path.name + "-journal")
    journal.write_bytes(b"")  # as a crash can leave it: the index's own, empty
    journal.chmod(0o600)
    assert _indexed(vault, OWNER, "knowledge-base/people/priya.md") == before


def test_a_folder_that_is_gone_is_not_the_same_folder(tmp_path: Path) -> None:
    folder = tmp_path / "gone"
    folder.mkdir()
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        assert owner_folder.same_folder(fd, folder)
        folder.rmdir()
        assert not owner_folder.same_folder(fd, folder)
    finally:
        os.close(fd)


def test_a_script_hard_linked_at_the_index_keeps_its_mode_and_bytes(vault: Path, tmp_path: Path) -> None:
    script = tmp_path / "tool.sh"
    script.write_bytes(b"#!/bin/sh\necho hi\n")
    script.chmod(0o755)
    os.link(script, _clear_index(vault))
    _falls_back_uncached(vault)
    assert script.stat().st_mode & 0o777 == 0o755
    assert script.read_bytes() == b"#!/bin/sh\necho hi\n"


def test_an_empty_file_hard_linked_at_the_index_gets_no_rows(vault: Path, tmp_path: Path) -> None:
    empty = tmp_path / "notes.txt"
    empty.write_bytes(b"")
    os.link(empty, _clear_index(vault))
    _falls_back_uncached(vault)
    assert empty.read_bytes() == b""


def test_another_database_hard_linked_at_the_index_keeps_its_tables(vault: Path, tmp_path: Path) -> None:
    other = tmp_path / "app.sqlite"
    con = sqlite3.connect(other)
    con.execute("CREATE TABLE things (name TEXT)")
    con.execute("INSERT INTO things VALUES ('kept')")
    con.commit()
    con.close()
    os.link(other, _clear_index(vault))
    _falls_back_uncached(vault)
    con = sqlite3.connect(other)
    try:
        assert con.execute("SELECT name FROM things").fetchall() == [("kept",)]
    finally:
        con.close()


@pytest.mark.parametrize("suffix", ["-journal", "-wal", "-shm"])
def test_a_file_hard_linked_at_a_journal_name_is_left_alone(vault: Path, tmp_path: Path, suffix: str) -> None:
    path = note_index.index_path(vault.resolve())
    _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    config = tmp_path / "settings.conf"
    config.write_bytes(b"key = value\n" * 10)
    os.link(config, path.with_name(path.name + suffix))
    _falls_back_uncached(vault)
    assert config.read_bytes() == b"key = value\n" * 10


def test_a_journal_linked_after_its_check_is_caught_by_the_open(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = note_index.index_path(vault.resolve())
    _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    config = tmp_path / "settings.conf"
    config.write_bytes(b"key = value\n")
    os.link(config, path.with_name(path.name + "-journal"))
    real_stat = os.stat

    def before_the_link(p: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if kwargs.get("dir_fd") is not None and str(p).endswith("-journal"):
            return real_stat(path)
        return real_stat(p, *args, **kwargs)

    monkeypatch.setattr(os, "stat", before_the_link)
    assert note_index.backlinks(vault.resolve(), OWNER, "knowledge-base/people/priya.md") is None
    monkeypatch.undo()
    assert config.read_bytes() == b"key = value\n"


def test_a_fifo_at_a_journal_name_is_never_opened(vault: Path) -> None:
    path = note_index.index_path(vault.resolve())
    _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    os.mkfifo(path.with_name(path.name + "-wal"))
    _falls_back_uncached(vault)


def _swap_folder_when(monkeypatch: pytest.MonkeyPatch, vault: Path, attacker: Path, *, after_check: bool) -> None:
    """Replace the index folder with a symlink to ``attacker``: as the folder is opened, or once the file is checked."""
    folder = note_index.index_path(vault.resolve()).parent

    def swap() -> None:
        os.rename(folder, folder.with_name("moved"))
        folder.symlink_to(attacker)

    if after_check:
        real = note_index._check_sides

        def then_swap(fd: int, name: str) -> None:
            real(fd, name)
            swap()

        monkeypatch.setattr(note_index, "_check_sides", then_swap)
        return
    real_open = os.open

    def opener(p: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if str(p) == hook_paths.NOTE_INDEX_NAME and not folder.is_symlink():
            swap()
        return real_open(p, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", opener)


@pytest.mark.parametrize("after_check", [False, True], ids=["as-the-folder-opens", "after-the-checks"])
def test_a_folder_swapped_for_a_symlink_gets_no_rows(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after_check: bool
) -> None:
    """Review of #1031: a folder swapped for a symlink between the check and the open made the index, private rows
    included, in a folder of the swapper's choosing."""
    _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    attacker = tmp_path / "attacker"
    attacker.mkdir()
    _swap_folder_when(monkeypatch, vault, attacker, after_check=after_check)
    assert note_index.backlinks(vault.resolve(), OWNER, "knowledge-base/people/priya.md") is None
    monkeypatch.undo()
    assert all(p.stat().st_size == 0 for p in attacker.iterdir())  # at most the empty file SQLite's open makes


def test_an_index_swapped_after_its_check_is_not_used(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    path = note_index.index_path(vault.resolve())
    real = note_index._check_sides

    def swap(fd: int, name: str) -> None:
        real(fd, name)
        swapped = path.with_name("swapped")
        swapped.write_bytes(path.read_bytes())
        os.replace(swapped, path)

    monkeypatch.setattr(note_index, "_check_sides", swap)
    assert note_index.backlinks(vault.resolve(), OWNER, "knowledge-base/people/priya.md") is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into a read-only folder")
def test_an_owner_folder_that_cant_be_made_falls_back(vault: Path) -> None:
    """As in a sandboxed run, which may not write the owner's folder: every call answers uncached."""
    parent = note_index.index_path(vault.resolve()).parent.parent
    parent.mkdir(parents=True)
    parent.chmod(0o555)
    try:
        _falls_back_uncached(vault)
        assert "Priya" in load_graph(vault, OWNER).entities
    finally:
        parent.chmod(0o755)


def test_a_file_in_place_of_the_folder_falls_back(vault: Path) -> None:
    folder = note_index.index_path(vault.resolve()).parent
    folder.parent.mkdir(parents=True)
    folder.write_text("a file where the folder should be", encoding="utf-8")
    _falls_back_uncached(vault)


def test_a_damaged_index_that_cannot_be_deleted_falls_back(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    path = note_index.index_path(vault.resolve())
    path.write_bytes(b"not a database at all " * 64)
    real_unlink = os.unlink

    def refuse(p: Any, *args: Any, **kwargs: Any) -> None:
        if str(p) == path.name:
            raise PermissionError(13, "Permission denied", str(p))
        real_unlink(p, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", refuse)
    want = _uncached(vault, OWNER, "knowledge-base/people/priya.md")
    assert note_index.backlinks(vault.resolve(), OWNER, "knowledge-base/people/priya.md") is None
    assert FilesBackend(vault, OWNER).backlinks("knowledge-base/people/priya.md") == want
    assert path.read_bytes().startswith(b"not a database")


def test_any_other_error_in_the_index_falls_back(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def odd(*args: Any) -> Any:
        raise UnicodeEncodeError("utf-8", "\udcff", 0, 1, "surrogates not allowed")

    monkeypatch.setattr(note_index, "_backlinks", odd)
    assert note_index.backlinks(vault.resolve(), OWNER, "knowledge-base/people/priya.md") is None
    rows = FilesBackend(vault, OWNER).backlinks("knowledge-base/people/priya.md")
    assert rows == _uncached(vault, OWNER, "knowledge-base/people/priya.md") and rows


def test_a_placeholder_key_is_left_to_the_export(vault: Path) -> None:
    assert note_index.backlinks(vault.resolve(), OWNER, "issueref:PROJ-1234") is None
    rows = FilesBackend(vault, OWNER).backlinks("issueref:PROJ-1234")
    assert [r["source"] for r in rows] == [PRIVATE]


def test_an_unreadable_note_has_no_rows_and_is_tried_again(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = Path.read_bytes

    def flaky(self: Path) -> bytes:
        if self.name == "widgets.md":
            raise PermissionError("denied")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", flaky)
    rows = _indexed(vault, OWNER, "knowledge-base/people/priya.md")
    assert all(not r["source"].endswith("widgets.md") for r in rows)
    monkeypatch.setattr(Path, "read_bytes", real)
    assert _reread(vault) == 1
    _assert_parity(vault)


# ----- graph snapshots -------------------------------------------------------------


def _graph_state(graph: Any) -> tuple[Any, ...]:
    return (
        graph.entities,
        graph.relationships,
        graph.parse_errors,
        graph.bad_relationships,
        graph._slug_index,
        graph._alias_index,
        graph.reader,
        str(graph.vault),
        graph.kb_root,
        graph.schema,
    )


def _load(vault: Path, reader: str = OWNER) -> tuple[Any, str]:
    clear_frontmatter_cache()
    with timing.recording() as t:
        graph = load_graph(vault, reader)
    return graph, str(t.counts.get("graph", "loaded"))


def test_a_full_readers_graph_comes_from_the_snapshot_until_a_note_changes(vault: Path) -> None:
    _write(vault, "knowledge-base/topics/broken.md", "---\nname: [unclosed\n---\n# Broken\n")
    _write(vault, "knowledge-base/topics/dated.md", "---\nname: Dated\ntype: topic\nsince: 2026-01-02\n---\n")
    _write(vault, "knowledge-base/people/odd.md", "---\nname: Odd\ntype: person\nrelationships: Priya\n---\n")
    first, how = _load(vault)
    assert how == "loaded" and first.parse_errors and first.bad_relationships and "Dated" in first.entities
    assert _load(vault)[1] == "loaded"  # the second load with the same inputs stores the graph
    second, how = _load(vault)
    assert how == "snapshot"
    assert _graph_state(second) == _graph_state(first)
    assert second.related("Priya") == first.related("Priya") and second.related("Priya")

    _write(vault, "knowledge-base/people/priya.md", "---\nname: Priya\ntype: person\n---\n# Priya\n")
    os.utime(vault / "knowledge-base/people/priya.md", (SETTLED + 60, SETTLED + 60))
    third, how = _load(vault)
    assert how == "loaded" and third.related("Priya") == []
    _load(vault)
    assert _load(vault)[1] == "snapshot"


def test_a_vault_edited_before_every_load_never_stores_a_graph(vault: Path) -> None:
    priya = vault / "knowledge-base/people/priya.md"
    for i in range(4):
        _write(vault, "knowledge-base/people/priya.md", priya.read_text() + f"\nEdit {i}.\n")
        os.utime(priya, (SETTLED + i, SETTLED + i))
        assert _load(vault)[1] == "loaded"
    with sqlite3.connect(note_index.index_path(vault.resolve())) as con:
        assert con.execute("SELECT name FROM graphs").fetchall() == [("seen",)]


def test_a_schema_or_policy_change_misses_the_snapshot(vault: Path) -> None:
    _load(vault)
    _load(vault)
    assert _load(vault)[1] == "snapshot"
    schema = vault / "knowledge-base/ontology/schema.yaml"
    _write(vault, "knowledge-base/ontology/schema.yaml", (Path(note_index.__file__).parent / "schema.yaml").read_text())
    assert _load(vault)[1] == "loaded"
    assert _load(vault)[1] == "loaded"
    assert _load(vault)[1] == "snapshot"
    _write(vault, "knowledge-base/ontology/schema.yaml", schema.read_text() + "\n# an edit\n")
    os.utime(schema, (SETTLED + 60, SETTLED + 60))
    assert _load(vault)[1] == "loaded"
    _write(
        vault,
        "scout-config.yaml",
        'privacy:\n  visibility_defaults:\n    - {glob: "knowledge-base/projects/**", visibility: private}\n',
    )
    graph, how = _load(vault)
    assert how == "loaded" and graph.entities["Widgets"]["_label"]["visibility"] == "private"


def test_a_snapshot_built_by_other_engine_code_is_not_used(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _load(vault)
    _load(vault)
    assert _load(vault)[1] == "snapshot"
    monkeypatch.setattr(note_index, "_engine_stamp", lambda: "an edited checkout")
    assert _load(vault)[1] == "loaded"


def test_the_engine_stamp_sees_an_added_edited_or_removed_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "scout"
    (root / "kb" / "usage").mkdir(parents=True)
    (root / "kb" / "__pycache__").mkdir()
    (root / "cli.py").write_text("a = 1\n")
    deep = root / "kb" / "usage" / "deep.py"
    monkeypatch.setattr(note_index, "__file__", str(root / "kb" / "note_index.py"))

    def stamp() -> str:
        note_index._engine_stamp.cache_clear()
        return note_index._engine_stamp()

    try:
        stamps = [stamp()]
        deep.write_text("b = 1\n")
        stamps.append(stamp())
        deep.write_text("b = 11\n")
        stamps.append(stamp())
        assert len(set(stamps)) == 3
        (root / "kb" / "__pycache__" / "made.py").write_text("")
        (root / "kb" / "schema.yaml").write_text("")
        assert stamp() == stamps[-1]
        deep.unlink()
        assert stamp() == stamps[0]
    finally:
        note_index._engine_stamp.cache_clear()


def test_a_stored_graph_has_the_schema_without_parsing_it_again(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb.ontology import KnowledgeGraph

    loaded = [_load(vault)[0], _load(vault)[0]][0]
    monkeypatch.setattr(KnowledgeGraph, "_load_schema", lambda self: pytest.fail("parsed the schema"))
    graph, how = _load(vault)
    assert how == "snapshot" and graph.schema == loaded.schema and graph.schema["entity_types"]


def test_a_narrowed_reader_never_uses_or_stores_a_snapshot(vault: Path) -> None:
    owner, _ = _load(vault)
    other, how = _load(vault, ELSEWHERE)
    assert how == "loaded" and "Sam" not in other.entities and "Sam" in owner.entities
    again, how = _load(vault, ELSEWHERE)
    assert how == "loaded" and _graph_state(again) == _graph_state(other)


def test_a_snapshot_is_not_stored_while_a_note_is_being_written(vault: Path) -> None:
    _write(vault, "knowledge-base/notes/fresh.md", "---\nname: Fresh\ntype: topic\n---\n", settled=False)
    for _ in range(3):
        assert _load(vault)[1] == "loaded"


def test_a_graph_without_an_exact_stored_form_is_loaded_each_time(vault: Path) -> None:
    _write(vault, "knowledge-base/topics/odd.md", "---\nname: Odd\ntype: topic\nratio: .nan\n---\n")
    for _ in range(3):
        assert _load(vault)[1] == "loaded"


@pytest.mark.parametrize(
    "broken",
    [
        '{"entities": [], "relationships": [], "parse_errors": []}',
        '{"entities": {"X": 1}, "relationships": [], "parse_errors": []}',
        '{"entities": ' + "[" * 100_000 + "]" * 100_000 + ', "relationships": [], "parse_errors": []}',
    ],
    ids=["not-a-dict", "entity-not-a-dict", "deeply-nested"],
)
def test_a_broken_snapshot_is_replaced(vault: Path, broken: str) -> None:
    first, _ = _load(vault)
    _load(vault)
    with sqlite3.connect(note_index.index_path(vault.resolve())) as con:
        con.execute("UPDATE graphs SET data = ? WHERE name = 'full'", (broken,))
    graph, how = _load(vault)
    assert how == "loaded" and _graph_state(graph) == _graph_state(first)
    assert _load(vault)[1] == "snapshot"


def test_a_graph_loads_when_the_index_cant_be_used(vault: Path) -> None:
    folder = note_index.index_path(vault.resolve()).parent
    folder.parent.mkdir(parents=True)
    folder.write_text("a file where the folder should be", encoding="utf-8")
    first, how = _load(vault)
    assert how == "loaded" and "Priya" in first.entities
    assert _load(vault)[1] == "loaded"


def test_a_graph_store_with_no_exact_form_is_skipped(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb import read as kb_read

    graph, _ = _load(vault)
    monkeypatch.setattr(kb_read, "_dec", lambda value: {})  # a lossy round trip
    note_index.save_graph_snapshot(vault.resolve(), ("fingerprint",), graph)
    with sqlite3.connect(note_index.index_path(vault.resolve())) as con:
        assert con.execute("SELECT fingerprint FROM graphs WHERE name = 'full'").fetchall() == []


def test_one_note_of_repeated_aliases_isnt_stored_however_many_notes_there_are(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.kb import read as kb_read

    monkeypatch.setattr(kb_read, "MAX_ENCODED", 200)
    graph, _ = _load(vault)
    graph.entities.update({f"Note {i}": {"name": f"Note {i}", "type": "topic"} for i in range(100)})

    def stored(fingerprint: str) -> bool:
        note_index.save_graph_snapshot(vault.resolve(), (fingerprint,), graph)
        with sqlite3.connect(note_index.index_path(vault.resolve())) as con:
            return con.execute("SELECT name FROM graphs WHERE fingerprint = ?", (fingerprint,)).fetchall() == [
                ("full",)
            ]

    assert stored("ordinary notes")
    value: list[object] = ["x", "x"]
    for _ in range(11):  # about 8,000 values: far over one note's share, well under a hundred notes'
        value = [value, value]
    graph.entities["Odd"] = {"name": "Odd", "type": "topic", "x": value}
    assert not stored("one odd note")


def test_a_kb_root_outside_the_vault_or_a_missing_schema_still_fails_as_before(vault: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside-kb"
    outside.mkdir()
    with pytest.raises(KBError):
        load_graph(vault, OWNER, kb_root=str(outside))
    with pytest.raises(KBSchemaError):
        load_graph(vault, OWNER, schema=str(tmp_path / "missing-schema.yaml"))


def test_a_snapshot_miss_walks_the_kb_once_and_a_reload_walks_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.kb import ontology

    real = ontology.notes_under
    walks: list[str] = []

    def counted(*args: Any, **kwargs: Any) -> list[str]:
        walks.append("walk")
        return real(*args, **kwargs)

    monkeypatch.setattr(ontology, "notes_under", counted)
    graph, how = _load(vault)
    assert how == "loaded" and walks == []  # the load used the snapshot check's walk
    _write(vault, "knowledge-base/notes/later.md", "---\nname: Later\ntype: topic\n---\n")
    graph.load()
    assert walks == ["walk"] and "Later" in graph.entities
