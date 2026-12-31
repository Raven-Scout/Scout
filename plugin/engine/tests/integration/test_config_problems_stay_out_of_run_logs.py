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

import pytest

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
agent_sessions:
  rate_limit: 5
  pr_fetch_cap: lots
lab:
  rate_limit: 5
  max_open_proposals: ten
"""

# What a run calls before its session that reads scout-config.yaml through scout.typed_config.
READERS = textwrap.dedent(
    """\
    import sys
    from pathlib import Path
    from scout import run_start, typed_config
    from scout.agent_runtimes import limits
    from scout.lab import ops
    from scout.sessions import settings

    vault = Path(sys.argv[1])
    run_start.timeouts(vault)
    limits._block(vault, "claude-code")
    settings.load_settings(vault)
    ops.max_open_proposals(vault)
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
    assert "pr_fetch_cap" in output and "max_open_proposals" in output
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


def _detects_a_rate_limit(vault: Path, output: str) -> bool:
    log = vault / ".scout-logs" / "scout-2026-01-05_09-00.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(output + "something broke\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "SCOUT_AGENT_RUNTIME"}
    detect = _install_detect(vault)
    result = subprocess.run([str(detect), str(log)], capture_output=True, text=True, check=False, timeout=60, env=env)
    return result.returncode == 0


def test_a_key_name_under_run_start_never_reaches_the_run_log(tmp_path: Path) -> None:
    """C: run_start names its four hooks and nothing else; `run_start.rate_limit: 5` once recorded a rate limit."""
    vault = tmp_path / "Scout"
    vault.mkdir()
    (vault / "scout-config.yaml").write_text(
        'run_start:\n  rate_limit: 5\n  hook_timeouts_s:\n    "429": 5\n    capacity: 5\n    kb_pre_filter: 0\n',
        encoding="utf-8",
    )
    code = "import sys; from pathlib import Path; from scout import run_start; run_start.timeouts(Path(sys.argv[1]))"
    out = subprocess.run([sys.executable, "-c", code, str(vault)], capture_output=True, text=True, check=True)
    output = out.stdout + out.stderr
    assert not _detects_a_rate_limit(vault, output), output
    assert "run_start.hook_timeouts_s.kb_pre_filter: want a whole number" in output  # a known hook is named
    assert output.count("an unknown key under run_start; ignored") == 3


def test_the_doctor_names_those_settings(tmp_path: Path) -> None:
    """Where the problems do show: the doctor. A bad value of a key read through load() is a warning; the rest
    are notes."""
    from scout.scripts.bootstrap_doctor import _check_config_settings

    (tmp_path / "scout-config.yaml").write_text(BAD_SETTINGS, encoding="utf-8")
    warnings, notes = _check_config_settings(vault=tmp_path)
    assert {w.split(": ")[1] for w in warnings} == {
        "run_start.hook_timeouts_s.kb_pre_filter",
        "budget.per_runtime",
        "agent_sessions.pr_fetch_cap",
        "lab.max_open_proposals",
    }
    for key in ("thresholds.rate_limit_warn_pct", "planning.capacity_pct"):
        assert any(n.startswith(f"scout-config.yaml: {key}: ") for n in notes), (key, notes)


def test_a_healthy_vault_stays_green_with_a_leftover_key_or_a_value_its_reader_takes(tmp_path: Path) -> None:
    """B: an unknown key is a note, and `budget.daily_usd: "50"`, which the budget gate reads as 50, says nothing.
    Neither changes the doctor's status or exit code."""
    from scout.scripts.bootstrap_doctor import run_doctor

    base, extra = tmp_path / "base", tmp_path / "extra"
    for vault in (base, extra):
        vault.mkdir()
    (base / "scout-config.yaml").write_text("budget:\n  window_hours: 5\n", encoding="utf-8")
    (extra / "scout-config.yaml").write_text(
        'budget:\n  window_hours: 5\n  daily_usd: "50"\nleftover_from_an_old_version: 1\n', encoding="utf-8"
    )
    before = run_doctor(vault=base, check_jobs=False)
    after = run_doctor(vault=extra, check_jobs=False)
    assert after.severity == before.severity
    assert after.exit_code == before.exit_code
    assert not any("leftover_from_an_old_version" in w or "daily_usd" in w for w in after.warnings)
    assert "scout-config.yaml: leftover_from_an_old_version: unknown key; ignored" in after.notes
    assert not any("daily_usd" in n for n in after.notes)


def test_the_diagnostics_report_never_names_an_unknown_key(tmp_path: Path) -> None:
    """A: any name can be a key; the report meant for bug reports shows a placeholder. The doctor on the owner's
    own screen still names it."""
    from scout import diagnostics
    from scout.scripts.bootstrap_doctor import run_doctor

    (tmp_path / "scout-config.yaml").write_text(
        "Petra Neznama: 1\nclient-acme-merger:\n  x: 1\n4915112345678: 2\nbudget:\n  window_hours: 0\n",
        encoding="utf-8",
    )
    assert any("Petra Neznama" in n for n in run_doctor(vault=tmp_path, check_jobs=False).notes)
    for as_json in (True, False):
        text = diagnostics.main(tmp_path, as_json=as_json, check_jobs=False)
        for name in ("Petra", "Neznama", "acme", "merger", "4915112345678"):
            assert name not in text, (as_json, name)
    report = diagnostics.main(tmp_path, as_json=True, check_jobs=False)
    assert "scout-config.yaml: <a key>: unknown key; ignored" in report


def test_the_doctor_reports_each_problem_once(tmp_path: Path) -> None:
    """The heartbeat, the log cap and vault maintenance judge their own keys in their own checks."""
    from scout.scripts.bootstrap_doctor import _check_config_settings, run_doctor

    (tmp_path / "scout-config.yaml").write_text(
        "heartbeat:\n  min_gap: 5\n  dreaming_signal_hours: 0\nmin_gap_minutes: x\nlogs:\n  max_mb: 9\n"
        'vault_maintenance:\n  enabled: "false"\n  interval_days: 0\n',
        encoding="utf-8",
    )
    assert _check_config_settings(vault=tmp_path) == ([], [])
    report = run_doctor(vault=tmp_path, check_jobs=False)
    lines = [*report.warnings, *report.notes]
    for key in ("heartbeat.min_gap", "max_mb", "interval_days"):
        assert sum(key in line for line in lines) <= 1, (key, lines)


def test_a_broken_settings_check_never_breaks_the_doctor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts import bootstrap_doctor

    def boom(*, vault: Path) -> tuple[list[str], list[str]]:
        raise RuntimeError("x")

    monkeypatch.setattr(bootstrap_doctor, "_check_config_settings", boom)
    report = bootstrap_doctor.run_doctor(vault=tmp_path, check_jobs=False)
    assert "could not check scout-config.yaml's settings: RuntimeError" in report.notes
