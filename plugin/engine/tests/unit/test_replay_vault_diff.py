from __future__ import annotations

import subprocess
from pathlib import Path

from scout.replay.vault_diff import (
    Claim,
    ItemChange,
    QueueEntry,
    claims_added,
    commit_before,
    commits_between,
    count_sources,
    item_changes,
    queue_added,
)

ENV = {
    "GIT_AUTHOR_NAME": "Alex Example",
    "GIT_AUTHOR_EMAIL": "alex@example.com",
    "GIT_COMMITTER_NAME": "Alex Example",
    "GIT_COMMITTER_EMAIL": "alex@example.com",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
}


def _git(vault: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(vault), *args], env=ENV, check=True, capture_output=True, text=True).stdout


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _commit(vault: Path, msg: str) -> str:
    _git(vault, "add", "-A")
    _git(vault, "commit", "-q", "-m", msg)
    return _git(vault, "rev-parse", "HEAD").strip()


def _vault(tmp_path: Path) -> tuple[Path, str]:
    vault = tmp_path / "vault"
    vault.mkdir()
    _git(vault, "init", "-q", "-b", "main")
    _write(vault, "knowledge-base/projects/widgets/knowledge/limits.md", "# Limits\n")
    return vault, _commit(vault, "fixture")


def test_claim_markers_and_cited_sources(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(
        vault,
        "knowledge-base/projects/widgets/knowledge/limits.md",
        "# Limits\n"
        "- The export streaming PR merged ([example-org/api#57](https://github.com/example-org/api/pull/57)).\n"
        "- 500 widgets per workspace, per the tracker (PROJ-1207). [contradicted]\n"
        "- [[people/priya|Priya]] owns the rollout notes. [single-source]\n",
    )
    _commit(vault, "run")
    note = "knowledge-base/projects/widgets/knowledge/limits"
    assert claims_added(vault, base, trackers=frozenset({"PROJ"})) == [
        Claim("cited", "The export streaming PR merged", note, 1),
        Claim("contradicted", "500 widgets per workspace, per the tracker", note, 1),
        Claim("single-source", "Priya owns the rollout notes.", note, 0),
    ]
    # Without knowing PROJ is a tracker the run read, a bare PROJ-1207 is not a source.
    assert claims_added(vault, base)[1].sources == 0


def test_personal_notes_and_moved_lines_are_not_claims(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    _write(vault, "knowledge-base/projects/widgets/old.md", "- Exports stream (example-org/api#57).\n")
    base = _commit(vault, "before")
    (vault / "knowledge-base/projects/widgets/old.md").unlink()
    _write(vault, "knowledge-base/projects/widgets/new.md", "- Exports stream (example-org/api#57).\n")
    _write(vault, "knowledge-base/personal/vet.md", "- The vet bill was paid (PROJ-9, example-org/api#3).\n")
    _commit(vault, "move and a personal note")
    assert claims_added(vault, base) == []


def test_note_with_non_ascii_name_is_read(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "knowledge-base/people/jiří novák.md", "- Jiří owns exports (example-org/api#57).\n")
    _commit(vault, "run")
    (claim,) = claims_added(vault, base)
    assert claim.note == "knowledge-base/people/jiří novák" and claim.sources == 1


def test_non_claim_bullets_ignored(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "knowledge-base/session-log/2026-12.md", "- Ran a consolidation (PROJ-1).\n")
    _write(vault, "knowledge-base/sources/2026-12/notes.md", "- Notes said 200,000 rows (PROJ-2).\n")
    _write(vault, "knowledge-base/review-queue.md", "- Two sources disagree (PROJ-3).\n")
    _write(
        vault,
        "knowledge-base/projects/widgets/widgets.md",
        "- [[limits]] · [[people/sam]]\n- Launch soon, no citation.\n",
    )
    _commit(vault, "run")
    assert claims_added(vault, base) == []


def test_queue_entries(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(
        vault,
        "knowledge-base/review-queue.md",
        "# Review queue\n\n### 2026-12-18 — Export row cap: 100,000 or 200,000?\n"
        "**Claim:** the notes say 200,000; PROJ-1241 says 100,000 [contradicted]\n\n"
        "### 2026-12-18 — Who owns the runbook?\n",
    )
    _commit(vault, "run")
    assert queue_added(vault, base) == [
        QueueEntry("Export row cap: 100,000 or 200,000?", "contradicted"),
        QueueEntry("Who owns the runbook?", None),
    ]


def test_queue_marker_in_another_hunk_is_not_attached(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    filler = "".join(f"- old line {i}\n" for i in range(20))
    _write(vault, "knowledge-base/review-queue.md", "# Review queue\n" + filler + "## Resolved\n")
    base = _commit(vault, "before")
    _write(
        vault,
        "knowledge-base/review-queue.md",
        "# Review queue\n### 2026-12-18 — Who owns the runbook?\n"
        + filler
        + "## Resolved\n- An old cap claim [contradicted]\n",
    )
    _commit(vault, "run")
    assert queue_added(vault, base) == [QueueEntry("Who owns the runbook?", None)]


def test_count_sources() -> None:
    assert count_sources("merged ([example-org/api#57](https://github.com/example-org/api/pull/57))") == 1
    assert (
        count_sources("[[people/sam|Sam]] closed [PROJ-1241](https://linear.app/x/issue/PROJ-1241). See [[exports]]")
        == 1
    )
    assert count_sources("api#40 and https://github.com/example-org/api/pull/57 and example-org/api#40") == 2
    assert count_sources("[[people/priya|Priya]] said so") == 0


def test_count_sources_ignores_non_tickets_and_topic_links() -> None:
    assert count_sources("Export hashes with SHA-256, UTF-8 encoded, per ISO-8601") == 0
    assert count_sources("Exports stream, see [[exports]] and [[limits]]") == 0
    assert count_sources("PROJ-1 and UTF-8", trackers={"PROJ"}) == 1
    assert count_sources("per [[sources/2026-12/2026-12-17-sync|the sync]]") == 1
    assert count_sources("per [[2026-12-17-sync]]", source_notes={"2026-12-17-sync"}) == 1


YESTERDAY = (
    "# Action Items\n\n## 🔴 Urgent\n\n- [ ] [#LATE] **Send the numbers** — due\n\n"
    "## 🟡 To Do\n\n- [ ] [#LCHK] **Finish the checklist** — x\n- [ ] [#OVRD] **Send the survey** — x\n"
)


def test_item_changes_vs_yesterday(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    _write(vault, "action-items/action-items-2026-12-17.md", YESTERDAY)
    base = _commit(vault, "yesterday")
    _write(
        vault,
        "action-items/action-items-2026-12-18.md",
        "# Action Items\n\n## 💡 Today's Focus\n\n- **Decide the quota** — focus bullet\n\n"
        "## 🔴 Urgent\n\n- [ ] [#LATE] **Send the numbers** — due\n"
        "- [ ] [#QUOTA] **Decide the quota** — new\n\n## 🟢 Watching\n\n- [ ] [#OVRD] **Send the survey** — x\n\n"
        "## ✅ Recently Completed\n\n- [x] [#LCHK] **Finish the checklist** — done\n\n"
        "## 🪵 Run notes\n\n- **2026-12-18 08:00 UTC** (morning briefing) — 1 new\n",
    )
    _commit(vault, "run")
    changes, carried = item_changes(vault, "2026-12-18", base)
    assert changes == [
        ItemChange("new", "🔴", "Decide the quota"),
        ItemChange("moved", "🟢", "Send the survey"),
        ItemChange("done", "🟡", "Finish the checklist"),
    ]
    assert carried == 2


def test_item_changes_count_only_this_run(tmp_path: Path) -> None:
    """A later run compares with today's file as it found it, not with yesterday's."""
    vault, _ = _vault(tmp_path)
    _write(vault, "action-items/action-items-2026-12-17.md", YESTERDAY)
    _write(vault, "action-items/action-items-2026-12-18.md", YESTERDAY + "- [ ] [#QUOTA] **Decide the quota** — new\n")
    base = _commit(vault, "the 08:00 briefing")
    _write(
        vault,
        "action-items/action-items-2026-12-18.md",
        YESTERDAY.replace("- [ ] [#LATE]", "- [x] [#LATE]") + "- [ ] [#QUOTA] **Decide the quota** — new\n",
    )
    _commit(vault, "the 11:00 consolidation")
    changes, carried = item_changes(vault, "2026-12-18", base)
    assert changes == [ItemChange("done", "🔴", "Send the numbers")]
    assert carried == 3


def test_item_changes_without_a_baseline_report_nothing(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "action-items/action-items-2026-12-18.md", YESTERDAY)
    _commit(vault, "run")
    assert item_changes(vault, "2026-12-18", base) == ([], 0)


def test_commits_between(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "a.md", "one\ntwo\n")
    _write(vault, "b.md", "three\n")
    _commit(vault, "consolidation [08:00]: two notes")
    (commit,) = commits_between(vault, base)
    assert (len(commit.sha), commit.subject, commit.files, commit.insertions) == (
        7,
        "consolidation [08:00]: two notes",
        2,
        3,
    )


def test_commit_subject_with_separators(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "a.md", "one\n")
    _commit(vault, "fix @@ hunk parsing")
    assert [c.subject for c in commits_between(vault, base)] == ["fix @@ hunk parsing"]


def test_commit_before_an_empty_repo(tmp_path: Path) -> None:
    vault = tmp_path / "empty"
    vault.mkdir()
    _git(vault, "init", "-q")
    assert commit_before(vault, 1797580800.0) is None
