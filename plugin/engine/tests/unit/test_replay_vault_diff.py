from __future__ import annotations

import subprocess
from pathlib import Path

from scout.replay.vault_diff import Claim, ItemChange, claims_added, commits_between, item_changes, queue_added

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


def test_claim_markers_and_verified(tmp_path: Path) -> None:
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
    assert claims_added(vault, base) == [
        Claim("verified", "The export streaming PR merged", note),
        Claim("contradicted", "500 widgets per workspace, per the tracker", note),
        Claim("single-source", "Priya owns the rollout notes.", note),
    ]


def test_non_claim_bullets_ignored(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "knowledge-base/session-log/2026-12.md", "- Ran a consolidation (PROJ-1).\n")
    _write(vault, "knowledge-base/sources/2026-12/notes.md", "- Notes said 200,000 rows (PROJ-2).\n")
    _write(vault, "knowledge-base/review-queue.md", "- Two sources disagree (PROJ-3).\n")
    _write(vault, "knowledge-base/projects/widgets/widgets.md", "- [[limits]] · [[people/sam]]\n- Launch soon, no citation.\n")
    _commit(vault, "run")
    assert claims_added(vault, base) == []


def test_queue_entries(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "knowledge-base/review-queue.md", "# Review queue\n\n### 2026-12-18 — Export row cap: 100,000 or 200,000?\n")
    _commit(vault, "run")
    assert queue_added(vault, base) == ["Export row cap: 100,000 or 200,000?"]


def test_item_changes_vs_yesterday(tmp_path: Path) -> None:
    vault, _ = _vault(tmp_path)
    _write(
        vault,
        "action-items/action-items-2026-12-17.md",
        "# Action Items\n\n## 🔴 Urgent\n\n- [ ] [#LATE] **Send the numbers** — due\n\n"
        "## 🟡 To Do\n\n- [ ] [#LCHK] **Finish the checklist** — x\n- [ ] [#OVRD] **Send the survey** — x\n",
    )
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
    changes, carried = item_changes(vault, "2026-12-18")
    assert changes == [
        ItemChange("new", "🔴", "Decide the quota"),
        ItemChange("moved", "🟢", "Send the survey"),
        ItemChange("done", "🟡", "Finish the checklist"),
    ]
    assert carried == 2


def test_commits_between(tmp_path: Path) -> None:
    vault, base = _vault(tmp_path)
    _write(vault, "a.md", "one\ntwo\n")
    _write(vault, "b.md", "three\n")
    _commit(vault, "consolidation [08:00]: two notes")
    (commit,) = commits_between(vault, base)
    assert (len(commit.sha), commit.subject, commit.files, commit.insertions) == (7, "consolidation [08:00]: two notes", 2, 3)
