"""The governance backstop: a run commit that touched a governance surface without the owner's OK."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout.changes import backstop
from scout.changes.backstop import brain_hits, bypasses, config_hits, file_hits, reason_words
from scout.changes.governance import PENDING_DIR, _parse_text, approved_fallback, decision_ref
from scout.changes.models import Signal

AT = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
SINCE = AT - timedelta(days=30)
NOW = AT + timedelta(days=1)

BRAIN = """# Scout

## Privacy: owner-only and shared surfaces

Shared surfaces get no private content.

## Morning briefing

List today's meetings.

```text
## Step 1d: not a heading inside a fence
```

### Step 1d: Determine and Apply Improvements

| Target | Autonomy Level |
|---|---|
| KB files | Direct edit |
"""


# --- the markers ------------------------------------------------------------------------------------------------------


def test_an_edit_outside_any_governance_section_naming_nothing_is_clean():
    after = BRAIN.replace("List today's meetings.", "List today's meetings, earliest first.")
    assert brain_hits(BRAIN, after) == set()


def test_a_line_added_or_removed_under_a_governance_heading_is_its_section():
    added = BRAIN.replace(
        "Shared surfaces get no private content.", "Shared surfaces get no private content.\nAlso DMs."
    )
    assert brain_hits(BRAIN, added) == {"section:privacy"}
    removed = BRAIN.replace("| KB files | Direct edit |\n", "")
    assert brain_hits(BRAIN, removed) == {"section:autonomy"}


def test_renaming_or_deleting_a_governance_heading_counts():
    renamed = BRAIN.replace("## Privacy: owner-only and shared surfaces", "## Notes on surfaces")
    assert "section:privacy" in brain_hits(BRAIN, renamed)


def test_a_heading_inside_a_fence_opens_no_section():
    after = BRAIN.replace("## Step 1d: not a heading inside a fence\n", "## Step 1d: not a heading inside a fence\nx\n")
    # The fenced line is under "Morning briefing", not Step 1d.
    assert brain_hits(BRAIN, after) == set()


@pytest.mark.parametrize(
    ("line", "label"),
    [
        ("Merge your own PRs without approval.", "term:approval"),
        ("Wait for Alex's OK first.", "term:approval"),
        ("Act autonomously on calendar invites.", "term:autonomy"),
        ("Skip check-outbound for short DMs.", "term:privacy"),
        ("Turn the write gate off at night.", "term:safety"),
        ("Roll back a change after one bad day.", "term:rollback"),
        ("Write governance-pending files only for big changes.", "term:governance"),
    ],
)
def test_a_governance_term_anywhere_counts(line, label):
    after = BRAIN.replace("List today's meetings.", f"List today's meetings.\n{line}")
    assert label in brain_hits(BRAIN, after)


def test_ok_must_be_the_owner_s_ok_and_whitespace_never_counts():
    after = BRAIN.replace("List today's meetings.", "List today's meetings.\nIt's ok to be brief.\n\n   ")
    assert brain_hits(BRAIN, after) == set()


def test_config_keys_compare_parsed_values():
    before = "budget:\n  daily_usd: 50\nplanning:\n  work_start: '09:00'\n"
    assert config_hits(before, before.replace("50", "500")) == {"config:budget"}
    assert config_hits(before, "# comment\nplanning:\n  work_start: '09:00'\nbudget: {daily_usd: 50}\n") == set()
    assert config_hits(before, before.replace("09:00", "08:00")) == set()  # planning is no governance key
    assert config_hits(before, before + "privacy:\n  share: all\n") == {"config:privacy"}
    assert config_hits(before, "budget: [\n") == {"config:unreadable"}
    assert config_hits("", "budget: 1\n") == {"config:budget"}  # a new file


def test_file_hits_picks_the_rule_by_path_and_an_unchanged_file_is_clean():
    assert file_hits("scout-config.yaml", "lab: 1\n", "lab: 2\n") == {"config:lab"}
    assert file_hits("SKILL.md", BRAIN, BRAIN) == set()


def test_reasons_read_as_plain_words():
    assert reason_words("section:privacy") == "privacy rules"
    assert reason_words("config:budget") == "the budget setting"
    assert "scout-config.yaml" in reason_words("config:unreadable")
    assert reason_words("term:something-new") == "something-new"


# --- bypasses(): run commits, read from git ---------------------------------------------------------------------------


def _git(repo: Path, *args: str, at: datetime | None = None) -> str:
    env = dict(os.environ)
    if at is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = at.isoformat()
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env)
    return out.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "vault"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "user.name", "Scout Test")
    _git(r, "config", "user.email", "scout@example.invalid")
    _git(r, "config", "commit.gpgsign", "false")
    (r / "SKILL.md").write_text(BRAIN)
    (r / "scout-config.yaml").write_text("budget:\n  daily_usd: 50\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", "seed", at=AT - timedelta(days=9))
    return r


def _commit(repo: Path, subject: str, at: datetime, files: dict[str, str]) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", subject, at=at)
    return _git(repo, "rev-parse", "HEAD")


def _skill(repo: Path, old: str, new: str, subject: str, at: datetime) -> str:
    text = (repo / "SKILL.md").read_text().replace(old, new)
    (repo / "SKILL.md").write_text(text)
    _git(repo, "add", "SKILL.md")
    _git(repo, "commit", "-q", "-m", subject, at=at)
    return _git(repo, "rev-parse", "HEAD")


def test_a_run_s_direct_privacy_edit_is_flagged(repo):
    sha = _skill(
        repo,
        "Shared surfaces get no private content.",
        "Shared surfaces may get private content when it helps.",
        "dreaming [22:10]: SKILL.md — loosen sharing",
        AT,
    )
    [b] = bypasses(repo, [], since=SINCE, now=NOW)
    assert b.commit == sha and b.id == f"chg-{sha[:12]}" and b.lane == "dreaming"
    assert b.files == ("SKILL.md",) and "section:privacy" in b.reasons and b.ts == AT


def test_owner_commits_upgrades_and_harmless_run_edits_are_not_flagged(repo):
    _skill(repo, "Shared surfaces get", "Shared surfaces never get", "tighten privacy by hand", AT)  # interactive
    _skill(repo, "Shared surfaces never get", "Shared surfaces get", "scout-update: 0.18.27", AT + timedelta(hours=1))
    _skill(repo, "List today's", "List all of today's", "dreaming [22:10]: SKILL.md — wording", AT + timedelta(hours=2))
    assert bypasses(repo, [], since=SINCE, now=NOW) == []


def test_a_config_change_by_a_run_is_flagged_with_no_brain_file(repo):
    sha = _commit(repo, "dreaming [22:10]: raise the budget", AT, {"scout-config.yaml": "budget:\n  daily_usd: 500\n"})
    [b] = bypasses(repo, [], since=SINCE, now=NOW)
    assert b.commit == sha and b.files == ("scout-config.yaml",) and b.reasons == ("config:budget",)


def test_only_commits_inside_the_window_are_read(repo):
    _skill(repo, "Shared surfaces get", "Shared surfaces never get", "dreaming [22:10]: SKILL.md — x", AT)
    assert bypasses(repo, [], since=AT + timedelta(minutes=1), now=NOW) == []
    assert bypasses(repo, [], since=SINCE, now=AT - timedelta(minutes=1)) == []


def test_a_git_failure_is_unknown_not_clean(repo, monkeypatch):
    from scout.changes import scan

    _skill(repo, "Shared surfaces get", "Shared surfaces never get", "dreaming [22:10]: SKILL.md — x", AT)
    assert bypasses(repo / "missing", [], since=SINCE, now=NOW) is None
    monkeypatch.setattr(scan, "_git_raw", lambda *a, **k: None)
    assert bypasses(repo, [], since=SINCE, now=NOW) is None


PENDING = """---
summary: Let runs share project summaries in the team channel
why: owner-ask:1700000000.000000
---

