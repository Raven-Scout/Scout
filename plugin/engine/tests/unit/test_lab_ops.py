from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import multiprocessing
import multiprocessing.synchronize
import re
import shutil
from pathlib import Path

import pytest

from scout.errors import LabError
from scout.lab import feed, ops, paths, refs, writer
from scout.lab.model import Thread, TimelineEntry
from scout.lab.parser import parse_front_page, parse_timeline

FIXTURES = Path(__file__).parent.parent / "fixtures" / "lab"
NOW = dt.datetime(2026, 11, 22, 9, 30, tzinfo=dt.UTC)


def _vault(tmp_path: Path, status: str = "active") -> Path:
    dest = paths.thread_dir(tmp_path, "summary-drift")
    shutil.copytree(FIXTURES / "summary-drift", dest)
    front = paths.front_page(tmp_path, "summary-drift")
    text = front.read_text(encoding="utf-8").replace("status: active", f"status: {status}", 1)
    front.write_text(text, encoding="utf-8")
    return tmp_path


def _front(vault: Path) -> str:
    return paths.front_page(vault, "summary-drift").read_text(encoding="utf-8")


def test_stamp_format() -> None:
    assert ops.stamp(Path("."), NOW) == "2026-11-22 09:30"


def test_approve_proposed(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "proposed")
    thread = ops.owner_verb(vault, "summary-drift", "approve", "alex", now=NOW)
    assert thread.status == "active"
    t = parse_front_page("summary-drift", _front(vault))
    assert t.status == "active"
    assert str(t.frontmatter["approved"]) == "2026-11-22"
    assert t.problems == []
    first = parse_timeline(paths.timeline_path(vault, "summary-drift").read_text(encoding="utf-8"))[0]
    assert (first.stamp, first.tag, first.bullets) == ("2026-11-22 09:30", "owner", ["**Approve:** by alex"])


