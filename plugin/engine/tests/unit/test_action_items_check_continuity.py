"""`scoutctl action-items check-continuity`: no open task may vanish between daily files (#545).

action-items.md carried it as a multi-line shell script (variables, command substitutions, a function and
process substitution), which a run's permission rules can refuse. Every `[#TAG]` open in the earlier day's file or
the committed backlog must be open today (daily file or working backlog), closed today or auto-archived today.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.action_items.cli import app

DAY = "2026-04-18"
PREV = "2026-04-16"  # a gap day: the latest earlier file, not yesterday's
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Scout Bot",
    "GIT_AUTHOR_EMAIL": "alex@example.com",
    "GIT_COMMITTER_NAME": "Scout Bot",
    "GIT_COMMITTER_EMAIL": "alex@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(vault: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(vault), *args], env={**os.environ, **GIT_ENV}, check=True, capture_output=True)


def _rows(*tags: str, done: tuple[str, ...] = ()) -> str:
    lines = [f"- [ ] [#{t}] **task {t}** body" for t in tags] + [f"- [x] [#{t}] **task {t}** done" for t in done]
    return "# Action items\n\n## 🔴 Today\n" + "\n".join(lines) + "\n"


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    ai = v / "action-items"
    (ai / "archive").mkdir(parents=True)
    (v / "scout-config.yaml").write_text("platform: macos\n", encoding="utf-8")
    (ai / f"action-items-{PREV}.md").write_text(_rows("AAA1", "BBB2", "CCC3"), encoding="utf-8")
    (ai / "backlog.md").write_text("# Backlog\n- [ ] [#BKL1] **later** body\n", encoding="utf-8")
    _git(v, "init", "-q")
    _git(v, "add", "-A")
    _git(v, "commit", "-q", "-m", "seed")
    return v


def _check(vault: Path, *extra: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["check-continuity", "--data-dir", str(vault), "--date", DAY, *extra])
    return result.exit_code, result.stdout


def _today(vault: Path, text: str) -> None:
    (vault / "action-items" / f"action-items-{DAY}.md").write_text(text, encoding="utf-8")


def test_every_item_carried_holds(vault: Path) -> None:
    _today(vault, _rows("AAA1", "BBB2", "CCC3", "NEW4"))
    code, out = _check(vault)
    assert code == 0, out
    assert f"open rows 4 ({PREV}) → 5 today" in out and "every task accounted for" in out
    assert "Open before" not in out


def test_a_collapsed_item_drops_the_count_and_is_named(vault: Path) -> None:
    _today(vault, _rows("AAA1", "BBB2"))
    code, out = _check(vault)
    assert code == 1
    assert "1 task missing" in out and "Put each one back as its own `- [ ]` row" in out
    assert "  Open before, now gone: [#CCC3]\n" in out


def test_a_new_task_does_not_hide_a_lost_one(vault: Path) -> None:
    """Five open before and five now, but one of them is gone: comparing totals let this pass."""
    _today(vault, _rows("AAA1", "BBB2", "NEW4"))
    code, out = _check(vault)
    assert code == 1 and "[#CCC3]" in out and "NEW4" not in out
    # Each way out the message names: the row is back with its tag, or it is closed.
    _today(vault, _rows("AAA1", "BBB2", "NEW4", "CCC3"))
    assert _check(vault)[0] == 0
    _today(vault, _rows("AAA1", "BBB2", "NEW4", done=("CCC3",)))
    assert _check(vault)[0] == 0


def test_a_carried_task_with_a_new_tag_is_a_lost_one(vault: Path) -> None:
    _today(vault, _rows("AAA1", "BBB2", "CCC9"))
    code, out = _check(vault)
    assert code == 1 and "[#CCC3]" in out and "the tag it had" in out


def test_a_row_in_a_comment_or_a_fence_is_not_open(vault: Path) -> None:
    """A deleted row kept in a comment doesn't need carrying, and hiding a row in one doesn't carry it."""
    hidden = "\n<!-- removed by Alex\n- [ ] [#GONE] **task GONE** body\n-->\n```\n- [ ] [#FENC] **example**\n```\n"
    prev = vault / "action-items" / f"action-items-{PREV}.md"
    prev.write_text(_rows("AAA1", "BBB2", "CCC3") + hidden, encoding="utf-8")
    _today(vault, _rows("AAA1", "BBB2", "CCC3"))
    assert _check(vault)[0] == 0
    _today(vault, _rows("AAA1", "BBB2") + "\n<!--\n- [ ] [#CCC3] **task CCC3** body\n-->\n")
    code, out = _check(vault)
    assert code == 1 and "[#CCC3]" in out


def test_a_task_checked_in_the_backlog_is_closed(vault: Path) -> None:
    _today(vault, _rows("AAA1", "BBB2", "CCC3"))
    (vault / "action-items" / "backlog.md").write_text("# Backlog\n- [x] [#BKL1] **later** body\n", encoding="utf-8")
    assert _check(vault)[0] == 0


def test_closed_and_auto_archived_rows_account_for_the_drop(vault: Path) -> None:
    _today(vault, _rows("AAA1", done=("BBB2",)))
    (vault / "action-items" / "archive" / "stale-items-2026-04.md").write_text(
        f"# Stale\n\n## {DAY} — 1 item untouched for 60+ days\n\n- [ ] [#CCC3] **task CCC3** body\n"
        "  - _auto-archived 2026-04-18 · unchanged since 2026-02-01_\n\n"
        "## 2026-04-01 — 1 item\n\n- [ ] [#OLD9] **old** body\n",
        encoding="utf-8",
    )
    code, out = _check(vault, "--json")
    assert code == 0, out
    got = json.loads(out)
    assert got["closed_today"] == 1 and got["archived_today"] == 1
    assert got["missing"] == [] and got["dropped"] is False


RUN_NOTES = "\n## 🪵 Run notes & connector availability\n\n- **2026-04-18 07:40 UTC** (morning-briefing) — ok\n"


def test_a_carried_closure_excuses_no_drop(vault: Path) -> None:
    """Only a task open before and ticked today is closed today: a ✅ row carried from an earlier day, or ticked
    twice, closes nothing more (#931)."""
    prev = vault / "action-items" / f"action-items-{PREV}.md"
    prev.write_text(_rows("AAA1", "BBB2", "CCC3", done=("OLD9",)), encoding="utf-8")
    _today(vault, _rows("AAA1", "BBB2", done=("OLD9", "NEW5")))
    code, out = _check(vault, "--json")
    assert code == 1
    got = json.loads(out)
    assert got["closed_today"] == 0 and got["missing"] == ["CCC3"] and got["dropped"] is True
    _today(vault, _rows("AAA1", done=("OLD9", "BBB2", "BBB2", "CCC3")))
    got = json.loads(_check(vault, "--json")[1])
    assert got["closed_today"] == 2 and got["dropped"] is False


def test_a_drop_is_a_closure_and_nothing_else_excuses_one(vault: Path) -> None:
    """A line a run writes about a drop is no closure: the user's drop is ticked into ✅ Recently Completed."""
    _today(vault, _rows("AAA1", "BBB2") + RUN_NOTES + "  - Dropped [#CCC3] — Alex: //==<< drop this, not needed\n")
    code, out = _check(vault, "--json")
    assert code == 1
    assert "dropped_today" not in json.loads(out)
    _today(vault, _rows("AAA1", "BBB2", done=("CCC3",)) + RUN_NOTES)
    code, out = _check(vault)
    assert code == 0, out
    assert "1 closed, 0 auto-archived: every task accounted for" in out


def test_the_committed_backlog_counts_before_and_the_working_one_now(vault: Path) -> None:
    """An item moved from the backlog into today's file is carried; one dropped from both is missing."""
    _today(vault, _rows("AAA1", "BBB2", "CCC3", "BKL1"))
    (vault / "action-items" / "backlog.md").write_text("# Backlog\n", encoding="utf-8")
    assert _check(vault)[0] == 0
    _today(vault, _rows("AAA1", "BBB2", "CCC3"))
    code, out = _check(vault)
    assert code == 1 and "now gone: [#BKL1]\n" in out


def test_no_earlier_file_has_nothing_to_compare(tmp_path: Path) -> None:
    v = tmp_path / "vault"
    (v / "action-items").mkdir(parents=True)
    (v / "action-items" / f"action-items-{DAY}.md").write_text(_rows("AAA1"), encoding="utf-8")
    code, out = _check(v)
    assert code == 0 and "no earlier daily file" in out


def test_no_daily_file_cannot_check(vault: Path) -> None:
    code, out = _check(vault)
    assert code == 2 and "cannot check" in out


def test_the_phase_runs_it_in_place_of_the_script() -> None:
    text = (Path(__file__).resolve().parents[3] / "phases" / "core" / "action-items.md").read_text(encoding="utf-8")
    # `precommit` runs it (#931); the phase names the check by its precommit name.
    assert "scripts/scoutctl action-items precommit --data-dir {{SCOUT_DIR}}" in text
    assert "the `continuity` check (*Pre-Commit Checks*)" in text
    assert "open_tags()" not in text and "PREV=$(" not in text
