"""The one-time upgrade step that moves a vault from the research queue onto the Lab (Lab plan 4, Task 1)."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scout.errors import LabError
from scout.lab import migration, ops, paths

FIXTURES = Path(__file__).parent.parent / "fixtures" / "lab"
NOW = dt.datetime(2026, 11, 29, 9, 30, tzinfo=dt.UTC)
QUEUE = "knowledge-base/research-queue"

OPENING = (
    "Research before the Lab lived in the research queue, in knowledge-base/research-queue/. "
    "Those files stay as history; runs no longer read them."
)


def _git(vault: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=vault, check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    vault = tmp_path / "vault"
    vault.mkdir()
    _git(vault, "init", "-q")
    _git(vault, "config", "user.name", "alex")
    _git(vault, "config", "user.email", "alex@example.com")
    _git(vault, "config", "commit.gpgsign", "false")
    return vault


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(vault: Path, subject: str, *rels: str) -> None:
    _git(vault, "add", "-A", "--", *rels)
    _git(vault, "commit", "-q", "-m", subject)


def _queue_item(vault: Path, name: str, title: str | None, status: str, extra: str = "", heading: str = "") -> str:
    rel = f"{QUEUE}/{name}.md"
    front = f'title: "{title}"\n' if title is not None else ""
    _write(vault, rel, f"---\n{front}status: {status}\npriority: medium\n{extra}---\n{heading}\nBody.\n")
    return rel


def _planted(vault: Path) -> tuple[str, str]:
    """One normal open item, one done item and one private in-progress item; returns the two open paths."""
    normal = _queue_item(vault, "2026-04-02-summary-drift", "Summary drift", "open")
    _queue_item(vault, "2026-04-03-cache-warmup", "Cache warmup", "done")
    private = _queue_item(
        vault, "2026-04-04-hidden-thing", "Hidden thing", "in-progress", extra="visibility: private\n"
    )
    return normal, private


def _section(vault: Path) -> str:
    text = paths.index_path(vault).read_text(encoding="utf-8")
    return text.split("## Before the lab\n", 1)[1]


def _marker(vault: Path) -> Path:
    return vault / migration.MARKER


def test_migrate_writes_before_the_lab_and_a_pending_marker(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    normal, private = _planted(vault)
    _write(vault, "knowledge-base/topics/ml/drift.md", "# Drift\n")
    _commit(vault, "research [01:11]: drift notes", "knowledge-base")

    result = migration.migrate(vault, now=NOW)

    assert result == {"migrated": True, "open_items": 2, "topic_notes": 1}
    assert _section(vault) == (
        f"{OPENING}\n\nOpen when the Lab started:\n- [[2026-04-02-summary-drift]] — Summary drift\n"
        "- 1 private item, not listed.\n"
    )
    text = paths.index_path(vault).read_text(encoding="utf-8")
    assert "Hidden thing" not in text and "hidden-thing" not in text and "cache-warmup" not in text
    state = migration.read_state(vault)
    assert state is not None
    assert state.state == "grouping-pending"
    assert state.started == "2026-11-29T09:30"
    assert state.finished is None
    assert state.proposals == []
    assert state.queue_items == [normal, private]
    assert set(json.loads(_marker(vault).read_text(encoding="utf-8"))) == {
        "state",
        "started",
        "finished",
        "proposals",
        "queue_items",
    }


def test_private_items_are_counted_in_the_plural(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    for n in (1, 2):
        _queue_item(vault, f"2026-04-0{n}-secret", f"Secret {n}", "open", extra="visibility: private\n")
    migration.migrate(vault, now=NOW)
    assert _section(vault) == f"{OPENING}\n\nOpen when the Lab started:\n- 2 private items, not listed.\n"


def test_topic_notes_alone_migrate_with_no_open_items(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    _queue_item(vault, "2026-04-03-cache-warmup", "Cache warmup", "done")
    _write(vault, "knowledge-base/topics/ml/drift.md", "# Drift\n")
    _commit(vault, "research: drift notes", "knowledge-base")

    assert migration.migrate(vault, now=NOW) == {"migrated": True, "open_items": 0, "topic_notes": 1}
    assert _section(vault) == f"{OPENING}\n\nOpen when the Lab started:\nNo open items.\n"
    state = migration.read_state(vault)
    assert state is not None and state.state == "grouping-pending" and state.queue_items == []


def test_migrate_twice_changes_nothing(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    _planted(vault)
    migration.migrate(vault, now=NOW)
    index_before = paths.index_path(vault).read_bytes()
    marker_before = _marker(vault).read_bytes()
    index_mtime = paths.index_path(vault).stat().st_mtime_ns
    marker_mtime = _marker(vault).stat().st_mtime_ns

    result = migration.migrate(vault, now=NOW + dt.timedelta(hours=1))

    assert result == {"migrated": False, "state": "grouping-pending"}
    assert paths.index_path(vault).read_bytes() == index_before
    assert _marker(vault).read_bytes() == marker_before
    assert paths.index_path(vault).stat().st_mtime_ns == index_mtime
    assert _marker(vault).stat().st_mtime_ns == marker_mtime
    assert paths.index_path(vault).read_text(encoding="utf-8").count("## Before the lab") == 1


def test_a_done_marker_is_never_migrated_again(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    assert migration.migrate(vault, now=NOW) == {"migrated": False, "state": "done"}
    marker_before = _marker(vault).read_bytes()

    _queue_item(vault, "2026-12-01-late-item", "Late item", "open")
    assert migration.migrate(vault, now=NOW) == {"migrated": False, "state": "done"}
    assert _marker(vault).read_bytes() == marker_before
    assert not paths.lab_dir(vault).exists()


def test_nothing_to_migrate_marks_done_and_creates_no_lab_folder(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    _queue_item(vault, "2026-04-03-cache-warmup", "Cache warmup", "done")
    _write(vault, "knowledge-base/topics/ml/drift.md", "# Drift\n")
    _commit(vault, "consolidation [08:00]: drift notes", "knowledge-base")

    assert migration.migrate(vault, now=NOW) == {"migrated": False, "state": "done"}

    assert not paths.lab_dir(vault).exists()
    state = migration.read_state(vault)
    assert state == migration.MigrationState(
        state="done", started="2026-11-29T09:30", finished="2026-11-29T09:30", proposals=[], queue_items=[]
    )


def test_a_vault_that_never_had_a_queue_is_done_whatever_research_runs_wrote(tmp_path: Path) -> None:
    """Ruling R8: neither queue path means the vault never had a queue (this release seeds neither), so the
    topic notes Lab-era research runs wrote start no grouping run."""
    vault = _repo(tmp_path)
    _write(vault, "knowledge-base/topics/ml/drift.md", "# Drift\n")
    _commit(vault, "research [01:11]: drift notes", "knowledge-base")

    assert migration.migrate(vault, now=NOW) == {"migrated": False, "state": "done"}

    assert migration.read_state(vault) == migration.MigrationState(
        "done", "2026-11-29T09:30", "2026-11-29T09:30", [], []
    )
    assert not paths.lab_dir(vault).exists()


def test_a_single_file_queue_still_counts_as_a_queue(tmp_path: Path) -> None:
    """The older single-file queue (``research-queue.md``) is a queue too: its vault's research notes migrate."""
    vault = _repo(tmp_path)
    _write(vault, "knowledge-base/research-queue.md", "# Research queue\n")
    _write(vault, "knowledge-base/topics/ml/drift.md", "# Drift\n")
    _commit(vault, "research [01:11]: drift notes", "knowledge-base")

    assert migration.migrate(vault, now=NOW) == {"migrated": True, "open_items": 0, "topic_notes": 1}
    assert _section(vault) == f"{OPENING}\n\nOpen when the Lab started:\nNo open items.\n"


