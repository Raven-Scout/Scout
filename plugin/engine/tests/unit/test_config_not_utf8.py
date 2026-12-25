"""A scout-config.yaml with a byte that isn't valid UTF-8 (an editor that saved it as Latin-1) never stops a run.

Each reader on the way to a run (the budget gate, the heartbeat, the schedule tick, run start) still applies every
setting it can read, warns once, and never quotes the file. In each case the setting under test comes AFTER the bad
byte, so a reader that gave up at it, or fell back to the defaults, fails here.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import config, config_text, health, models, run_failure, run_start
from scout.cli import app
from scout.scripts import bootstrap_doctor, budget_check, budget_config
from scout.scripts import heartbeat as hb
from scout.scripts import schedule_tick as st
from scout.scripts.phase_assembly import render_template
from scout.triggers.sources import slack

TEMPLATES = Path(__file__).resolve().parents[3] / "templates"
NOW = datetime(2026, 5, 28, 14, 0, tzinfo=UTC)

BAD_BYTE = [
    pytest.param(b"# r\xe9sum\xe9 of settings\n", id="in-a-comment"),
    pytest.param(b"user:\n  name: Ren\xe9e\n", id="in-a-name"),
]
# A $10 day: a 5 h window of $2.08 that skips from $1.66. The default, $50, skips from $8.34.
LOW_BUDGET = b"budget:\n  daily_usd: 10\n  failure_backoff_minutes: 20\n"
WARNING = "isn't valid UTF-8"


@pytest.fixture(autouse=True)
def _nothing_warned_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_text, "_warned", set())
    config.clear_config_cache()


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _write(vault: Path, data: bytes) -> Path:
    path = vault / "scout-config.yaml"
    path.write_bytes(data)
    return path


def _spent(vault: Path, usd: float) -> None:
    row = {"ts": (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"), "budget_spent": usd}
    (vault / ".scout-logs" / "usage-tracker.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")


# ----- the budget gate --------------------------------------------------------


@pytest.mark.parametrize("bad", BAD_BYTE)
def test_the_budget_gate_applies_a_low_budget_below_the_bad_byte(vault: Path, bad: bytes) -> None:
    path = _write(vault, bad + LOW_BUDGET)
    cfg, source = budget_check.load_config_with_source(path)
    assert (cfg.daily_budget_usd, cfg.failure_backoff_min, source) == (10, 20, budget_check.SOURCE_VAULT)


@pytest.mark.parametrize("bad", BAD_BYTE)
@pytest.mark.parametrize(
    ("usd", "code"),
    [(0.5, budget_check.EXIT_PROCEED), (3.0, budget_check.EXIT_SKIP_OVER_BUDGET)],
    ids=["within-the-low-budget", "over-it-but-under-the-default"],
)
def test_the_budget_command_judges_by_the_low_budget_and_warns_once(
    vault: Path, bad: bytes, usd: float, code: int
) -> None:
    _write(vault, bad + LOW_BUDGET)
    _spent(vault, usd)
    # With a slot, the same process reads the file twice: the gate's scanner, then the YAML config.
    result = CliRunner().invoke(app, ["budget", "check", "--verbose", "--slot", "morning-briefing"])
    assert result.exit_code == code, result.output
    assert "daily: $10.00" in result.output
    assert result.output.count(WARNING) == 1


def test_a_damaged_budget_line_loses_only_itself(vault: Path) -> None:
    path = _write(vault, b"budget:\n  daily_usd: 1\xe90\n  window_hours: 8\n")
    cfg = budget_check.load_config(path)
    assert (cfg.daily_budget_usd, cfg.window_hours) == (budget_check.DEFAULT_DAILY_BUDGET_USD, 8)


# ----- the heartbeat ----------------------------------------------------------


@pytest.mark.parametrize("bad", BAD_BYTE)
def test_a_heartbeat_applies_its_settings_below_the_bad_byte_and_launches(
    vault: Path, bad: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(vault, bad + b"heartbeat:\n  min_gap_minutes: 7\n" + LOW_BUDGET)
    (vault / "run-dreaming.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (vault / "run-dreaming.sh").chmod(0o755)
    launched: list[Path] = []
    monkeypatch.setattr(hb, "scout_session_running", lambda: False)
    monkeypatch.setattr(hb, "vault_has_uncommitted_changes", lambda _vault: False)
    monkeypatch.setattr(hb, "launch_runner", lambda runner, **_k: launched.append(runner) or 1)
    # The real budget check, in this process instead of a scoutctl child.
    monkeypatch.setattr(hb, "run_budget_check", lambda _bin=None: budget_check.run(data_dir=vault))

    assert hb.load_config(vault / "scout-config.yaml").min_gap_minutes == 7
    assert hb.run(data_dir=vault, now=NOW) == hb.EXIT_LAUNCHED
    assert launched == [vault / "run-dreaming.sh"]


# ----- the schedule tick ------------------------------------------------------


@pytest.mark.parametrize("bad", BAD_BYTE)
def test_the_schedule_tick_applies_the_backoff_below_the_bad_byte(vault: Path, bad: bytes) -> None:
    _write(vault, bad + LOW_BUDGET)
    assert st._budget_backoff(vault) == timedelta(minutes=20)


@pytest.mark.parametrize("bad", BAD_BYTE)
def test_the_ticks_slack_trigger_still_knows_whose_mentions_to_look_for(vault: Path, bad: bytes) -> None:
    _write(vault, bad + b"connectors:\n  inputs:\n    user_slack_id: U0123456789\n")
    assert slack._user_id_from_config(vault) == "U0123456789"


# ----- run start --------------------------------------------------------------


@pytest.mark.parametrize("bad", BAD_BYTE)
def test_run_start_applies_the_settings_below_the_bad_byte(
    vault: Path, bad: bytes, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        vault,
        bad
        + LOW_BUDGET
        + b"timezone: Asia/Tokyo\nmodels:\n  default: haiku\n"
        + b"run_start:\n  hook_timeouts_s:\n    kb_pre_filter: 33\n",
    )
    assert config.load_config(vault)["budget"]["daily_usd"] == 10
    assert config.resolve_timezone(vault).key == "Asia/Tokyo"
    assert models.default_model(vault).model == "haiku"
    assert run_start.timeouts(vault)["kb_pre_filter"] == 33
    assert config.user_value("timezone", vault) == "Asia/Tokyo"
    assert config.config_load_problem(vault) is None
    assert capsys.readouterr().err.count(WARNING) == 1


def _utf8_locale() -> str:
    """A UTF-8 locale this machine has: macOS's awk and sed only fail on a bad byte in one."""
    names = subprocess.run(["locale", "-a"], capture_output=True, text=True, check=True).stdout.split()
    return next(n for n in ("en_US.UTF-8", "C.UTF-8", "C.utf8", "en_US.utf8") if n in names)


