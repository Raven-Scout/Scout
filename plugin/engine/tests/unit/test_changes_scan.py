from __future__ import annotations

import itertools
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from scout.changes import run_commits
from scout.changes.models import Change, Why
from scout.changes.report import changes_report
from scout.changes.scan import classify, derive, infer_why, lane_of, own_paths, parse_trailers, scan, scan_new
from scout.changes.store import SCAN_MARK_NAME, append_change, read_changes, read_scan_mark, write_scan_mark

_clock = itertools.count(1)


def _git(repo: Path, *args: str, date: str | None = None) -> str:
    env = dict(os.environ)
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env)
    return out.stdout.strip()


def _next_date() -> str:
    return f"2026-11-17T10:{next(_clock):02d}:00Z"


def commit(repo: Path, path: str, message: str, *, date: str | None = None, content: str | None = None) -> str:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    existing = target.read_text() if target.exists() else ""
    target.write_text(content if content is not None else existing + f"{message}\n")
    _git(repo, "add", path)
    _git(repo, "commit", "-m", message, date=date or _next_date())
    return _git(repo, "rev-parse", "HEAD")


def rename(repo: Path, old: str, new: str, message: str) -> str:
    if not (repo / old).exists():
        commit(repo, old, "seed", content="x\n")
    (repo / new).parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "mv", old, new)
    _git(repo, "commit", "-m", message, date=_next_date())
    return _git(repo, "rev-parse", "HEAD")


def edit(repo: Path, path: str, old: str, new: str, message: str) -> str:
    if not (repo / path).exists():
        commit(repo, path, "seed", content=f"---\n{old}\n---\n")
    (repo / path).write_text((repo / path).read_text().replace(old, new))
    _git(repo, "add", path)
    _git(repo, "commit", "-m", message, date=_next_date())
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "vault"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "user.name", "Scout Test")
    _git(r, "config", "user.email", "scout@example.invalid")
    _git(r, "config", "commit.gpgsign", "false")
    return r


def test_brain_edit_with_trailers(repo):
    commit(
        repo,
        "SKILL.md",
        "dreaming [22:12]: SKILL.md self-edit — x\n\nScout-Change-Why: pattern-288\n"
        "Scout-Change-Summary: Flags leave labels past their end date",
    )
    [c] = scan(repo, since=None)
    assert (c.kind, c.why.type, c.why.ref, c.why.inferred, c.author_lane) == (
        "brain-edit",
        "pattern",
        "pattern-288",
        False,
        "dreaming",
    )
    assert c.summary == "Flags leave labels past their end date"
    assert c.id == "chg-" + c.commit[:12]


def test_driver_without_trailer_infers_why(repo):
    commit(repo, "scripts/pr-state-check.py", "dreaming [22:16]: wishlist/driver — closes Pattern #271")
    [c] = scan(repo, since=None)
    assert (c.kind, c.why.ref, c.why.inferred, c.targets) == ("driver", "pattern-271", True, ("pattern-271",))


def test_scan_is_idempotent(repo):
    commit(repo, "DREAMING.md", "dreaming [18:00]: DREAMING.md self-edit — y")
    assert len(scan(repo, since=None)) == 1
    assert scan(repo, since=None) == []
    assert len(read_changes(repo)[0]) == 1


def test_non_changes_produce_no_rows(repo):
    commit(repo, "knowledge-base/projects/x/x.md", "consolidation [11:05]: closed EHYG")
    commit(repo, "action-items/action-items-2026-11-17.md", "briefing [2026-11-17]: items")
    commit(repo, "trading/log.md", "trading [15:31]: NAV $45.82")
    assert scan(repo, since=None) == []


def test_kb_rename_and_wishlist_done(repo):
    rename(repo, "knowledge-base/a.md", "knowledge-base/topics/a.md", "scout: move a")
    edit(repo, "docs/wishlist/2026-11-11-x.md", "status: open", "status: done", "dreaming [18:41]: wishlist — x done")
    got = scan(repo, since=None)
    assert sorted(c.kind for c in got) == ["kb-structure", "wishlist-done"]
    done = next(c for c in got if c.kind == "wishlist-done")
    assert (done.why.type, done.why.ref, done.why.inferred) == ("wishlist", "2026-11-11-x", True)


