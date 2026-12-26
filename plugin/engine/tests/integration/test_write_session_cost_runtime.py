"""write-session-cost.sh's fallback row names the run's agent runtime (plan 2F.2, #909 review S1).

The runners call it when `scoutctl budget record-run` fails. budget_check.decide() counts a failed row only
against its own runtime's slots, and a row with no runtime is Claude Code's, so the fallback row of a failed agy
run must say it was agy's, or it backs off every Claude slot.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout.scripts.budget_check import EXIT_BACKOFF, EXIT_PROCEED, BudgetConfig, decide

TEMPLATE = Path(__file__).resolve().parents[3] / "templates" / "scripts" / "write-session-cost.sh.tmpl"


def _install(tmp_path: Path) -> tuple[Path, Path]:
    vault = tmp_path / "Scout"
    (vault / "scripts").mkdir(parents=True)
    script = vault / "scripts" / "write-session-cost.sh"
    text = TEMPLATE.read_text(encoding="utf-8").replace("{{SCOUT_DIR}}", str(vault))
    script.write_text(text.replace("{{INSTANCE_NAME}}", "Scout"), encoding="utf-8")
    script.chmod(0o755)
    return script, vault / ".scout-logs" / "usage-tracker.jsonl"


def _runner_row(script: Path, tracker: Path, runtime: str | None, exit_code: str = "3") -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("SCOUT_AGENT_RUNTIME", "CLAUDE_CODE_SESSION_ID")}
    if runtime is not None:
        env["SCOUT_AGENT_RUNTIME"] = runtime
    done = subprocess.run(
        [str(script), "agy-evening", "25", "0", exit_code, "runner"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    row: dict = json.loads(tracker.read_text(encoding="utf-8").splitlines()[-1])
    return row


def test_a_failed_agy_runs_fallback_row_backs_off_only_agy(tmp_path: Path) -> None:
    script, tracker = _install(tmp_path)
    row = _runner_row(script, tracker, "antigravity")
    assert row["agent_runtime"] == "antigravity" and row["exit_code"] == 3 and row["source"] == "runner"
    now = datetime.strptime(row["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    assert decide(tracker, BudgetConfig(), now=now, runtime="antigravity").exit_code == EXIT_BACKOFF
    assert decide(tracker, BudgetConfig(), now=now, runtime="claude-code").exit_code == EXIT_PROCEED


@pytest.mark.parametrize("runtime", [None, "", "claude-code", 'x","budget_spent":99', "Agy"])
def test_claude_codes_row_and_unsafe_names_carry_no_runtime(tmp_path: Path, runtime: str | None) -> None:
    script, tracker = _install(tmp_path)
    row = _runner_row(script, tracker, runtime)
    assert "agent_runtime" not in row and row["budget_spent"] == 0