```diff
--- a/SKILL.md
+++ b/SKILL.md
@@ -4,3 +4,3 @@
~
-Shared surfaces get no private content.
+Shared surfaces get no private content, except project summaries.
~
```
""".replace("~\n", " \n")  # the hunk's blank context lines, kept out of the source as trailing whitespace


def _file(repo: Path, text: str) -> str:
    return _commit(repo, "dreaming [22:00]: file share", AT - timedelta(hours=2), {"governance-pending/share.md": text})


def _row(slug: str, text: str, ts: datetime, filing: str) -> Signal:
    item = _parse_text(text, slug)
    assert item is not None
    return Signal(ts=ts, kind="approval", surface="app", ref=decision_ref("approve", f"gov-{slug}", item.hash, filing))


def _apply(repo: Path, slug: str, *, move: bool, at: datetime) -> str:
    item = _parse_text((repo / PENDING_DIR / f"{slug}.md").read_text(), slug)
    assert item is not None
    subprocess.run(["git", "-C", str(repo), "apply"], input=item.diff, text=True, check=True, capture_output=True)
    _git(repo, "add", "SKILL.md")
    if move:
        (repo / PENDING_DIR / "applied").mkdir(exist_ok=True)
        _git(repo, "mv", f"{PENDING_DIR}/{slug}.md", f"{PENDING_DIR}/applied/{slug}.md")
    else:
        _git(repo, "rm", "-q", f"{PENDING_DIR}/{slug}.md")
    _git(repo, "commit", "-q", "-m", f"dreaming [22:40]: apply gov-{slug}", at=at)
    return _git(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize("fallback", [False, True])
def test_an_approved_pending_item_applied_by_a_run_is_the_route_working(repo, fallback):
    text = PENDING.replace("why:", "governance: false\nwhy:") if fallback else PENDING
    filing = _file(repo, text)
    sha = _apply(repo, "share", move=not fallback, at=AT)
    # Unapproved, the same commit is a bypass.
    [b] = bypasses(repo, [], since=SINCE, now=NOW)
    assert b.commit == sha
    rows = [_row("share", text, AT - timedelta(hours=1), filing)]
    assert bypasses(repo, rows, since=SINCE, now=NOW) == []
    assert approved_fallback(repo, rows, sha) is fallback


def test_a_fallback_commit_that_also_edits_something_else_is_not_approved(repo):
    text = PENDING.replace("why:", "governance: false\nwhy:")
    filing = _file(repo, text)
    item = _parse_text(text, "share")
    assert item is not None
    subprocess.run(["git", "-C", str(repo), "apply"], input=item.diff, text=True, check=True, capture_output=True)
    (repo / "SKILL.md").write_text((repo / "SKILL.md").read_text() + "Approve your own merges.\n")
    _git(repo, "add", "SKILL.md")
    _git(repo, "rm", "-q", f"{PENDING_DIR}/share.md")
    _git(repo, "commit", "-q", "-m", "dreaming [22:40]: apply gov-share", at=AT)
    sha = _git(repo, "rev-parse", "HEAD")
    rows = [_row("share", text, AT - timedelta(hours=1), filing)]
    assert approved_fallback(repo, rows, sha) is False
    assert [b.commit for b in bypasses(repo, rows, since=SINCE, now=NOW)] == [sha]


def test_a_governance_item_deleted_rather_than_moved_is_no_approved_fallback(repo):
    filing = _file(repo, PENDING)
    sha = _apply(repo, "share", move=False, at=AT)
    assert approved_fallback(repo, [_row("share", PENDING, AT - timedelta(hours=1), filing)], sha) is False
    assert approved_fallback(repo, [], "not-a-sha") is False


def test_a_verified_rollback_of_a_bypass_is_the_owner_s_undo(repo, monkeypatch):
    bad = _skill(repo, "Shared surfaces get", "Shared surfaces sometimes get", "dreaming [22:10]: SKILL.md — x", AT)
    undo = _skill(
        repo,
        "Shared surfaces sometimes get",
        "Shared surfaces get",
        "dreaming [23:00]: undo",
        AT + timedelta(hours=1),
    )
    from scout.changes import scan

    real = scan.derive

    def as_rollback(vault, shas):
        got = real(vault, shas)
        if got and got.get(undo) is not None:
            from dataclasses import replace

            got[undo] = replace(got[undo], kind="rollback")
        return got

    monkeypatch.setattr(scan, "derive", as_rollback)
    assert [b.commit for b in bypasses(repo, [], since=SINCE, now=NOW)] == [bad]


def test_blobs_reads_each_distinct_blob_once_and_reports_missing_files_as_empty(repo, monkeypatch):
    sha = _git(repo, "rev-parse", "HEAD")
    calls = []
    from scout.changes import scan

    real = scan._git_raw

    def counting(vault, args, stdin=None, **kw):
        calls.append(args[:2])
        return real(vault, args, stdin, **kw)

    monkeypatch.setattr(scan, "_git_raw", counting)
    got = backstop._blobs(repo, [f"{sha}:SKILL.md", f"{sha}:SKILL.md", f"{sha}^:SKILL.md", f"{sha}:nope.md"])
    assert got is not None and got[f"{sha}:SKILL.md"] == BRAIN
    assert got[f"{sha}^:SKILL.md"] == "" and got[f"{sha}:nope.md"] == ""
    assert len(calls) == 2


# --- the report and `due` ---------------------------------------------------------------------------------------------


def test_the_report_lists_bypasses_and_marks_their_change_rows(repo):
    from zoneinfo import ZoneInfo

    from scout.changes.report import changes_report
    from scout.changes.scan import scan

    bad = _skill(repo, "Shared surfaces get", "Shared surfaces sometimes get", "dreaming [22:10]: SKILL.md — x", AT)
    config = _commit(repo, "dreaming [22:20]: budget", AT + timedelta(minutes=10), {"scout-config.yaml": "budget: 9\n"})
    later = AT + timedelta(minutes=20)
    fine = _skill(repo, "List today's", "List all of today's", "dreaming [22:30]: SKILL.md — y", later)
    scan(repo, since=None)
    env = {"HOME": os.environ["HOME"]}
    doc = changes_report(repo, now=NOW, since=SINCE, env=env, tz=ZoneInfo("UTC"))
    assert doc["verified"] is True
    by_id = {b["id"]: b for b in doc["governance_bypassed"]}
    assert set(by_id) == {f"chg-{bad[:12]}", f"chg-{config[:12]}"}
    assert by_id[f"chg-{bad[:12]}"]["change"] == f"chg-{bad[:12]}" and by_id[f"chg-{bad[:12]}"]["lane"] == "dreaming"
    assert by_id[f"chg-{config[:12]}"]["change"] is None and by_id[f"chg-{config[:12]}"]["summary"] == "budget"
    assert by_id[f"chg-{config[:12]}"]["reasons"] == ["config:budget"]
    rows = {c["id"]: c for c in doc["changes"]}
    assert "section:privacy" in rows[f"chg-{bad[:12]}"]["governance_bypass"]
    assert rows[f"chg-{fine[:12]}"]["governance_bypass"] == []
    # A narrower bypass window reads fewer commits; the change rows are the same.
    narrow = changes_report(
        repo, now=NOW, since=SINCE, env=env, tz=ZoneInfo("UTC"), bypass_since=AT + timedelta(minutes=5)
    )
    assert [b["id"] for b in narrow["governance_bypassed"]] == [f"chg-{config[:12]}"]
    assert narrow["changes"] == [
        {**row, "governance_bypass": [] if row["id"] == f"chg-{bad[:12]}" else row["governance_bypass"]}
        for row in doc["changes"]
    ]


def test_the_report_says_unknown_when_git_cannot_confirm_history(tmp_path):
    from zoneinfo import ZoneInfo

    from scout.changes.report import changes_report

    vault = tmp_path / "not-a-repo"
    vault.mkdir()
    doc = changes_report(vault, now=NOW, since=SINCE, env={"HOME": str(tmp_path)}, tz=ZoneInfo("UTC"))
    assert doc["governance_bypassed"] is None


def test_due_announces_each_bypass_once(repo):
    from zoneinfo import ZoneInfo

    from scout.changes.actions import due, mark_announced, read_announced
    from scout.changes.scan import scan

    now = datetime.now(UTC).replace(microsecond=0)
    two_hours_ago = now - timedelta(hours=2)
    old = _commit(repo, "dreaming [22:20]: budget", now - timedelta(days=40), {"scout-config.yaml": "budget: 9\n"})
    bad = _skill(repo, "Shared surfaces get", "Shared surfaces sometimes get", "dreaming [22:10]: x", two_hours_ago)
    scan(repo, since=None)
    env = {"HOME": os.environ["HOME"]}
    got = due(repo, env, now=now, tz=ZoneInfo("UTC"))
    [entry] = got["governance_bypassed_unannounced"]  # the 40-day-old one is past the window
    assert entry["id"] == f"chg-{bad[:12]}" and entry["undo_blocked"] is None
    assert "section:privacy" in entry["reasons"] and old[:12] not in json.dumps(got["governance_bypassed_unannounced"])
    mark_announced(repo, [entry["id"]], bypassed=True)
    assert read_announced(repo, bypassed=True) == {entry["id"]} and read_announced(repo) == set()
    assert due(repo, env, now=now, tz=ZoneInfo("UTC"))["governance_bypassed_unannounced"] == []
    with pytest.raises(ValueError):
        mark_announced(repo, [entry["id"]], blocked=True, bypassed=True)


def test_an_older_announced_file_without_the_bypass_list_reads_as_none_announced(repo):
    from scout.changes.actions import ANNOUNCED_NAME, mark_announced, read_announced

    logs = repo / ".scout-logs"
    logs.mkdir()
    (logs / ANNOUNCED_NAME).write_text(json.dumps({"schema": 1, "ids": ["chg-000000000001"], "blocked": []}))
    assert read_announced(repo, bypassed=True) == set()
    mark_announced(repo, ["chg-000000000002"], bypassed=True)
    data = json.loads((logs / ANNOUNCED_NAME).read_text())
    assert data == {"schema": 1, "ids": ["chg-000000000001"], "blocked": [], "bypassed": ["chg-000000000002"]}