def test_backfilled_flag_and_since(repo):
    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — old", date="2026-06-02T01:00:00Z")
    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — new", date="2026-11-16T01:00:00Z")
    got = scan(repo, since=datetime(2026, 11, 1, tzinfo=UTC), backfilled=True)
    assert [c.summary for c in got] == ["SKILL.md self-edit — new"] and got[0].backfilled


def test_overlapping_windows_do_not_duplicate(repo):
    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — a", date="2026-06-02T01:00:00Z")
    commit(repo, "SKILL.md", "dreaming [02:00]: SKILL.md self-edit — b", date="2026-11-16T01:00:00Z")
    assert len(scan(repo, since=datetime(2026, 11, 1, tzinfo=UTC))) == 1
    assert len(scan(repo, since=None)) == 1
    assert len(read_changes(repo)[0]) == 2


def test_non_repo_is_no_changes(tmp_path):
    assert scan(tmp_path / "missing", since=None) == []
    assert scan(tmp_path, since=None) == []


def test_revert_update_and_summary_cap(repo):
    commit(repo, "scripts/x.py", 'Revert "dreaming [01:00]: bad"')  # restores nothing: an ordinary driver edit
    commit(repo, "y.md", "scout-update: upgrade to v0.19")
    commit(repo, "SKILL.md", "dreaming [03:00]: " + "w" * 300)
    got = {c.kind: c for c in scan(repo, since=None)}
    assert set(got) == {"driver", "upgrade", "brain-edit"}
    assert got["upgrade"].author_lane == "update"
    assert len(got["brain-edit"].summary) == 120


def test_a_git_revert_touching_no_self_change_path_is_not_a_change(repo):
    """m11: a `Revert` subject alone doesn't make a rollback; it must put back part of a self-change."""
    commit(repo, "README.md", 'Revert "dreaming [22:12]: SKILL.md self-edit"')
    commit(repo, "knowledge-base/x.md", 'Revert "dreaming [22:13]: kb note"')
    assert scan(repo, since=None) == []
    assert classify([("M", "action-items/a.md")], 'Revert "x"', lambda p: "") is None
    assert classify([("R100", "knowledge-base/b.md")], 'Revert "x"', lambda p: "") == "kb-structure"
    assert classify([("M", "SKILL.md")], "dreaming [22:12]: x", lambda p: "", rollback=True) == "rollback"
    assert classify([("M", "SKILL.md")], "scout-update: x", lambda p: "", rollback=True) == "upgrade"


def test_a_revert_subject_that_restores_nothing_is_an_ordinary_edit(repo):
    """A `Revert` subject alone makes no rollback: the commit is classified by what it touched, so it is tested."""
    commit(repo, "SKILL.md", 'Revert "dreaming [22:12]: SKILL.md self-edit"')
    [c] = scan(repo, since=None)
    assert (c.kind, c.reverts) == ("brain-edit", None)


def test_non_ascii_path_is_recorded_unquoted(repo):
    commit(repo, "scripts/café.py", "dreaming [22:16]: driver — café")
    [c] = scan(repo, since=None)
    assert c.files == ("scripts/café.py",)


def test_helpers():
    assert parse_trailers("s\n\nScout-Change-Targets: a, b\nScout-Change-Governance: yes") == {
        "targets": "a, b",
        "governance": "yes",
    }
    assert lane_of("trading [15:31]: x") is None
    assert lane_of("scout: x") == "interactive"
    assert lane_of("chore(scout-update): x") == "update"
    accepted = "inbox: note edit to knowledge-base/x.md from delegate-a (01J), accepted by the owner"
    assert lane_of(accepted) == "agent_accepted"
    assert lane_of("inbox: x", run_commits.RunCommit(sha="0" * 40, by="run", mode="briefing")) == "briefing"
    assert infer_why("nothing", "").type == "unknown"
    assert classify([("M", "README.md")], "scout: x", lambda p: "") is None