def test_pause_with_reason_and_missing_timeline_created(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    paths.timeline_path(vault, "summary-drift").unlink()
    ops.owner_verb(vault, "summary-drift", "pause", "alex", reason="away this week", now=NOW)
    entries = parse_timeline(paths.timeline_path(vault, "summary-drift").read_text(encoding="utf-8"))
    assert entries[0].bullets == ["**Pause:** by alex — away this week"]
    assert parse_front_page("summary-drift", _front(vault)).status == "paused"


def test_illegal_transition(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    front_before = _front(vault)
    tl_before = paths.timeline_path(vault, "summary-drift").read_bytes()
    with pytest.raises(LabError, match="cannot resume an active thread"):
        ops.owner_verb(vault, "summary-drift", "resume", "alex", now=NOW)
    assert _front(vault) == front_before
    assert paths.timeline_path(vault, "summary-drift").read_bytes() == tl_before


def test_comment_on_paused_allowed_rejected_refused(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "paused")
    ops.comment(vault, "summary-drift", "thread", "alex", "still thinking", now=NOW)
    t = parse_front_page("summary-drift", _front(vault))
    assert t.comments[-1].text == "still thinking"
    assert t.comments[-1].stamp == "2026-11-22 09:30"

    rej = _vault(tmp_path / "r", "rejected")
    before = _front(rej)
    with pytest.raises(LabError, match="rejected"):
        ops.comment(rej, "summary-drift", "thread", "alex", "hello", now=NOW)
    with pytest.raises(LabError, match="rejected"):
        ops.reply(rej, "summary-drift", "thread", 1, "hi", now=NOW)
    assert _front(rej) == before


def test_reply_lands(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    ops.reply(vault, "summary-drift", "Q3", 2, "Noted.", now=NOW)
    t = parse_front_page("summary-drift", _front(vault))
    assert t.open[0].comments[1].replies[0].is_scout


def test_write_refuses_on_broken_heading(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    front = paths.front_page(vault, "summary-drift")
    front.write_text(_front(vault).replace("## Open questions", "## Questions to ask"), encoding="utf-8")
    before = front.read_bytes()
    with pytest.raises(LabError, match="heading"):
        ops.comment(vault, "summary-drift", "Q3", "alex", "hello", now=NOW)
    with pytest.raises(LabError, match="heading"):
        ops.owner_verb(vault, "summary-drift", "pause", "alex", now=NOW)
    assert front.read_bytes() == before


def test_unknown_status_line_does_not_block_comment(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    front = paths.front_page(vault, "summary-drift")
    front.write_text(
        _front(vault).replace("· planned ·", "· wobbling ·"),
        encoding="utf-8",
    )
    ops.comment(vault, "summary-drift", "thread", "alex", "fine", now=NOW)
    assert "- alex (2026-11-22 09:30): fine" in _front(vault)


def test_mutate_failure_writes_nothing(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    front = paths.front_page(vault, "summary-drift")
    before = front.read_bytes()

    def boom(_: str) -> str:
        raise LabError("nope")

    with pytest.raises(LabError):
        ops.mutate(vault, front, boom)
    assert front.read_bytes() == before


def test_lock_times_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ops, "LOCK_TIMEOUT_S", 0.2)
    with ops.lab_lock(tmp_path):
        # flock is per open-file-description, so a second acquisition in-process contends.
        with pytest.raises(LabError, match="lab write"), ops.lab_lock(tmp_path):
            pass


def test_require_active() -> None:
    t = parse_front_page("summary-drift", (FIXTURES / "summary-drift" / "summary-drift.md").read_text(encoding="utf-8"))
    ops.require_active(t)
    t.frontmatter["status"] = "paused"
    with pytest.raises(LabError, match="summary-drift is paused; research writes need an active thread"):
        ops.require_active(t)


def test_timeline_entry_type_used() -> None:
    assert TimelineEntry("2026-11-22 09:30", "owner", ["x"]).tag == "owner"


def test_owner_verb_on_fixture_timeline(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    ops.owner_verb(vault, "summary-drift", "pause", "alex", now=NOW)
    text = paths.timeline_path(vault, "summary-drift").read_text(encoding="utf-8")
    assert text.startswith("# Keeping cached summaries honest \u2014 timeline\n")
    entries = parse_timeline(text)
    assert [e.stamp for e in entries] == ["2026-11-22 09:30", "2026-11-21 01:11", "2026-11-20 13:05"]


def test_owner_verb_front_write_failure_restores_both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path)
    front, tl = paths.front_page(vault, "summary-drift"), paths.timeline_path(vault, "summary-drift")
    real = ops.atomic_write_text

    def flaky(path: Path | str, text: str, **kw: object) -> None:
        if Path(path) == front:
            raise OSError("disk full")
        real(path, text)

    before = (front.read_bytes(), tl.read_bytes())
    monkeypatch.setattr(ops, "atomic_write_text", flaky)
    with pytest.raises(OSError, match="disk full"):
        ops.owner_verb(vault, "summary-drift", "pause", "alex", now=NOW)
    assert (front.read_bytes(), tl.read_bytes()) == before

    tl.unlink()
    with pytest.raises(OSError, match="disk full"):
        ops.owner_verb(vault, "summary-drift", "pause", "alex", now=NOW)
    assert not tl.exists()


def test_owner_verb_bad_timeline_names_file(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    paths.timeline_path(vault, "summary-drift").write_text("no heading here\n", encoding="utf-8")
    with pytest.raises(LabError, match="summary-drift: cannot update summary-drift-timeline.md"):
        ops.owner_verb(vault, "summary-drift", "pause", "alex", now=NOW)


# --- concurrency -----------------------------------------------------------------------

N = 150


def _comment_worker(vault: str, barrier: multiprocessing.synchronize.Barrier) -> None:
    # This test is about concurrent writes, not run detection: skip the process-table read (`ps`) that each owner
    # comment's run check makes, which made N comments take a minute (a spawned worker gets no monkeypatch).
    from scout.sandbox import broker

    broker.scheduled_caller = lambda env, vault: None
    barrier.wait(60)
    for i in range(N):
        ops.comment(Path(vault), "summary-drift", "thread", "alex", f"one {i}", now=NOW)


def _evidence_worker(vault: str, barrier: multiprocessing.synchronize.Barrier) -> None:
    front = paths.front_page(Path(vault), "summary-drift")
    barrier.wait(60)
    for i in range(N):
        ops.mutate(Path(vault), front, lambda t, i=i: writer.add_evidence(t, f"note-{i}", "why"))


def test_concurrent_writers_both_land(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    procs = [
        ctx.Process(target=_comment_worker, args=(str(vault), barrier)),
        ctx.Process(target=_evidence_worker, args=(str(vault), barrier)),
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(240)
        assert p.exitcode == 0
    t = parse_front_page("summary-drift", _front(vault))
    assert t.problems == []
    assert len([c for c in t.comments if c.text.startswith("one ")]) == N
    assert len([e for e in t.evidence if e.target.startswith("note-")]) == N


# --- proposals, run verbs, index --------------------------------------------------------


def _propose(vault: Path, slug: str = "cache-warmup") -> Thread:
    return ops.propose(
        vault,
        slug,
        "Cache warmup",
        "Does a warm cache halve page load time?",
        ["Does it depend on page size?"],
        [("cache-notes", "background")],
        now=NOW,
    )


def test_propose_creates_three_files_and_index(tmp_path: Path) -> None:
    assert _propose(tmp_path).status == "proposed"
    t = parse_front_page("cache-warmup", paths.front_page(tmp_path, "cache-warmup").read_text(encoding="utf-8"))
    assert t.status == "proposed"
    assert t.problems == []
    assert [q.qid for q in t.open] == ["Q1"]
    entries = parse_timeline(paths.timeline_path(tmp_path, "cache-warmup").read_text(encoding="utf-8"))
    assert entries[0].tag == "proposal"
    assert entries[0].bullets == ["**Proposed:** Does a warm cache halve page load time?"]
    index = paths.index_path(tmp_path).read_text(encoding="utf-8")
    needs = index.split("## Needs you")[1].split("## Active")[0]
    assert "- [[cache-warmup]] — Does a warm cache halve page load time?" in needs


def test_a_private_threads_timeline_says_it_is_private(tmp_path: Path) -> None:
    """I4: the timeline labels by its own frontmatter, so a private thread's timeline carries the visibility."""
    from scout.kb.privacy import classify, load_policy
    from scout.lab.lint import lab_findings

    ops.propose(tmp_path, "quiet", "Quiet", "Is it quiet?", ["Why?"], [], visibility="private", now=NOW)
    timeline = paths.timeline_path(tmp_path, "quiet")
    text = timeline.read_text(encoding="utf-8")
    assert text.startswith("---\nvisibility: private\n---\n# Quiet — timeline\n")
    assert parse_timeline(text)[0].tag == "proposal"
    rel = timeline.relative_to(tmp_path).as_posix()
    assert classify(rel, text, load_policy(tmp_path)).visibility == "private"
    assert lab_findings(tmp_path, rel, text) == []
    assert "quiet" not in paths.index_path(tmp_path).read_text(encoding="utf-8")
    # A timeline written before this rule gets the frontmatter on its next entry.
    timeline.write_text(text.split("---\n", 2)[2], encoding="utf-8")
    ops.owner_verb(tmp_path, "quiet", "approve", "alex", now=NOW)
    timeline.write_text(timeline.read_text(encoding="utf-8").split("---\n", 2)[2], encoding="utf-8")
    ops.timeline_add(tmp_path, "quiet", "owner", "read the notes", "still quiet", "none answered", now=NOW)
    again = timeline.read_text(encoding="utf-8")
    assert again.startswith("---\nvisibility: private\n---\n# Quiet — timeline\n")
    assert [e.tag for e in parse_timeline(again)] == ["owner", "owner", "proposal"]
    # A normal thread's timeline has no frontmatter.
    _propose(tmp_path)
    assert paths.timeline_path(tmp_path, "cache-warmup").read_text(encoding="utf-8").startswith("# Cache warmup")


@pytest.mark.parametrize("value", ["ten", '"-1"', "-1", "2.5"])
def test_a_bad_open_proposal_limit_is_the_default_with_a_warning(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    (tmp_path / "scout-config.yaml").write_text(f"lab:\n  max_open_proposals: {value}\n", encoding="utf-8")
    _propose(tmp_path)
    (line,) = capsys.readouterr().err.splitlines()
    assert "lab.max_open_proposals" in line and "using 10" in line


def test_propose_refuses_one_past_the_default_open_proposal_limit(tmp_path: Path) -> None:
    cap = ops.max_open_proposals(tmp_path)
    assert cap == 10
    for i in range(cap):
        _propose(tmp_path, f"idea-{i}")
    with pytest.raises(LabError, match=f"{cap} open proposals already \\(limit {cap}\\)"):
        _propose(tmp_path, f"idea-{cap}")
    assert not paths.thread_dir(tmp_path, f"idea-{cap}").exists()
    ops.owner_verb(tmp_path, "idea-0", "approve", "alex", now=NOW)
    _propose(tmp_path, f"idea-{cap}")  # an approved thread no longer counts


def test_propose_refuses_bad_or_existing_slug(tmp_path: Path) -> None:
    with pytest.raises(LabError, match="slug"):
        _propose(tmp_path, "Bad Slug")
    _propose(tmp_path)
    before = paths.front_page(tmp_path, "cache-warmup").read_bytes()
    with pytest.raises(LabError, match="already exists"):
        _propose(tmp_path)
    assert paths.front_page(tmp_path, "cache-warmup").read_bytes() == before


def test_propose_reuses_a_slug_stranded_by_a_killed_proposal(tmp_path: Path) -> None:
    """A proposal killed after the mkdir leaves an empty folder, or one holding only the timeline and temp files."""
    for leftovers in ([], ["cache-warmup-timeline.md"], [".cache-warmup.md.0123456789ab.tmp"]):
        folder = paths.thread_dir(tmp_path, "cache-warmup")
        folder.mkdir(parents=True)
        for name in leftovers:
            (folder / name).write_text("partial", encoding="utf-8")
        assert _propose(tmp_path).status == "proposed"
        assert sorted(f.name for f in folder.iterdir()) == ["cache-warmup-timeline.md", "cache-warmup.md"]
        shutil.rmtree(folder)


def test_propose_refuses_a_folder_that_holds_a_thread_or_other_files(tmp_path: Path) -> None:
    folder = paths.thread_dir(tmp_path, "cache-warmup")
    for leftovers in (
        ["cache-warmup.md"],
        ["cache-warmup-timeline.md", "cache-warmup.md"],
        ["cache-warmup-timeline.md", "notes.md"],
    ):
        folder.mkdir(parents=True)
        for name in leftovers:
            (folder / name).write_text("mine", encoding="utf-8")
        with pytest.raises(LabError, match="already exists"):
            _propose(tmp_path)
        assert sorted(f.name for f in folder.iterdir()) == sorted(leftovers)
        assert all((folder / n).read_text(encoding="utf-8") == "mine" for n in leftovers)
        shutil.rmtree(folder)


def test_propose_keeps_a_git_tracked_timeline_but_clears_an_untracked_one(tmp_path: Path) -> None:
    import subprocess

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    folder = paths.thread_dir(tmp_path, "cache-warmup")
    folder.mkdir(parents=True)
    timeline = paths.timeline_path(tmp_path, "cache-warmup")
    timeline.write_text("# Cache warmup - timeline\n", encoding="utf-8")
    rel = timeline.relative_to(tmp_path).as_posix()
    subprocess.run(["git", "add", "--", rel], cwd=tmp_path, check=True)
    with pytest.raises(LabError, match="already exists"):
        _propose(tmp_path)
    assert timeline.read_text(encoding="utf-8") == "# Cache warmup - timeline\n"
    subprocess.run(["git", "rm", "-q", "--cached", "--", rel], cwd=tmp_path, check=True)
    assert _propose(tmp_path).status == "proposed"


def test_a_git_failure_keeps_the_timeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from scout.kb import git_io

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    paths.thread_dir(tmp_path, "cache-warmup").mkdir(parents=True)
    timeline = paths.timeline_path(tmp_path, "cache-warmup")
    timeline.write_text("# Cache warmup - timeline\n", encoding="utf-8")
    monkeypatch.setattr(
        git_io, "git_bytes", lambda *a, **k: subprocess.CompletedProcess(args=a, returncode=128, stdout=b"", stderr=b"")
    )
    with pytest.raises(LabError, match="already exists"):
        _propose(tmp_path)
    assert timeline.read_text(encoding="utf-8") == "# Cache warmup - timeline\n"


def test_propose_failure_leaves_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = ops.atomic_write_text

    def flaky(path: Path | str, text: str, **kw: object) -> None:
        if Path(path) == paths.index_path(tmp_path):
            raise OSError("disk full")
        real(path, text)

    monkeypatch.setattr(ops, "atomic_write_text", flaky)
    with pytest.raises(OSError, match="disk full"):
        _propose(tmp_path)
    assert not paths.thread_dir(tmp_path, "cache-warmup").exists()


def test_research_write_refused_on_paused(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "paused")
    before = _front(vault)
    with pytest.raises(LabError, match="paused"):
        ops.question_add(vault, "summary-drift", "Is this allowed?", now=NOW)
    assert _front(vault) == before
    ops.reply(vault, "summary-drift", "thread", 1, "ok", now=NOW)
    assert "scout (2026-11-22 09:30): ok" in _front(vault)


def test_run_verbs_refuse_damaged_headings(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    front = paths.front_page(vault, "summary-drift")
    front.write_text(_front(vault).replace("## Evidence", "## Evidnce"), encoding="utf-8")
    before = front.read_bytes()
    with pytest.raises(LabError, match="damaged"):
        ops.understanding_set(vault, "summary-drift", "new")
    with pytest.raises(LabError, match="damaged"):
        ops.timeline_add(vault, "summary-drift", "research run", "d", "f", "q", now=NOW)
    assert front.read_bytes() == before


def test_question_add_answer_drop(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    assert ops.question_add(vault, "summary-drift", "What about  new\nlines?", by="scout", now=NOW) == "Q8"
    t = parse_front_page("summary-drift", _front(vault))
    assert t.frontmatter["next_q"] == 9
    assert [q.qid for q in t.open][-1] == "Q8"
    ops.question_answer(vault, "summary-drift", "Q5", "no, it does not", now=NOW)
    ops.question_drop(vault, "summary-drift", "Q8", "out of scope", now=NOW)
    t = parse_front_page("summary-drift", _front(vault))
    status = {q.qid: q.status for q in t.answered}
    assert (status["Q5"], status["Q8"]) == ("answered", "dropped")
    assert t.problems == []


def test_question_add_refuses_duplicate_id(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    front = paths.front_page(vault, "summary-drift")
    front.write_text(_front(vault).replace("next_q: 8", "next_q: 5"), encoding="utf-8")
    before = front.read_bytes()
    with pytest.raises(LabError, match="Q5"):
        ops.question_add(vault, "summary-drift", "dup?", now=NOW)
    assert front.read_bytes() == before


def test_understanding_and_evidence(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    ops.understanding_set(vault, "summary-drift", "Short and new.")
    ops.evidence_add(vault, "summary-drift", "fresh-note", "because")
    t = parse_front_page("summary-drift", _front(vault))
    assert t.understanding == "Short and new."
    assert "fresh-note" in [e.target for e in t.evidence]


def test_timeline_research_run_sets_last_run(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    ops.timeline_add(
        vault,
        "summary-drift",
        "research run",
        "read two papers",
        "nothing new",
        "Q3 still open",
        steers="alex on Q3 -> replied",
        evidence="[[fresh-note]]",
        now=NOW,
    )
    entries = parse_timeline(paths.timeline_path(vault, "summary-drift").read_text(encoding="utf-8"))
    assert (entries[0].stamp, entries[0].tag) == ("2026-11-22 09:30", "research run")
    assert entries[0].bullets == [
        "**Did:** read two papers",
        "**Found:** nothing new",
        "**Questions:** Q3 still open",
        "**Steers handled:** alex on Q3 -> replied",
        "Evidence: [[fresh-note]]",
    ]
    assert "last_run: 2026-11-22T09:30\n" in _front(vault)
    assert parse_front_page("summary-drift", _front(vault)).problems == []


def test_timeline_non_research_leaves_last_run(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    ops.timeline_add(vault, "summary-drift", "experiment", "ran E1", "ok", "none", now=NOW)
    assert "last_run: 2026-11-21T01:11\n" in _front(vault)


def test_timeline_add_front_failure_restores_timeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path)
    front, tl = paths.front_page(vault, "summary-drift"), paths.timeline_path(vault, "summary-drift")
    real = ops.atomic_write_text

    def flaky(path: Path | str, text: str, **kw: object) -> None:
        if Path(path) == front:
            raise OSError("disk full")
        real(path, text)

    before = (front.read_bytes(), tl.read_bytes())
    monkeypatch.setattr(ops, "atomic_write_text", flaky)
    with pytest.raises(OSError, match="disk full"):
        ops.timeline_add(vault, "summary-drift", "research run", "d", "f", "q", now=NOW)
    assert (front.read_bytes(), tl.read_bytes()) == before


def _extra_thread(vault: Path, slug: str, status: str) -> None:
    shutil.copytree(paths.thread_dir(vault, "summary-drift"), paths.thread_dir(vault, slug))
    folder = paths.thread_dir(vault, slug)
    for old in ("summary-drift.md", "summary-drift-timeline.md"):
        (folder / old).rename(folder / old.replace("summary-drift", slug, 1))
    front = paths.front_page(vault, slug)
    text = front.read_text(encoding="utf-8").replace("status: active", f"status: {status}", 1)
    front.write_text(text, encoding="utf-8")


def test_write_index_sections_and_keeps_before_the_lab(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _propose(vault)
    _extra_thread(vault, "slow-one", "paused")
    _extra_thread(vault, "done-one", "closed")
    _extra_thread(vault, "nope", "rejected")
    paths.thread_dir(vault, "no-front-page").mkdir()
    paths.index_path(vault).write_text(
        "# Lab\n\n## Active\n- stale\n\n## Before the lab\nOld notes, [[kept]].\n\n- one\n  - two\n\n## Other\nx\n",
        encoding="utf-8",
    )
    ops.write_index(vault)
    text = paths.index_path(vault).read_text(encoding="utf-8")
    sections = {s.split("\n", 1)[0].strip(): s for s in text.split("## ")[1:]}
    assert list(sections) == ["Needs you", "Active", "Paused", "Closed", "Before the lab"]
    assert "[[cache-warmup]]" in sections["Needs you"]
    assert "[[summary-drift]] — What is the cheapest signal" in sections["Active"]
    assert "stale" not in text and "[[lab]]" not in text and "no-front-page" not in text
    assert "[[slow-one]]" in sections["Paused"]
    assert "[[done-one]]" in sections["Closed"] and "[[nope]]" in sections["Closed"]
    assert sections["Before the lab"] == "Before the lab\nOld notes, [[kept]].\n\n- one\n  - two\n"
    ops.write_index(vault)
    assert paths.index_path(vault).read_text(encoding="utf-8") == text


def test_owner_verb_updates_index(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "proposed")
    ops.owner_verb(vault, "summary-drift", "approve", "alex", now=NOW)
    text = paths.index_path(vault).read_text(encoding="utf-8")
    assert "[[summary-drift]]" in text.split("## Active")[1].split("## Paused")[0]


def test_propose_refuses_slug_with_trailing_newline(tmp_path: Path) -> None:
    with pytest.raises(LabError, match="slug"):
        _propose(tmp_path, "abc\n")
    assert not paths.lab_dir(tmp_path).exists() or not list(paths.lab_dir(tmp_path).iterdir())


def test_index_omits_private_threads_with_count(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    ops.write_index(vault)
    assert "private thread" not in paths.index_path(vault).read_text(encoding="utf-8")
    ops.propose(vault, "secret-one", "Secret", "A hidden question?", [], [], visibility="private", now=NOW)
    text = paths.index_path(vault).read_text(encoding="utf-8")
    assert "secret-one" not in text and "hidden question" not in text
    assert "_1 private thread not listed._" in text
    assert "[[summary-drift]]" in text


def test_propose_close_counts_in_needs_you(tmp_path: Path) -> None:
    from scout.lab import summary

    vault = _vault(tmp_path)
    rel = "knowledge-base/lab/summary-drift/summary-drift.md"
    before = summary.lab_list(vault, {rel: "normal"}, full=False, now=NOW)
    ops.propose_close(vault, "summary-drift", "Q3 and Q5 are answered", now=NOW)
    after = summary.lab_list(vault, {rel: "normal"}, full=False, now=NOW)
    assert before["needs_you"]["close_proposals"] == 0 and after["needs_you"]["close_proposals"] == 1
    assert after["threads"][0]["unanswered_comments"] == before["threads"][0]["unanswered_comments"]
    last = parse_front_page("summary-drift", _front(vault)).comments[-1]
    assert last.is_scout and last.text == "Proposing to close: Q3 and Q5 are answered"


@pytest.mark.parametrize("status", ["proposed", "rejected", "closed"])
def test_propose_close_refuses_other_statuses(tmp_path: Path, status: str) -> None:
    vault = _vault(tmp_path, status)
    before = _front(vault)
    with pytest.raises(LabError, match=status):
        ops.propose_close(vault, "summary-drift", "nothing left", now=NOW)
    assert _front(vault) == before


def test_propose_close_is_allowed_while_paused(tmp_path: Path) -> None:
    vault = _vault(tmp_path, "paused")
    ops.propose_close(vault, "summary-drift", "parked for good", now=NOW)
    assert "Proposing to close: parked for good" in _front(vault)


STANDING_NOW = dt.datetime(2026, 11, 21, 12, 0, tzinfo=dt.UTC)


def _studies_vault(tmp_path: Path, status: str = "active") -> Path:
    vault = _vault(tmp_path, status)
    shutil.copytree(FIXTURES.parent / "lab-projects", vault / "knowledge-base" / "projects")
    return vault


def test_standing_set_writes_the_section_and_stamps_the_frontmatter(tmp_path: Path) -> None:
    vault = _studies_vault(tmp_path)
    ops.standing_set(vault, "summary-drift", "Hashing cited sections beats length.", now=STANDING_NOW)
    t = parse_front_page("summary-drift", _front(vault))
    assert t.problems == [] and t.standing == "Hashing cited sections beats length."
    assert t.frontmatter["standing_as_of"] == "2026-11-21T12:00"
    assert "standing_as_of: 2026-11-21T12:00\n" in _front(vault)  # the stamp stays an unquoted timestamp
    covers = t.frontmatter["standing_covers"]
    assert sorted(covers) == _digests(vault, "run:2026-11-21T01:11", "study:T1")  # the items dated that day, only
    assert 'standing_covers: ["' in _front(vault)
    assert "study:T1" not in _front(vault) and "run:2026-11-21T01:11" not in _front(vault)  # no key, only digests


def _items(vault: Path) -> dict[str, feed.FeedItem]:
    """The thread's feed items by key, read as standing_set reads them (a full reader)."""
    from scout.lab import studies
    from scout.lab.summary import _timeline_entries

    thread = parse_front_page("summary-drift", _front(vault))
    timeline = _timeline_entries(vault, "summary-drift")
    return {i.key: i for i in feed.build(vault, thread, timeline, studies.scan(vault), lambda _rel: True).items}


def _digests(vault: Path, *keys: str) -> list[str]:
    items = _items(vault)
    return sorted(feed.cover_digest("summary-drift", items[k]) for k in keys)


def test_standing_set_inserts_when_the_page_has_none_then_reads_as_current(tmp_path: Path) -> None:
    from scout.lab import summary

    vault = _studies_vault(tmp_path)
    front = paths.front_page(vault, "summary-drift")
    text = _front(vault)
    start, end = text.index("## Where it stands"), text.index("## Current understanding")
    front.write_text(text[:start] + text[end:], encoding="utf-8")
    ops.standing_set(vault, "summary-drift", "Fresh.", now=dt.datetime(2026, 11, 22, 18, 0, tzinfo=dt.UTC))
    t = parse_front_page("summary-drift", _front(vault))
    assert t.problems == [] and t.standing == "Fresh."
    doc = summary.lab_thread(vault, "summary-drift")
    assert doc["standing"]["results_since"] == 0


def test_standing_set_refuses_a_paused_thread_and_overlong_prose(tmp_path: Path) -> None:
    vault = _studies_vault(tmp_path, status="paused")
    before = _front(vault)
    with pytest.raises(LabError, match="active"):
        ops.standing_set(vault, "summary-drift", "x", now=STANDING_NOW)
    assert _front(vault) == before
    vault2 = _studies_vault(tmp_path / "b")
    before2 = _front(vault2)
    with pytest.raises(LabError, match="limit is 5"):
        ops.standing_set(vault2, "summary-drift", "\n".join("l" * 3 for _ in range(6)), now=STANDING_NOW)
    with pytest.raises(LabError, match="limit is 800"):
        ops.standing_set(vault2, "summary-drift", "x" * 801, now=STANDING_NOW)
    assert _front(vault2) == before2


def test_standing_set_refuses_damaged_headings(tmp_path: Path) -> None:
    vault = _studies_vault(tmp_path)
    front = paths.front_page(vault, "summary-drift")
    front.write_text(_front(vault).replace("## Evidence", "## Evidnce"), encoding="utf-8")
    before = front.read_bytes()
    with pytest.raises(LabError, match="damaged"):
        ops.standing_set(vault, "summary-drift", "x", now=STANDING_NOW)
    assert front.read_bytes() == before


def test_a_partial_reader_never_sees_standing_covers(tmp_path: Path) -> None:
    import json

    from scout.lab import summary

    vault = _studies_vault(tmp_path)
    ops.standing_set(vault, "summary-drift", "Today's view.", now=dt.datetime(2026, 11, 22, 12, 0, tzinfo=dt.UTC))
    full = summary.lab_thread(vault, "summary-drift")
    covers = full["frontmatter"]["standing_covers"]
    assert _digests(vault, "study:T4")[0] in covers  # T4 is private and dated that day
    # Guessing the id isn't enough to confirm it: the digest is keyed by the study's title, which is in the note.
    t4 = _items(vault)["study:T4"]
    for title in ("", "T4", "drift-T4-private", "study:T4"):
        assert feed.cover_digest("summary-drift", dataclasses.replace(t4, title=title)) not in covers
    assert "T4" not in _front(vault)  # the page itself, which a delegate or an indexer reads raw, never names it
    root = "knowledge-base/projects/drift-studies/research/"
    labels = {
        "knowledge-base/lab/summary-drift/summary-drift.md": "normal",
        **{f"{root}{n}.md": "normal" for n in ("drift-T1-length-rule", "drift-T2-cited-hash", "drift-T3-prereg")},
    }
    doc = summary.lab_thread(vault, "summary-drift", labels=labels, full=False)
    assert "standing_covers" not in doc["frontmatter"]
    text = json.dumps(doc) + json.dumps(summary.lab_list(vault, labels, full=False))
    assert "T4" not in text and "drift-T4" not in text
    assert doc["standing"]["results_since"] == 0  # counted over what this reader can see


def test_standing_set_on_a_block_style_covers_list_keeps_the_frontmatter_readable(tmp_path: Path) -> None:
    vault = _studies_vault(tmp_path)
    front = paths.front_page(vault, "summary-drift")
    block = "standing_covers:\n  - study:T1\n  - run:2026-11-21T01:11\n"
    front.write_text(_front(vault).replace("standing_covers: []\n", block, 1), encoding="utf-8")
    assert parse_front_page("summary-drift", _front(vault)).frontmatter["standing_covers"] == [
        "study:T1",
        "run:2026-11-21T01:11",
    ]
    ops.standing_set(vault, "summary-drift", "A new view.", now=STANDING_NOW)
    t = parse_front_page("summary-drift", _front(vault))
    assert t.problems == [] and t.status == "active" and t.standing == "A new view."
    assert sorted(t.frontmatter["standing_covers"]) == _digests(vault, "run:2026-11-21T01:11", "study:T1")
    assert "study:T1" not in _front(vault)
    ops.standing_set(vault, "summary-drift", "And again.", now=STANDING_NOW)  # the next write is not refused
    assert parse_front_page("summary-drift", _front(vault)).standing == "And again."


def test_a_write_that_would_leave_the_frontmatter_unreadable_is_refused(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    front = paths.front_page(vault, "summary-drift")
    before = front.read_bytes()

    def breaks_it(text: str) -> str:
        return text.replace("standing_covers: []\n", "standing_covers: []\n  - stray\n", 1)

    with pytest.raises(LabError, match=r"^summary-drift: this change would leave the page's frontmatter unreadable"):
        ops.mutate(vault, front, breaks_it, slug="summary-drift")
    assert front.read_bytes() == before
    ops.mutate(vault, front, breaks_it)  # without a slug the guard is not asked for
    assert parse_front_page("summary-drift", _front(vault)).frontmatter == {}
    ops.mutate(vault, front, lambda text: text, slug="summary-drift")  # already unreadable: not this write's doing


def test_standing_set_last_in_a_run_leaves_no_results_since(tmp_path: Path) -> None:
    from scout.lab import summary

    vault = _studies_vault(tmp_path)

    def at(minute: int) -> dt.datetime:
        return dt.datetime(2026, 12, 8, 1, minute, tzinfo=dt.UTC)

    ops.question_answer(vault, "summary-drift", "Q3", "answered by the run", now=at(11))
    ops.timeline_add(vault, "summary-drift", "research run", "Did a thing.", "Found a thing.", "None.", now=at(12))
    ops.standing_set(vault, "summary-drift", "Now believes the hash works.", now=at(13))
    assert summary.lab_thread(vault, "summary-drift")["standing"]["results_since"] == 0


# --- sources: the notes a finding or an answer rests on --------------------------------

SLUG = "summary-drift"


def _note(vault: Path, rel: str, *, private: bool = False) -> None:
    path = vault / "knowledge-base" / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    head = "---\nvisibility: private\n---\n" if private else ""
    path.write_text(f"{head}# {path.stem}\n", encoding="utf-8")


def _source_vault(tmp_path: Path, *, private_thread: bool = False) -> Path:
    vault = _vault(tmp_path)
    for rel in ("topics/summary-drift-notes.md", "topics/regeneration-cost-notes.md", "topics/other-note.md",
                "topics/same-name.md", "people/same-name.md", "topics/half.md"):  # fmt: skip
        _note(vault, rel)
    _note(vault, "topics/private-note.md", private=True)
    _note(vault, "people/half.md", private=True)
    if private_thread:
        front = paths.front_page(vault, SLUG)
        front.write_text(_front(vault).replace("visibility: normal", "visibility: private", 1), encoding="utf-8")
    return vault


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    return _source_vault(tmp_path)


def _timeline(vault: Path) -> str:
    return paths.timeline_path(vault, SLUG).read_text(encoding="utf-8")


def write_timeline(vault: Path, sources: list[str]) -> list[str]:
    return ops.timeline_add(vault, SLUG, "research run", "d", "f", "q", now=NOW, sources=sources)


def write_answer(vault: Path, sources: list[str]) -> list[str]:
    return ops.question_answer(vault, SLUG, "Q5", "Index pages.", now=NOW, sources=sources)


def test_timeline_sources_write_the_evidence_bullet(vault: Path) -> None:
    write_timeline(vault, ["summary-drift-notes", "topics/regeneration-cost-notes.md"])
    assert "- Evidence: [[summary-drift-notes]], [[regeneration-cost-notes]]" in _timeline(vault)


def test_answer_sources_end_the_note(vault: Path) -> None:
    write_answer(vault, ["summary-drift-notes"])
    assert "Index pages. Sources: [[summary-drift-notes]]." in _front(vault)


@pytest.mark.parametrize(
    "note, written",
    [("Index pages", "Index pages. Sources:"), ("Do they?", "Do they? Sources:"), ("Yes!", "Yes! Sources:")],
)
def test_answer_note_keeps_its_own_final_punctuation(vault: Path, note: str, written: str) -> None:
    ops.question_answer(vault, SLUG, "Q5", note, now=NOW, sources=["summary-drift-notes"])
    assert f"{written} [[summary-drift-notes]]." in _front(vault)


def test_an_empty_answer_note_is_refused_even_with_a_source(vault: Path) -> None:
    before = _front(vault)
    with pytest.raises(LabError, match="answer note is empty"):
        ops.question_answer(vault, SLUG, "Q5", "  ", now=NOW, sources=["summary-drift-notes"])
    assert _front(vault) == before


@pytest.mark.parametrize("write", [write_timeline, write_answer])
def test_an_unlisted_source_is_written_and_returned(vault: Path, write) -> None:
    assert write(vault, ["summary-drift-notes", "other-note"]) == ["other-note"]
    assert "[[other-note]]" in _front(vault) + _timeline(vault)


def test_a_source_listed_by_path_or_in_another_case_counts_as_listed(vault: Path) -> None:
    text = _front(vault).replace("[[summary-drift-notes]]", "[[knowledge-base/topics/Summary-Drift-Notes]]")
    paths.front_page(vault, SLUG).write_text(text, encoding="utf-8")
    assert write_timeline(vault, ["SUMMARY-DRIFT-NOTES", "topics/regeneration-cost-notes"]) == []
    assert "- Evidence: [[summary-drift-notes]], [[regeneration-cost-notes]]" in _timeline(vault)


def test_a_note_named_twice_is_written_once(vault: Path) -> None:
    assert write_timeline(vault, ["other-note", "other-note", "topics/other-note.md"]) == ["other-note"]
    assert "- Evidence: [[other-note]]\n" in _timeline(vault)


def test_a_shared_name_is_written_as_the_shortest_path(vault: Path) -> None:
    write_timeline(vault, ["knowledge-base/topics/same-name"])
    assert "- Evidence: [[topics/same-name]]\n" in _timeline(vault)


@pytest.mark.parametrize(
    "source, words",
    [
        ("no-such-note", "no note named 'no-such-note'"),
        (
            "same-name",
            "'same-name' could be knowledge-base/people/same-name.md or knowledge-base/topics/same-name.md",
        ),
        ("private-note", "'private-note' is private; 'summary-drift' is a normal thread"),
        ("half", "'half' is private; 'summary-drift' is a normal thread"),
    ],
)
@pytest.mark.parametrize("write", [write_timeline, write_answer])
def test_a_bad_source_refuses_and_writes_nothing(vault: Path, write, source: str, words: str) -> None:
    before = (_front(vault), _timeline(vault))
    with pytest.raises(LabError, match=re.escape(words)) as err:
        write(vault, ["summary-drift-notes", source])
    assert (_front(vault), _timeline(vault)) == before
    if "private" in words:
        assert "knowledge-base" not in str(err.value)


def test_a_private_thread_may_name_a_private_source(tmp_path: Path) -> None:
    vault = _source_vault(tmp_path, private_thread=True)
    write_timeline(vault, ["private-note"])
    write_answer(vault, ["people/half"])
    assert "[[private-note]]" in _timeline(vault)
    assert "[[people/half]]" in _front(vault)


def test_sources_and_evidence_text_are_not_combined(vault: Path) -> None:
    before = _timeline(vault)
    with pytest.raises(LabError, match="use --source or --evidence, not both"):
        ops.timeline_add(vault, SLUG, "research run", "d", "f", "q", evidence="x", now=NOW, sources=["other-note"])
    assert _timeline(vault) == before


@pytest.mark.parametrize("target", ["private-note", "half"])
def test_evidence_add_and_propose_refuse_a_private_note_on_a_normal_thread(vault: Path, target: str) -> None:
    before = _front(vault)
    with pytest.raises(LabError, match=f"'{target}' is private"):
        ops.evidence_add(vault, SLUG, target, "why")
    with pytest.raises(LabError, match=f"'{target}' is private; 'new-thread' is a normal thread"):
        ops.propose(vault, "new-thread", "T", "Q?", ["Q?"], [("other-note", "why"), (target, "why")], now=NOW)
    assert _front(vault) == before
    assert not paths.thread_dir(vault, "new-thread").exists()


def test_a_private_proposal_may_list_a_private_note(vault: Path) -> None:
    ops.propose(vault, "new-thread", "T", "Q?", ["Q?"], [("private-note", "why")], visibility="private", now=NOW)


def test_evidence_add_still_takes_a_note_that_does_not_exist_yet(vault: Path) -> None:
    ops.evidence_add(vault, SLUG, "fresh-note", "why")
    assert "[[fresh-note]]" in _front(vault)


def _aliased(vault: Path, rel: str = "topics/private-note.md", *, private: bool = True) -> None:
    head = "---\n" + ("visibility: private\n" if private else "")
    head += "name: Hidden Name\naliases:\n  - Secret Plan\n---\n"
    (vault / "knowledge-base" / rel).write_text(f"{head}# Hidden heading\n", encoding="utf-8")


@pytest.mark.parametrize(
    "target",
    [
        "Secret Plan",
        "secret-plan",
        "Hidden Name",
        "topics-private-note",
        "./topics/private-note",
        "../topics/private-note",
        "/knowledge-base/topics/private-note.md",
    ],
)
def test_a_private_note_under_another_spelling_is_refused_on_a_normal_thread(vault: Path, target: str) -> None:
    _aliased(vault)
    before = _front(vault)
    words = re.escape(f"'{target}' is private; ")
    with pytest.raises(LabError, match=words) as err:
        ops.evidence_add(vault, SLUG, target, "why")
    assert "Hidden heading" not in str(err.value)
    with pytest.raises(LabError, match=words):
        ops.propose(vault, "new-thread", "T", "Q?", ["Q?"], [(target, "why")], now=NOW)
    assert _front(vault) == before
    assert not paths.thread_dir(vault, "new-thread").exists()


def test_evidence_add_refuses_a_private_alias_given_with_display_text(vault: Path) -> None:
    _aliased(vault)
    with pytest.raises(LabError, match=re.escape("'Secret Plan|shown' is private")):
        ops.evidence_add(vault, SLUG, "Secret Plan|shown", "why")


def test_an_alias_a_private_and_a_normal_note_share_is_refused(vault: Path) -> None:
    _aliased(vault)
    _aliased(vault, "topics/other-note.md", private=False)
    with pytest.raises(LabError, match="'Secret Plan' is private"):
        ops.evidence_add(vault, SLUG, "Secret Plan", "why")


def test_a_normal_notes_alias_and_a_private_threads_alias_are_accepted(tmp_path: Path) -> None:
    vault = _source_vault(tmp_path / "a")
    _aliased(vault, "topics/other-note.md", private=False)
    ops.evidence_add(vault, SLUG, "Secret Plan", "why")
    assert "[[Secret Plan]]" in _front(vault)

    private = _source_vault(tmp_path / "b", private_thread=True)
    _aliased(private)
    ops.evidence_add(private, SLUG, "Secret Plan", "why")
    assert "[[Secret Plan]]" in _front(private)


def test_frontmatter_names_are_read_only_when_no_file_answers(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(_text: str) -> None:
        raise AssertionError("read frontmatter names for a name a file answers to")

    monkeypatch.setattr(ops, "frontmatter_head_info", boom)
    ops.evidence_add(vault, SLUG, "other-note", "why")
    with pytest.raises(LabError, match="is private"):
        ops.evidence_add(vault, SLUG, "private-note", "why")


def test_propose_checks_private_evidence_under_the_lock(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    held: list[bool] = []
    inside = False
    real_lock, real_check = ops.lab_lock, ops._refuse_private

    @contextlib.contextmanager
    def lock(where: Path):
        nonlocal inside
        with real_lock(where):
            inside = True
            try:
                yield
            finally:
                inside = False

    def check(*args: object) -> None:
        held.append(inside)
        real_check(*args)

    monkeypatch.setattr(ops, "lab_lock", lock)
    monkeypatch.setattr(ops, "_refuse_private", check)
    ops.propose(vault, "new-thread", "T", "Q?", ["Q?"], [("other-note", "why")], now=NOW)
    assert held == [True]


@pytest.mark.parametrize("stem, source", [("a[1]", "a[1]"), ("x|y", "x-y"), ("c#d", "c-d")])
@pytest.mark.parametrize("write", [write_timeline, write_answer])
def test_a_source_that_cannot_be_written_as_a_link_is_refused(vault: Path, write, stem: str, source: str) -> None:
    _note(vault, f"topics/{stem}.md")
    before = (_front(vault), _timeline(vault))
    with pytest.raises(LabError, match=re.escape(f"'{source}' can't be written as a [[link]]")):
        write(vault, [source])
    assert (_front(vault), _timeline(vault)) == before


def test_a_middle_dot_name_is_refused_in_an_answer_only(vault: Path) -> None:
    _note(vault, "topics/one · two.md")
    before = _front(vault)
    with pytest.raises(LabError, match="can't be written"):
        write_answer(vault, ["one-two"])
    assert _front(vault) == before
    write_timeline(vault, ["one-two"])
    assert "[[one · two]]" in _timeline(vault)


@pytest.mark.parametrize("write", [write_timeline, write_answer])
def test_one_note_index_is_built_per_write(vault: Path, write, monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[int] = []
    real = refs.Notes.__init__

    def init(self: refs.Notes, *args: object) -> None:
        built.append(1)
        real(self, *args)

    monkeypatch.setattr(refs.Notes, "__init__", init)
    write(vault, ["other-note"])
    assert len(built) == 1