@pytest.mark.parametrize(
    "text",
    [
        pytest.param(b"# r\xe9sum\xe9\ntimezone: Asia/Tokyo\n", id="in-a-comment"),
        pytest.param(b"user:\n  name: Ren\xe9e\n  timezone: Asia/Tokyo\n", id="in-a-name"),
        pytest.param(b"timezone: Asia/Tokyo  # caf\xe9\n", id="after-the-zone"),
        pytest.param("user:\n  name: Renée\n  timezone: Asia/Tokyo  # 東京\n".encode(), id="valid"),
    ],
)
def test_the_runners_zone_script_reads_the_zone(vault: Path, text: bytes) -> None:
    script = vault / "scout-tz.sh"
    shutil.copy(TEMPLATES / "scripts" / "scout-tz.sh.tmpl", script)
    env = {**os.environ, "SCOUT_CONFIG": str(_write(vault, text)), "LC_ALL": _utf8_locale()}
    env.pop("SCOUT_USER_TIMEZONE", None)
    result = subprocess.run(["bash", str(script)], capture_output=True, env=env, check=False)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"Asia/Tokyo\n", b"")


# ----- the warning ------------------------------------------------------------


def test_the_warning_says_what_happened_and_never_quotes_the_file(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(vault, b"user:\n  name: Ren\xe9e Example\n" + LOW_BUDGET)
    for _ in range(3):
        config_text.read_config_text(path)
    (line,) = capsys.readouterr().err.splitlines()
    assert "scout-config.yaml" in line and WARNING in line
    assert "Example" not in line and "Ren" not in line and str(vault) not in line


def test_the_warning_in_a_run_log_is_not_taken_for_a_rate_limit(
    vault: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The runner's own detector, on a log that holds the warning: a match would make later runs back off."""
    detect = vault / "rate-limit-detect.sh"
    source = (TEMPLATES / "scripts" / "rate-limit-detect.sh.tmpl").read_text(encoding="utf-8")
    detect.write_text(
        render_template(source, {"SCOUT_DIR": str(vault), "SCOUTCTL_BIN": str(vault / "none")}), encoding="utf-8"
    )
    config_text.read_config_text(_write(vault, b"# \xe9\n"))
    warning = capsys.readouterr().err
    assert WARNING in warning

    def detected(text: str) -> int:
        log = vault / "run.log"
        log.write_text(text, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in ("SCOUT_AGENT_RUNTIME", "SCOUTCTL_BIN")}
        env["PATH"] = "/usr/bin:/bin"  # no engine on it: the script's own pattern decides
        return subprocess.run(["bash", str(detect), str(log)], env=env, check=False).returncode

    assert detected(warning) == 1
    assert detected(warning + "You have hit your usage limit\n") == 0  # the detector does work here

    # The engine's rules, which the script asks first and the retry wrapper uses.
    assert run_failure.judge([warning.strip(), "something broke"], 1).failure_class != "rate_limited"
    assert run_failure.judge([warning.strip(), "You have hit your usage limit"], 1).failure_class == "rate_limited"


def test_a_valid_file_reads_exactly_as_before_and_says_nothing(vault: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = "user:\n  name: Renée \ufffd 東京\n"  # U+FFFD itself is valid UTF-8
    path = _write(vault, text.encode())
    assert config_text.read_config_text(path) == path.read_text(encoding="utf-8") == text
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("above", [b"# caf\xe9\n", b"user:\n  name: Ren\xe9e\n"], ids=["comment", "name"])
def test_a_budget_written_on_one_line_applies_below_a_bad_byte(vault: Path, above: bytes) -> None:
    path = _write(vault, above + b"budget: {daily_usd: 5, window_hours: 2}\n")
    cfg = budget_check.load_config(path)
    assert (cfg.daily_budget_usd, cfg.window_hours) == (5.0, 2)


# ----- what the owner is told, and what may write the file --------------------


def test_health_and_the_doctor_still_report_the_file(vault: Path) -> None:
    """The privacy settings need the whole file, so commits stay refused, and the owner still hears of it."""
    _write(vault, b"# caf\xe9\nplugin:\n  version_at_last_setup: 1.0.0\n  version_at_last_update: 1.0.0\n")
    (finding,) = health.config_findings(vault)
    assert (finding.id, finding.severity) == ("config.unreadable", "red")
    assert "commits, sync and sharing are refused" in finding.summary
    assert len(bootstrap_doctor._check_privacy_config(vault=vault)) == 1
    report = bootstrap_doctor.run_doctor(vault=vault)
    assert not [e for e in report.errors if "scout-config.yaml" in e]


def test_budget_set_refuses_to_rewrite_a_file_it_cannot_read_whole(vault: Path) -> None:
    data = b"# caf\xe9\n" + LOW_BUDGET
    path = _write(vault, data)
    with pytest.raises(budget_config.BudgetWriteError, match="UTF-8"):
        budget_config.write_budget({"daily_budget_usd": 5.0}, data_dir=vault)
    assert path.read_bytes() == data


def test_budget_show_reads_past_a_bad_byte_in_either_file(vault: Path) -> None:
    _write(vault, b"# caf\xe9\n" + LOW_BUDGET)
    (vault / ".scout-config.yaml").write_bytes(b"# caf\xe9\ndaily_usd: 3\n")
    assert budget_config.show_payload(vault)["daily_usd"] == 10
    assert "read by nothing" in (budget_config.warn_if_legacy_dotfile(vault) or "")