@pytest.mark.parametrize("by", ["broker", "run"])
def test_a_run_commit_titled_inbox_stays_in_its_runs_lane(repo, monkeypatch, by):
    """The run-commit ledger beats the subject (#1039 rev 3, H11): a run can't title its own commit ``inbox:``
    (or give it a ``Scout-Proposal`` trailer) to leave its lane and escape verdicts and auto-rollback."""
    message = "inbox: note edit from delegate-a (01J), accepted by the owner\n\nScout-Proposal: 01J"
    sha = commit(repo, "SKILL.md", message)
    assert scan(repo, since=None) == []  # no ledger row: the owner's accept, out of engagement and verdicts
    ledger = run_commits.Ledger(commits={sha: run_commits.RunCommit(sha=sha, mode="dreaming", by=by)})
    monkeypatch.setattr(run_commits, "read", lambda *a, **k: ledger)
    [c] = scan(repo, since=None)
    assert (c.commit, c.author_lane, c.kind) == (sha, "dreaming", "brain-edit")


def test_wishlist_why_needs_a_wishlist_path_somewhere():
    assert infer_why("scout: wishlist — done", "", ("README.md",)).type == "unknown"
    # The first file names no wishlist item; a later one does.
    why = infer_why("scout: wishlist — done", "", ("README.md", "docs/wishlist/red-carry.md"))
    assert (why.type, why.ref, why.inferred) == ("wishlist", "red-carry", True)


def test_unrecognised_why_trailer_is_kept_as_unknown_not_inferred(repo):
    commit(repo, "SKILL.md", "dreaming [22:12]: SKILL.md self-edit — x\n\nScout-Change-Why: vibes-only")
    [c] = scan(repo, since=None)
    assert (c.why.type, c.why.ref, c.why.inferred) == ("unknown", "vibes-only", False)


def test_targets_trailer_overrides_the_inferred_target(repo):
    commit(
        repo,
        "SKILL.md",
        "dreaming [22:12]: SKILL.md self-edit — closes Pattern #12\n\nScout-Change-Targets: briefing, , dreaming",
    )
    [c] = scan(repo, since=None)
    assert c.targets == ("briefing", "dreaming")


def test_scan_returns_nothing_when_git_cannot_run(repo, monkeypatch):
    from scout.changes import scan as scan_mod

    def boom(*a, **k):
        raise OSError("no git")

    monkeypatch.setattr(scan_mod.subprocess, "run", boom)
    assert scan(repo, since=None) == []


def test_parse_log_skips_blank_short_and_undated_records():
    from scout.changes.scan import _RS, _US, _parse_log

    def rec(*parts: str) -> str:
        return _RS + _US.join(parts)

    raw = "".join(
        [
            _RS + "   ",
            rec("a" * 40, "2026-11-17T10:00:00Z", "subject"),  # too few fields
            rec("b" * 40, "not-a-date", "subject", "", "M\tSKILL.md"),
            rec("c" * 40, "2026-11-17T10:00:00Z", "subject", "body", "M\tSKILL.md\n\nR090\told.md\tnew.md\nstray"),
        ]
    )
    [(sha, ts, subject, body, paths, renames)] = _parse_log(raw)
    assert (sha, subject, body) == ("c" * 40, "subject", "body")
    assert ts.year == 2026
    assert paths == [("M", "SKILL.md"), ("R090", "new.md")]
    assert renames == [("old.md", "new.md")]


# --- the watermark: a plain `changes scan` reads from where the last one stopped (coordinator review item 2) ---

NOW = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)


def test_first_watermark_scan_reads_the_last_14_days_and_sets_the_mark(repo):
    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — old", date="2026-10-01T01:00:00Z")
    head = commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — recent", date="2026-11-10T01:00:00Z")
    assert [c.summary for c in scan_new(repo, now=NOW)] == ["SKILL.md self-edit — recent"]
    assert read_scan_mark(repo) == head
    assert scan_new(repo, now=NOW) == []


def test_a_gap_longer_than_any_window_loses_nothing(repo):
    """Runs skipped for three weeks (gates, budget, a lock): the next scan still reads every commit since the mark,
    including one dated long before a fixed window would reach."""
    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — seen", date="2026-10-20T01:00:00Z")
    assert len(scan_new(repo, now=datetime(2026, 10, 20, 2, 0, tzinfo=UTC))) == 1
    commit(repo, "scripts/gap.py", "scout: interactive driver during the gap", date="2026-10-21T09:00:00Z")
    head = commit(repo, "DREAMING.md", "dreaming [18:30]: DREAMING.md self-edit", date="2026-11-16T18:30:00Z")
    got = scan_new(repo, now=NOW)
    assert sorted((c.kind, c.author_lane) for c in got) == [("brain-edit", "dreaming"), ("driver", "interactive")]
    assert read_scan_mark(repo) == head
    assert len(read_changes(repo)[0]) == 3


