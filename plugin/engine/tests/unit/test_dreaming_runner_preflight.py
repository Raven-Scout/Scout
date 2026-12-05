"""The dreaming runner runs the vault's preflight before the session (review of #840, Jordan).

The run gate can't judge a script as big as a vault's ``scripts/dreaming-preflight.sh`` inside a
hook, so the runner runs it first, outside the gate, and writes its output and exit status to
``.scout-cache/dreaming-preflight.out``, which the session reads instead. A failure or timeout is
recorded there and never blocks the run.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = REPO_ROOT / "templates" / "run-dreaming.sh.tmpl"
CLAUDE_LAUNCH = '"$SCOUT_DIR/scripts/claude-with-retry.sh"'
BLOCK_START = "# The vault's own dreaming preflight"
BLOCK_END = "# The session's --name."


def _text() -> str:
    return TEMPLATE.read_text(encoding="utf-8")


def test_the_preflight_runs_before_claude_and_after_every_skip() -> None:
    text = _text()
    preflight = text.index('bash "$DREAMING_PREFLIGHT"')
    assert preflight < text.index(CLAUDE_LAUNCH)
    # A run that's skipped (budget, runtime, model) never pays for the preflight.
    last_skip = max(text.rindex("scout_record_skip skipped_budget"), text.rindex("scout_record_skip skipped_runtime"))
    assert last_skip < preflight


def _block() -> str:
    text = _text()
    return text[text.index(BLOCK_START) : text.index(BLOCK_END)]


def _run(vault: Path, preflight: str | None, timeout: str = "30") -> Path:
    if preflight is not None:
        (vault / "scripts").mkdir(parents=True, exist_ok=True)
        (vault / "scripts" / "dreaming-preflight.sh").write_text(preflight, encoding="utf-8")
    log = vault / "run.log"
    script = "set -euo pipefail\n" + _block() + 'echo "after the preflight" >> "$LOG_FILE"\n'
    env = {
        "PATH": os.environ["PATH"],
        "SCOUT_DIR": str(vault),
        "LOG_FILE": str(log),
        "SCOUT_DREAMING_PREFLIGHT_TIMEOUT": timeout,
    }
    done = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "after the preflight" in log.read_text(encoding="utf-8")
    return vault / ".scout-cache" / "dreaming-preflight.out"


def test_the_output_and_status_land_in_the_cache_file(tmp_path: Path) -> None:
    out = _run(tmp_path, 'echo "preflight ok in $PWD"\n')
    body = out.read_text(encoding="utf-8")
    assert f"preflight ok in {tmp_path}" in body
    assert body.rstrip().endswith("# exit status: 0")


@pytest.mark.parametrize(
    ("script", "timeout", "status"),
    [
        ("echo partial; exit 3\n", "30", "3"),
        ("echo started; sleep 20\n", "1", "142"),  # killed by its alarm (128 + SIGALRM)
    ],
)
def test_a_failure_or_timeout_is_recorded_and_never_blocks(
    tmp_path: Path, script: str, timeout: str, status: str
) -> None:
    body = _run(tmp_path, script, timeout).read_text(encoding="utf-8")
    assert body.rstrip().endswith(f"# exit status: {status}")
    assert "started" in body or "partial" in body


def test_no_preflight_leaves_no_stale_file(tmp_path: Path) -> None:
    stale = tmp_path / ".scout-cache" / "dreaming-preflight.out"
    stale.parent.mkdir()
    stale.write_text("yesterday's\n", encoding="utf-8")
    assert not _run(tmp_path, None).exists()
