"""Bad settings never make a failed run look rate-limited (#943 review).

Five setting names hold words ``rate-limit-detect.sh`` looks for in a failed run's log (``rate_limit_window_hours``,
``thresholds.rate_limit_warn_pct``, ``planning.capacity_pct``, ...). The readers a run calls on its way to the
session read the config through ``scout.typed_config``; none of them may print a problem with those names, or
an ordinary failure records a ``rate_limit`` row and the budget gate backs off for two hours.

End to end: the run path's readers run in their own process against a vault whose file gets every such name
wrong, everything they print goes into the run log with an ordinary failure after it, and the real
``rate-limit-detect.sh --write-tracker`` reads that log.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

from scout.scripts.phase_assembly import render_template

SCRIPTS = Path(__file__).resolve().parents[3] / "templates" / "scripts"

BAD_SETTINGS = """\
plan:
  rate_limit_window_hours: five
rate_limit_window_hours: five
thresholds:
  rate_limit_warn_pct: 80%
  rate_limit_block_pct: lots
planning:
  capacity_pct: 65%
run_start:
  hook_timeouts_s:
    kb_pre_filter: 0
budget:
  per_runtime: [not, a, mapping]
"""

# What a run calls before its session that reads scout-config.yaml through scout.typed_config.
READERS = textwrap.dedent(
    """\
    import sys
    from pathlib import Path
    from scout import run_start, typed_config
    from scout.agent_runtimes import limits

    vault = Path(sys.argv[1])
    run_start.timeouts(vault)
    limits._block(vault, "claude-code")
    typed_config.load(vault)
    """
)


def _install_detect(vault: Path) -> Path:
    values = {"SCOUT_DIR": str(vault), "SCOUTCTL_BIN": str(vault / "bin" / "scoutctl")}
    text = render_template((SCRIPTS / "rate-limit-detect.sh.tmpl").read_text(encoding="utf-8"), values)
    path = vault / "scripts" / "rate-limit-detect.sh"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_a_failed_run_with_bad_settings_is_not_a_rate_limit(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    (vault / ".scout-logs").mkdir(parents=True)
    (vault / "scout-config.yaml").write_text(BAD_SETTINGS, encoding="utf-8")

    readers = subprocess.run(
        [sys.executable, "-c", READERS, str(vault)], capture_output=True, text=True, check=True, timeout=60
    )
    output = readers.stdout + readers.stderr
    assert "kb_pre_filter" in output  # run_start still names its own bad budget, as on main
    for name in ("rate_limit", "capacity"):
        assert name not in output, output

    log = vault / ".scout-logs" / "scout-2026-01-05_08-00.log"
    log.write_text(output + "something broke\n", encoding="utf-8")
    detect = _install_detect(vault)
    env = {k: v for k, v in os.environ.items() if k != "SCOUT_AGENT_RUNTIME"}  # Claude Code's patterns
    result = subprocess.run(
        [str(detect), str(log), "--write-tracker"], capture_output=True, text=True, check=False, timeout=60, env=env
    )

    assert result.returncode == 1, result.stdout + result.stderr
    tracker = vault / ".scout-logs" / "usage-tracker.jsonl"
    assert not tracker.exists() or "rate_limit" not in tracker.read_text(encoding="utf-8")

    # The retry wrapper's judge reads the same lines: an ordinary failure, not a rate limit.
    from scout import run_failure

    verdict = run_failure.judge(log.read_text(encoding="utf-8").splitlines(), 1)
    assert verdict.failure_class != "rate_limited", verdict


def test_the_doctor_names_those_settings(tmp_path: Path) -> None:
    """Where the problems do show: the doctor."""
    from scout.scripts.bootstrap_doctor import _check_config_settings

    (tmp_path / "scout-config.yaml").write_text(BAD_SETTINGS, encoding="utf-8")
    warnings = _check_config_settings(vault=tmp_path)
    for key in ("thresholds.rate_limit_warn_pct", "planning.capacity_pct", "budget.per_runtime"):
        assert any(w.startswith(f"scout-config.yaml: {key}: ") for w in warnings), (key, warnings)


def test_the_doctor_leaves_the_heartbeats_keys_to_its_own_check(tmp_path: Path) -> None:
    from scout.scripts.bootstrap_doctor import _check_config_settings, run_doctor

    (tmp_path / "scout-config.yaml").write_text(
        "heartbeat:\n  min_gap: 5\n  dreaming_signal_hours: 0\nmin_gap_minutes: x\nlogs:\n  max_mb: 9\n",
        encoding="utf-8",
    )
    assert _check_config_settings(vault=tmp_path) == [
        "scout-config.yaml: logs.max_mb: want a whole number from 1 to 7, got a number outside that range; "
        "its reader applies its own fallback"
    ]
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert sum("heartbeat.min_gap" in w for w in report.warnings) == 1  # the heartbeat's check, once
    assert any(w.startswith("scout-config.yaml: logs.max_mb: ") for w in report.warnings)