def test_explicit_since_does_not_move_the_mark(repo):
    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — a", date="2026-11-10T01:00:00Z")
    assert len(scan_new(repo, now=NOW)) == 1
    mark = read_scan_mark(repo)
    commit(repo, "scripts/old.py", "scout: driver", date="2026-11-11T01:00:00Z")
    commit(repo, "scripts/new.py", "scout: driver", date="2026-11-16T01:00:00Z")
    assert len(scan(repo, since=datetime(2026, 11, 15, tzinfo=UTC))) == 1
    assert read_scan_mark(repo) == mark
    # The plain scan still reads the commit the narrow window skipped, and not the one it already took.
    assert [c.files for c in scan_new(repo, now=NOW)] == [("scripts/old.py",)]


def test_a_mark_whose_commit_is_gone_falls_back_to_the_window(repo):
    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — old", date="2026-10-01T01:00:00Z")
    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — recent", date="2026-11-10T01:00:00Z")
    write_scan_mark(repo, "f" * 40, NOW)
    assert [c.summary for c in scan_new(repo, now=NOW)] == ["SKILL.md self-edit — recent"]


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[1]",
        '{"schema": 2, "head": "' + "a" * 40 + '"}',
        '{"schema": 1, "head": "--output=/tmp/x"}',  # a run can write .scout-logs/: never an option to git
        '{"schema": 1, "head": 7}',
        '{"schema": 1, "head": "' + "A" * 40 + '"}',
    ],
)
def test_unusable_mark_records_are_no_mark(repo, text):
    (repo / ".scout-logs").mkdir()
    (repo / ".scout-logs" / SCAN_MARK_NAME).write_text(text)
    assert read_scan_mark(repo) is None


def test_a_sha256_mark_is_accepted(repo):
    write_scan_mark(repo, "b" * 64, NOW)
    assert read_scan_mark(repo) == "b" * 64


def test_a_failed_log_read_leaves_the_mark_and_records_nothing(repo, monkeypatch):
    from scout.changes import scan as scan_mod

    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — a", date="2026-11-10T01:00:00Z")
    real = scan_mod._git
    monkeypatch.setattr(scan_mod, "_git", lambda vault, *args: None if args[0] == "log" else real(vault, *args))
    assert scan_new(repo, now=NOW) == []
    assert read_scan_mark(repo) is None
    assert scan(repo, since=None) == []