def test_a_vault_with_no_queue_and_no_repo_marks_done(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    assert migration.research_topic_notes(vault) == []
    assert migration.open_queue_items(vault) == []
    assert migration.migrate(vault, now=NOW) == {"migrated": False, "state": "done"}
    assert not paths.lab_dir(vault).exists()


def test_research_topic_notes_are_the_research_runs_own(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    topics = "knowledge-base/topics/ml"
    _write(vault, f"{topics}/a.md", "# A\n")
    _write(vault, "knowledge-base/sources/2026-11/x.md", "# X\n")
    _commit(vault, "research [01:11]: a, and a source", "knowledge-base")
    _write(vault, f"{topics}/b.md", "# B\n")
    _commit(vault, "consolidation [08:00]: b", "knowledge-base")
    _write(vault, f"{topics}/c.md", "# C\n")
    _commit(vault, "research: c (older subject form)", "knowledge-base")
    _write(vault, f"{topics}/gone.md", "# Gone\n")
    _commit(vault, "research [14:00]: gone", "knowledge-base")
    (vault / topics / "gone.md").unlink()
    _commit(vault, "scout: drop gone", "knowledge-base")
    _write(vault, f"{topics}/a.md", "# A, again\n")
    _write(vault, f"{topics}/d.md", "# D\n")
    _commit(vault, "researcher: d is not a research run", "knowledge-base")
    _write(vault, f"{topics}/e.md", "# E\n")
    _git(vault, "add", "--", f"{topics}/e.md")
    # A subject that isn't UTF-8 (Latin-1 bytes) is read, not fatal.
    subprocess.run([b"git", b"commit", b"-q", b"-m", b"research: caf\xe9 notes"], cwd=vault, check=True)

    assert migration.research_topic_notes(vault) == [f"{topics}/a.md", f"{topics}/c.md", f"{topics}/e.md"]


def test_index_pages_alone_do_not_start_the_grouping(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    _write(vault, "knowledge-base/topics/topics.md", "# Topics\n")
    _write(vault, "knowledge-base/topics/ml/ml.md", "# ML\n")
    _commit(vault, "research [01:11]: index pages only", "knowledge-base")

    assert migration.research_topic_notes(vault) == []
    assert migration.migrate(vault, now=NOW) == {"migrated": False, "state": "done"}
    assert not paths.lab_dir(vault).exists()


def test_an_empty_repo_with_no_commits_marks_done(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    assert migration.research_topic_notes(vault) == []
    assert migration.migrate(vault, now=NOW) == {"migrated": False, "state": "done"}
    state = migration.read_state(vault)
    assert state is not None and state.state == "done"


@pytest.mark.parametrize("failing", [("log",), ("log", "rev-parse")], ids=["log", "every-call"])
def test_a_failing_git_log_raises_and_writes_no_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: tuple[str, ...]
) -> None:
    vault = _repo(tmp_path)
    _queue_item(vault, "2026-04-03-cache-warmup", "Cache warmup", "done")  # a vault that had a queue
    _write(vault, "knowledge-base/topics/ml/drift.md", "# Drift\n")
    _commit(vault, "research [01:11]: drift notes", "knowledge-base")
    real = migration.git_bytes

    def broken(repo: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess[bytes]:
        if args[0] in failing:
            return subprocess.CompletedProcess(["git", *args], 128, b"", b"fatal: detected dubious ownership\n")
        return real(repo, *args, check=check)

    monkeypatch.setattr(migration, "git_bytes", broken)
    with pytest.raises(LabError, match="dubious ownership"):
        migration.research_topic_notes(vault)
    with pytest.raises(LabError, match="dubious ownership"):
        migration.migrate(vault, now=NOW)
    assert not _marker(vault).exists()
    assert not paths.lab_dir(vault).exists()


def test_a_path_rule_makes_a_queue_item_private(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    _write(
        vault,
        "scout-config.yaml",
        "privacy:\n  visibility_defaults:\n    - glob: 'knowledge-base/research-queue/2026-04-05-*'\n"
        "      visibility: private\n",
    )
    _queue_item(vault, "2026-04-02-summary-drift", "Summary drift", "open")
    _queue_item(vault, "2026-04-05-ruled-private", "Ruled private", "open")

    assert migration.migrate(vault, now=NOW) == {"migrated": True, "open_items": 2, "topic_notes": 0}

    assert _section(vault) == (
        f"{OPENING}\n\nOpen when the Lab started:\n- [[2026-04-02-summary-drift]] — Summary drift\n"
        "- 1 private item, not listed.\n"
    )
    text = paths.index_path(vault).read_text(encoding="utf-8")
    assert "Ruled private" not in text and "ruled-private" not in text


def test_open_queue_items_read_status_title_and_visibility(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    _queue_item(vault, "2026-04-01-titled", "From frontmatter", "open")
    _queue_item(vault, "2026-04-02-headed", None, "in_progress", heading="# From the heading")
    _write(vault, f"{QUEUE}/2026-04-03-bare.md", "No frontmatter, no heading.\n")
    _queue_item(vault, "2026-04-04-done", "Finished", "done")
    _queue_item(vault, "2026-04-05-private", "Kept close", "open", extra="visibility: private\n")
    _write(vault, f"{QUEUE}/notes/nested.md", "---\nstatus: open\n---\n")

    items = migration.open_queue_items(vault)

    assert items == [
        migration.QueueItem(f"{QUEUE}/2026-04-01-titled.md", "From frontmatter", "open", "normal"),
        migration.QueueItem(f"{QUEUE}/2026-04-02-headed.md", "From the heading", "in_progress", "normal"),
        migration.QueueItem(f"{QUEUE}/2026-04-03-bare.md", "2026-04-03-bare", "", "normal"),
        migration.QueueItem(f"{QUEUE}/2026-04-05-private.md", "Kept close", "open", "private"),
    ]


def test_existing_threads_are_kept(tmp_path: Path) -> None:
    vault = _repo(tmp_path)
    shutil.copytree(FIXTURES / "summary-drift", paths.thread_dir(vault, "summary-drift"))
    ops.write_index(vault)
    front_before = paths.front_page(vault, "summary-drift").read_bytes()
    _planted(vault)

    assert migration.migrate(vault, now=NOW)["migrated"] is True

    assert paths.front_page(vault, "summary-drift").read_bytes() == front_before
    text = paths.index_path(vault).read_text(encoding="utf-8")
    active = text.split("## Active\n", 1)[1].split("## Paused", 1)[0]
    assert "[[summary-drift]] — What is the cheapest signal" in active
    assert "- [[2026-04-02-summary-drift]] — Summary drift" in _section(vault)
    sections = [ln for ln in text.splitlines() if ln.startswith("## ")]
    assert sections == ["## Needs you", "## Active", "## Paused", "## Closed", "## Before the lab"]


def test_a_vault_migrated_on_another_clone_is_done_here(tmp_path: Path) -> None:
    """Ruling R7: the marker is host state, so a second clone has none; the committed section says it's done."""
    vault = _repo(tmp_path)
    _planted(vault)
    _write(vault, "knowledge-base/topics/ml/drift.md", "# Drift\n")
    _commit(vault, "research [01:11]: drift notes", "knowledge-base")
    ops.set_before_the_lab(vault, "Migrated on the other clone.\n")
    _commit(vault, "research [02:00]: past research grouped into 6 proposed threads", "knowledge-base/lab")
    index_before = paths.index_path(vault).read_bytes()
    assert not _marker(vault).exists()

    result = migration.migrate(vault, now=NOW)

    assert result == {"migrated": False, "state": "done"}
    assert paths.index_path(vault).read_bytes() == index_before
    state = migration.read_state(vault)
    assert state == migration.MigrationState("done", "2026-11-29T09:30", "2026-11-29T09:30", [], [])


def test_a_section_cut_short_on_this_clone_migrates_in_full(tmp_path: Path) -> None:
    """The section is written before the marker: if the step stops between them, the section isn't committed yet,
    so the next update runs the step again in full rather than taking it for another clone's."""
    vault = _repo(tmp_path)
    _planted(vault)
    ops.set_before_the_lab(vault, "Half-way.\n")
    assert not _marker(vault).exists()

    assert migration.migrate(vault, now=NOW) == {"migrated": True, "open_items": 2, "topic_notes": 0}
    assert _section(vault).startswith(OPENING)
    state = migration.read_state(vault)
    assert state is not None and state.state == "grouping-pending"


def test_set_before_the_lab_replaces_the_section_and_write_index_keeps_it(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    ops.set_before_the_lab(vault, "First version.\n")
    ops.set_before_the_lab(vault, "Second version.\n\n- a line\n")
    text = paths.index_path(vault).read_text(encoding="utf-8")
    assert text.count("## Before the lab") == 1
    assert _section(vault) == "Second version.\n\n- a line\n"
    ops.write_index(vault)
    assert paths.index_path(vault).read_text(encoding="utf-8") == text


def test_set_before_the_lab_refuses_a_body_with_its_own_section(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    with pytest.raises(LabError, match="heading"):
        ops.set_before_the_lab(vault, "Text.\n\n## Another section\n")
    assert not paths.index_path(vault).exists()


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "[]",
        '{"state": "maybe", "started": "x", "finished": null, "proposals": [], "queue_items": []}',
        '{"state": "done", "started": "x", "finished": null, "proposals": "a", "queue_items": []}',
        '{"state": "done", "started": "x", "finished": null, "proposals": []}',
    ],
)
def test_a_corrupt_marker_raises(tmp_path: Path, content: str) -> None:
    vault = tmp_path / "vault"
    _marker(vault).parent.mkdir(parents=True)
    _marker(vault).write_text(content, encoding="utf-8")
    with pytest.raises(LabError, match=re.escape(migration.MARKER)):
        migration.read_state(vault)
    with pytest.raises(LabError):
        migration.migrate(vault, now=NOW)


def _dated_commit(vault: Path, subject: str, when: dt.datetime, *rels: str) -> None:
    _git(vault, "add", "-A", "--", *rels)
    stamp = when.isoformat()
    subprocess.run(
        ["git", "commit", "-q", "-m", subject],
        cwd=vault,
        check=True,
        capture_output=True,
        env={**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp},
    )


def test_sources_offers_the_60_newest_research_notes(tmp_path: Path) -> None:
    """Ruling R9: the grouping reads a bounded batch, the notes research runs touched last, newest first."""
    vault = _repo(tmp_path)
    start = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    notes = [f"knowledge-base/topics/ml/note-{n:02d}.md" for n in range(65)]
    for n, rel in enumerate(notes):
        _write(vault, rel, f"# Note {n}\n")
        _dated_commit(vault, f"research [01:{n:02d}]: note {n}", start + dt.timedelta(days=n), rel)
    # A later research run touches the oldest note again: it ranks by that latest touch.
    _write(vault, notes[0], "# Note 0, revisited\n")
    _dated_commit(vault, "research [02:00]: note 0 again", start + dt.timedelta(days=70), notes[0])
    # A later commit that isn't a research run's doesn't move a note up.
    _write(vault, notes[1], "# Note 1, edited\n")
    _dated_commit(vault, "consolidation [08:00]: note 1", start + dt.timedelta(days=80), notes[1])

    doc = migration.sources(vault, None, full=True)

    expected = [notes[0], *reversed(notes[6:])]  # notes 1-5 are the oldest and fall past the limit
    assert len(expected) == migration.SOURCE_NOTE_LIMIT == 60
    assert [n["path"] for n in doc["topic_notes"]] == expected
    assert doc["topic_notes_omitted"] == 5
    # The listing for the migration itself still counts every note.
    assert migration.research_topic_notes(vault) == sorted(notes)


def test_sources_moves_a_queue_item_already_in_a_thread(tmp_path: Path) -> None:
    """A resumed grouping run must not fold a queue item a proposal already gathered."""
    vault = _repo(tmp_path)
    normal, private = _planted(vault)
    migration.migrate(vault, now=NOW)
    ops.propose(vault, "early", "Early", "Is drift real?", ["Why?"], [("2026-04-02-Summary-Drift", "seen")])

    doc = migration.sources(vault, None, full=True)

    assert [i["path"] for i in doc["queue_items"]] == [private]
    assert doc["already_in_threads"] == [normal]
    assert doc["topic_notes_omitted"] == 0


def test_write_state_round_trips(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    assert migration.read_state(vault) is None
    state = migration.MigrationState(
        state="grouping-pending",
        started="2026-11-29T09:30",
        finished=None,
        proposals=["summary-drift"],
        queue_items=[f"{QUEUE}/a.md"],
    )
    migration.write_state(vault, state)
    assert migration.read_state(vault) == state
    with ops.lab_lock(vault):
        migration._write_state_unlocked(vault, state)
    assert migration.read_state(vault) == state


def _items(count: int) -> list[migration.QueueItem]:
    return [
        migration.QueueItem(f"{QUEUE}/2026-04-{n:03d}-item.md", f"Item {n}", "open", "normal") for n in range(count)
    ]


def test_before_the_lab_lists_at_most_the_cap_and_counts_the_rest() -> None:
    cap = migration.MAX_LISTED_QUEUE_ITEMS
    at_cap = migration.before_the_lab_body(_items(cap))
    assert at_cap.count("\n- [[") == cap
    assert "more open item" not in at_cap

    over = migration.before_the_lab_body(_items(cap + 1))
    assert over.count("\n- [[") == cap
    assert "- …and 1 more open item (see `knowledge-base/research-queue/`).\n" in over
    assert f"Item {cap - 1}\n" in over and f"Item {cap}\n" not in over

    many = migration.before_the_lab_body(_items(cap + 5))
    assert "- …and 5 more open items (see `knowledge-base/research-queue/`).\n" in many


def test_the_private_count_line_is_unchanged_beyond_the_cap() -> None:
    items = _items(migration.MAX_LISTED_QUEUE_ITEMS + 1)
    items.append(migration.QueueItem(f"{QUEUE}/2026-05-hidden.md", "Hidden", "open", "private"))
    body = migration.before_the_lab_body(items)
    assert body.endswith(
        "- …and 1 more open item (see `knowledge-base/research-queue/`).\n- 1 private item, not listed.\n"
    )
    assert "Hidden" not in body


def test_titles_cannot_make_wikilinks() -> None:
    item = migration.QueueItem(f"{QUEUE}/2026-04-01-x.md", "Why [[Priya]] and [a] [[b]]", "open", "normal")
    body = migration.before_the_lab_body([item])
    assert "- [[2026-04-01-x]] — Why \\[\\[Priya\\]\\] and \\[a\\] \\[\\[b\\]\\]\n" in body
    assert "[[Priya]]" not in body and "[[b]]" not in body