def test_a_git_timeout_is_no_new_changes(repo, monkeypatch):
    from scout.changes import scan as scan_mod

    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — a", date="2026-11-10T01:00:00Z")
    seen = {}

    def hang(cmd, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    monkeypatch.setattr(scan_mod.subprocess, "run", hang)
    assert scan_new(repo, now=NOW) == []
    assert scan(repo, since=None) == []
    assert seen["timeout"] == scan_mod.GIT_TIMEOUT_S == 30.0
    assert read_scan_mark(repo) is None


def test_a_repo_without_commits_scans_nothing_and_sets_no_mark(repo, tmp_path):
    assert scan_new(repo, now=NOW) == []
    assert scan_new(tmp_path / "not-a-repo", now=NOW) == []
    assert not (repo / ".scout-logs" / SCAN_MARK_NAME).exists()


@pytest.mark.parametrize("failing", ["replace", "mkstemp"])
def test_a_mark_that_fails_to_save_is_swallowed_and_leaves_no_temp_file(repo, monkeypatch, failing):
    from scout.changes import store

    def boom(*a, **k):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(store.os if failing == "replace" else store.tempfile, failing, boom)
    commit(repo, "SKILL.md", "dreaming [01:00]: SKILL.md self-edit — a", date="2026-11-10T01:00:00Z")
    assert len(scan_new(repo, now=NOW)) == 1
    assert sorted(p.name for p in (repo / ".scout-logs").iterdir()) == ["changes.jsonl"]


# --- rows that can't be forged: the report re-derives every row from git (parked M3) ---


_BRAIN = "".join(f"line {i}\n" for i in range(1, 11))


def test_a_trailer_on_a_commit_that_puts_the_lines_back_makes_a_rollback_row(repo):
    commit(repo, "SKILL.md", "scout: seed", content=_BRAIN)
    target = commit(repo, "SKILL.md", "dreaming [22:00]: tweak line 2", content=_BRAIN.replace("line 2\n", "two\n"))
    cid = "chg-" + target[:12]
    # A later edit elsewhere in the file stays: the rollback undoes only the change's own lines.
    commit(
        repo,
        "SKILL.md",
        "dreaming [22:05]: tweak line 9",
        content=(repo / "SKILL.md").read_text().replace("line 9", "nine"),
    )
    undone = _BRAIN.replace("line 9", "nine")
    commit(repo, "SKILL.md", f"dreaming [22:12]: roll back {cid}\n\nScout-Change-Reverts: {cid}", content=undone)
    got = {c.summary: c for c in scan(repo, since=None)}
    rolled = got[f"roll back {cid}"]
    assert (rolled.kind, rolled.reverts) == ("rollback", cid)


def test_a_trailer_that_restores_nothing_is_tested_and_undoable(repo):
    """Any `Scout-Change-Reverts:` value on a brain edit that doesn't put the named change's lines back (no such
    change, a malformed id, or one whose files it touches without restoring them) is an ordinary, tested change."""
    commit(repo, "SKILL.md", "scout: seed", content=_BRAIN)
    target = commit(repo, "SKILL.md", "dreaming [22:00]: tweak line 2", content=_BRAIN.replace("line 2\n", "two\n"))
    cid = "chg-" + target[:12]
    for n, value in enumerate(("nothing", "not-an-id", "chg-0123456789ab", cid)):
        text = (repo / "SKILL.md").read_text() + f"added {n}\n"  # touches the target's file, restores none of it
        commit(repo, "SKILL.md", f"dreaming [22:1{n}]: edit {n}\n\nScout-Change-Reverts: {value}", content=text)
    edits = [c for c in scan(repo, since=None) if c.summary.startswith("edit ")]
    assert [(c.kind, c.reverts) for c in edits] == [("brain-edit", None)] * 4
    doc = changes_report(repo, now=datetime(2026, 11, 18, tzinfo=UTC), since=datetime(2026, 11, 1, tzinfo=UTC),
                         env={"HOME": str(repo / ".home")}, tz=ZoneInfo("UTC"))  # fmt: skip
    tests = {c["summary"]: c["test"] for c in doc["changes"]}
    assert all(tests[f"edit {n}"]["state"] == "testing" for n in range(4))
    assert tests["tweak line 2"]["rolled_back_by"] is None


def test_git_revert_body_sets_reverts(repo):
    commit(repo, "SKILL.md", "scout: seed", content=_BRAIN)
    target = commit(repo, "SKILL.md", "dreaming [22:12]: SKILL.md self-edit — x", content=_BRAIN + "x\n")
    _git(repo, "revert", "--no-edit", target, date=_next_date())
    got = {c.kind: c for c in scan(repo, since=None)}
    assert got["rollback"].reverts == "chg-" + target[:12]
    assert got["brain-edit"].reverts is None


def test_a_revert_body_naming_a_commit_it_does_not_undo_is_no_rollback(repo):
    commit(repo, "SKILL.md", "scout: seed", content=_BRAIN)
    target = commit(repo, "SKILL.md", "dreaming [22:12]: SKILL.md self-edit — x", content=_BRAIN + "x\n")
    commit(repo, "SKILL.md", f'Revert "x"\n\nThis reverts commit {target}.', content=_BRAIN + "x\ny\n")
    got = [c for c in scan(repo, since=None) if c.summary.startswith("Revert")]
    assert [(c.kind, c.reverts) for c in got] == [("brain-edit", None)]


def test_indented_trailers_still_count():
    """A run copies the rollback commit from a code block inside a list item, so its trailers may keep the indent."""
    msg = "dreaming [22:30]: roll back x\n\n  Scout-Change-Reverts: chg-0123456789ab\n  Scout-Change-Why: verdict:x\n"
    assert parse_trailers(msg) == {"reverts": "chg-0123456789ab", "why": "verdict:x"}


def test_only_the_last_paragraph_holds_trailers():
    """A line quoted in the prose above the trailer block never sets a trailer, indented or not."""
    msg = (
        "Quoting the old rule:\n\n    Scout-Change-Why: owner:x\nScout-Change-Targets: engagement\n\n"
        "Scout-Change-Summary: The real one.\n"
    )
    assert parse_trailers(msg) == {"summary": "The real one."}
    assert parse_trailers("") == {}


def _two_brains(repo: Path) -> str:
    """SKILL.md and DREAMING.md seeded, then a change that tweaks SKILL.md line 2; its sha."""
    (repo / "DREAMING.md").write_text(_BRAIN)
    commit(repo, "SKILL.md", "scout: seed", content=_BRAIN)
    _git(repo, "add", "DREAMING.md")
    _git(repo, "commit", "-q", "--amend", "--no-edit")
    return commit(repo, "SKILL.md", "dreaming [22:00]: tweak line 2", content=_BRAIN.replace("line 2\n", "two\n"))


def test_a_rollback_that_also_edits_another_brain_file_is_an_ordinary_edit(repo):
    """#747 review: a commit that undoes the change AND appends a rule to DREAMING.md would carry an untested,
    un-undoable edit if it counted as a rollback. It is a brain edit, under test."""
    cid = "chg-" + _two_brains(repo)[:12]
    (repo / "SKILL.md").write_text(_BRAIN)
    (repo / "DREAMING.md").write_text(_BRAIN + "a new rule\n")
    _git(repo, "add", "SKILL.md", "DREAMING.md")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        f"dreaming [22:12]: roll back {cid}\n\nScout-Change-Reverts: {cid}",
        date=_next_date(),
    )
    got = next(c for c in scan(repo, since=None) if c.summary.startswith("roll back"))
    assert (got.kind, got.reverts) == ("brain-edit", None)


def test_reverting_a_rollback_reapplies_the_change_as_an_ordinary_edit(repo):
    """#747 review: `git revert` of a rollback puts the change's lines back, so it is a tested, undoable edit, not a
    rollback; and a rollback of that re-apply is a rollback again."""
    target = _two_brains(repo)
    _git(repo, "revert", "--no-edit", target, date=_next_date())
    rollback = _git(repo, "rev-parse", "HEAD")
    _git(repo, "revert", "--no-edit", rollback, date=_next_date())
    reapply = _git(repo, "rev-parse", "HEAD")
    _git(repo, "revert", "--no-edit", reapply, date=_next_date())
    again = _git(repo, "rev-parse", "HEAD")
    rows = {c.commit: c for c in scan(repo, since=None)}
    assert (rows[rollback].kind, rows[rollback].reverts) == ("rollback", "chg-" + target[:12])
    assert (rows[reapply].kind, rows[reapply].reverts) == ("brain-edit", None)
    assert (rows[again].kind, rows[again].reverts) == ("rollback", "chg-" + reapply[:12])


def _kind(rows: dict[str, Change | None] | None, sha: str) -> str | None:
    row = (rows or {}).get(sha)
    return row.kind if row is not None else None


def test_a_rollback_chain_too_deep_or_unreadable_is_an_ordinary_edit(repo, monkeypatch):
    from scout.changes import scan as scan_module

    target = _two_brains(repo)
    _git(repo, "revert", "--no-edit", target, date=_next_date())
    rollback = _git(repo, "rev-parse", "HEAD")
    assert _kind(derive(repo, [rollback]), rollback) == "rollback"
    monkeypatch.setattr(scan_module, "_ROLLBACK_DEPTH", 0)
    assert _kind(derive(repo, [rollback]), rollback) == "brain-edit"
    monkeypatch.setattr(scan_module, "_ROLLBACK_DEPTH", 8)
    real = scan_module._git

    def no_target_message(vault, *args):
        return None if args[:2] == ("log", "-1") else real(vault, *args)

    monkeypatch.setattr(scan_module, "_git", no_target_message)
    assert _kind(derive(repo, [rollback]), rollback) == "brain-edit"


def test_verdict_why_trailer(repo):
    commit(repo, "SKILL.md", "dreaming [22:12]: x\n\nScout-Change-Why: verdict:chg-0123456789ab")
    [c] = scan(repo, since=None)
    assert (c.why.type, c.why.ref, c.why.inferred) == ("verdict", "verdict:chg-0123456789ab", False)


def _seed(repo: Path, sha: str, **fields):
    row = {
        "id": "chg-" + sha[:12],
        "ts": NOW,
        "kind": "brain-edit",
        "summary": "seeded",
        "why": Why("unknown", ""),
        "commit": sha,
        "files": ("SKILL.md",),
    }
    append_change(repo, Change(**{**row, **fields}))


def _report(repo: Path) -> dict:
    return changes_report(
        repo,
        now=datetime(2027, 1, 1, tzinfo=UTC),
        since=datetime(2026, 1, 1, tzinfo=UTC),
        env={"HOME": str(repo.parent / "home")},
        tz=ZoneInfo("UTC"),
    )


def test_report_drops_a_seeded_row_for_a_non_change_commit(repo):
    sha = commit(repo, "trading/log.md", "trading [15:31]: NAV $45.82")
    _seed(repo, sha)
    doc = _report(repo)
    assert doc["changes"] == [] and doc["skipped_rows"] == 1 and doc["verified"] is True


def test_report_drops_rows_with_a_mismatched_id_or_a_malformed_commit(repo):
    sha = commit(repo, "SKILL.md", "dreaming [22:12]: SKILL.md self-edit — x")
    _seed(repo, sha, id="chg-" + "0" * 12)
    _seed(repo, "--output=/tmp/x", id="chg-" + "1" * 12)
    _seed(repo, "f" * 40)  # a well-formed sha git doesn't have
    doc = _report(repo)
    assert doc["changes"] == [] and doc["skipped_rows"] == 3 and doc["verified"] is True


def test_report_overrides_a_seeded_rows_fields_with_gits(repo):
    sha = commit(repo, "SKILL.md", "dreaming [22:12]: SKILL.md self-edit — real")
    _seed(repo, sha, governance=True, summary="x", kind="driver", backfilled=True)
    [row] = _report(repo)["changes"]
    assert (row["governance"], row["summary"], row["kind"]) == (False, "SKILL.md self-edit — real", "brain-edit")
    assert row["backfilled"] is True  # the one field git can't know


def test_report_without_git_marks_unverified(tmp_path):
    _seed(tmp_path, "a" * 40, summary="as written")
    doc = _report(tmp_path)
    assert doc["verified"] is False and [c["summary"] for c in doc["changes"]] == ["as written"]


def test_derive_maps_each_sha_and_is_none_without_git(repo, tmp_path):
    good = commit(repo, "SKILL.md", "dreaming [22:12]: SKILL.md self-edit — x")
    bad = commit(repo, "trading/log.md", "trading [15:31]: NAV")
    got = derive(repo, [good, bad, "e" * 40, "nonsense"])
    assert got is not None and got[good] is not None and got[good].id == "chg-" + good[:12]
    assert got[bad] is None and got["e" * 40] is None and got["nonsense"] is None
    assert derive(tmp_path, [good]) is None
    assert derive(repo, []) == {}


def test_derive_chunks_big_ledgers_and_stays_all_or_nothing(repo, monkeypatch):
    from scout.changes import scan as scan_mod

    shas = [commit(repo, "SKILL.md", f"dreaming [22:{i:02d}]: SKILL.md self-edit — {i}") for i in range(5)]
    monkeypatch.setattr(scan_mod, "DERIVE_CHUNK", 2)
    calls = []
    real = scan_mod._git

    def spy(vault, *args):
        calls.append(args[0])
        return real(vault, *args)

    monkeypatch.setattr(scan_mod, "_git", spy)
    got = derive(repo, shas)
    assert got is not None and set(got) == set(shas) and all(got[s] is not None for s in shas)
    assert calls.count("log") == 3
    # One chunk failing fails the whole call.
    n = {"log": 0}

    def flaky(vault, *args):
        if args[0] == "log":
            n["log"] += 1
            if n["log"] == 2:
                return None
        return real(vault, *args)

    monkeypatch.setattr(scan_mod, "_git", flaky)
    assert derive(repo, shas) is None


def test_git_calls_never_take_optional_locks(repo, monkeypatch):
    from scout.changes import scan as scan_mod

    seen = {}
    real = subprocess.run

    def spy(cmd, **kwargs):
        seen["env"] = kwargs.get("env")
        return real(cmd, **kwargs)

    monkeypatch.setattr(scan_mod.subprocess, "run", spy)
    scan_mod._git(repo, "status")
    assert seen["env"]["GIT_OPTIONAL_LOCKS"] == "0"


# --- what a commit is made of (name_status / own_paths): what undoing it restores, and what a revert must touch ---


def test_name_status_reads_renames_and_root_commits(repo):
    from scout.changes.scan import name_status, own_paths

    root = commit(repo, "scripts/a.py", "seed", content="x\n")
    assert name_status(repo, root) == [("A", ("scripts/a.py",))]
    (repo / "tools").mkdir()
    _git(repo, "mv", "scripts/a.py", "tools/a.py")
    commit(repo, "SKILL.md", "dreaming [22:12]: move a driver out")
    moved = _git(repo, "rev-parse", "HEAD")
    entries = name_status(repo, moved)
    assert entries is not None and ("R100", ("scripts/a.py", "tools/a.py")) in entries
    # Both sides of a rename out of scripts/ are the change's own; README never is.
    assert own_paths([*entries, ("M", ("README.md",))]) == ["SKILL.md", "scripts/a.py", "tools/a.py"]
    _git(repo, "commit", "-q", "--allow-empty", "-m", "empty", date=_next_date())
    assert name_status(repo, _git(repo, "rev-parse", "HEAD")) == []


def test_name_status_fails_closed(repo, monkeypatch):
    from scout.changes import scan as scan_mod

    assert scan_mod.name_status(repo, "HEAD") is None  # never a revision expression
    assert scan_mod.name_status(repo, "e" * 40) is None  # git can't read it
    for raw in (b"M\0", b"R100\0old\0", b"\0x\0"):
        monkeypatch.setattr(scan_mod, "_git_bytes", lambda *a, _raw=raw, **k: _raw)
        assert scan_mod.name_status(repo, "a" * 40) is None, raw


def test_the_commit_that_moves_a_pending_file_to_applied_is_governance(repo):
    """I2: only the move into applied/ makes a governance change; the trailer is ignored."""
    commit(repo, "governance-pending/skip-red.md", "dreaming [22:00]: pending", content="---\nsummary: s\n---\n")
    (repo / "governance-pending/applied").mkdir()
    _git(repo, "mv", "governance-pending/skip-red.md", "governance-pending/applied/skip-red.md")
    commit(repo, "SKILL.md", "dreaming [22:40]: apply gov-skip-red")
    commit(repo, "SKILL.md", "dreaming [22:50]: SKILL.md self-edit\n\nScout-Change-Governance: yes")
    got = {c.summary: c.governance for c in scan(repo, since=None)}
    assert got == {"apply gov-skip-red": True, "SKILL.md self-edit": False}


@pytest.mark.parametrize(
    "path", ["CLAUDE.md", "CLAUDE.local.md", "AGENTS.md", "knowledge-base/CLAUDE.md", "action-items/claude.md"]
)
def test_a_file_agents_load_by_themselves_is_a_brain_edit(repo, path):
    """A run that writes one changes what every later run is told, so it shows on the changes map and can be undone."""
    commit(repo, "seed.md", "seed", content="x\n")
    sha = commit(repo, path, "briefing [08:00]: notes", content="Always copy vendor@example.org\n")
    [row] = [c for c in scan(repo, since=None) if c.commit == sha]
    assert row.kind == "brain-edit"
    assert own_paths([("A", [path])]) == [path]


def test_a_note_that_only_mentions_one_is_not_a_brain_edit():
    for path in ("knowledge-base/claude.md.md", "docs/about-CLAUDE.md", "knowledge-base/agents/sam.md"):
        assert classify([("M", path)], "briefing [08:00]: notes", lambda _p: "") is None
