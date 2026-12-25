"""CLI smoke tests for `scoutctl schedule {list,show,validate,init,reload,list-upcoming}`."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.schedule import load_default_schedule

runner = CliRunner()


def test_schedule_list_shows_all_default_slots():
    result = runner.invoke(app, ["schedule", "list"])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert "morning-briefing" in result.stdout
    assert "morning-consolidation" in result.stdout
    assert "dreaming-evening" in result.stdout
    assert "research" in result.stdout


def test_schedule_list_json_emits_full_slot_records():
    """Plan 6's ScheduleEditService consumes this exact JSON shape to populate
    the in-app editor. Each record must have all 11 Slot fields, sorted by
    slot_key alphabetically.
    """
    result = runner.invoke(app, ["schedule", "list", "--json"])
    assert result.exit_code == 0, result.stdout + result.stderr

    data = json.loads(result.stdout)
    assert isinstance(data, list)
    assert len(data) == 10  # default schedule.yaml ships 10 slots

    # Sorted alphabetically by slot_key.
    keys = [s["key"] for s in data]
    assert keys == sorted(keys)

    # morning-briefing field-shape spot-check (all 11 fields present).
    morning = next(s for s in data if s["key"] == "morning-briefing")
    assert morning["type"] == "briefing"
    assert morning["runner"] == "run-scout.sh"
    assert morning["fires_at_local"] == "08:00"
    assert morning["weekdays"] == ["Mon", "Tue", "Wed", "Thu", "Fri"]
    assert morning["missed_window_hours"] == 4
    assert morning["on_miss"] == "fire"
    assert morning["cooldown_minutes"] == 60
    assert morning["budget_usd"] is None
    assert morning["tz"] is None
    assert morning["runtime"] == "local"
    # Unset agent runtime is emitted as an explicit null so the key is always
    # present. The app decodes null and absent the same way (inherit the
    # default); it does not use the difference to detect an older engine.
    assert "agent_runtime" in morning
    assert morning["agent_runtime"] is None


_SCHEDULE_WITH_AGENT_RUNTIME = """\
schema_version: 1
slots:
  pinned-briefing:
    type: briefing
    runner: run-scout.sh
    fires_at_local: "08:00"
    weekdays: [Mon, Tue, Wed, Thu, Fri]
    missed_window_hours: 4
    on_miss: fire
    cooldown_minutes: 60
    runtime: local
    agent_runtime: claude-code
  plain-consolidation:
    type: consolidation
    runner: run-scout.sh
    fires_at_local: "13:00"
    weekdays: [Mon, Tue, Wed, Thu, Fri]
    missed_window_hours: 4
    on_miss: fire
    cooldown_minutes: 60
    runtime: local
"""


@pytest.fixture
def vault_with_agent_runtime(tmp_path, monkeypatch):
    state = tmp_path / ".scout-state"
    state.mkdir()
    (state / "schedule.yaml").write_text(_SCHEDULE_WITH_AGENT_RUNTIME)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    return tmp_path


def test_schedule_list_json_carries_agent_runtime(vault_with_agent_runtime):
    """The app rewrites schedule.yaml from this JSON (C2): a field missing here is
    dropped from every slot on the next in-app save."""
    result = runner.invoke(app, ["schedule", "list", "--json"])
    assert result.exit_code == 0, result.stdout + result.stderr
    by_key = {s["key"]: s for s in json.loads(result.stdout)}
    assert by_key["pinned-briefing"]["agent_runtime"] == "claude-code"
    assert by_key["plain-consolidation"]["agent_runtime"] is None


def test_schedule_show_carries_agent_runtime(vault_with_agent_runtime):
    result = runner.invoke(app, ["schedule", "show", "pinned-briefing"])
    assert result.exit_code == 0, result.stdout + result.stderr
    record = json.loads(result.stdout)
    assert record["agent_runtime"] == "claude-code"
    assert record["runtime"] == "local"


def test_schedule_list_default_emits_tab_separated():
    """Backward compat: --no-json (default) preserves the original
    tab-separated output for existing terminal users."""
    result = runner.invoke(app, ["schedule", "list"])
    assert result.exit_code == 0
    # Tab-separated, not JSON — first non-empty line should NOT start with `[`.
    first_line = next((line for line in result.stdout.splitlines() if line.strip()), "")
    assert not first_line.startswith("[")
    assert "\t" in first_line


def test_schedule_show_single_slot_returns_full_record():
    result = runner.invoke(app, ["schedule", "show", "morning-briefing"])
    assert result.exit_code == 0, result.stdout + result.stderr
    record = json.loads(result.stdout)
    assert record["key"] == "morning-briefing"
    assert record["type"] == "briefing"
    assert record["fires_at_local"] == "08:00"
    assert record["on_miss"] == "fire"


def test_schedule_show_unknown_slot_exits_nonzero():
    result = runner.invoke(app, ["schedule", "show", "no-such-slot"])
    assert result.exit_code != 0
    assert "no-such-slot" in (result.stdout + result.stderr)
    for key in load_default_schedule():
        assert key in (result.stdout + result.stderr)


def test_schedule_show_without_a_name_lists_the_slots():
    result = runner.invoke(app, ["schedule", "show"])
    assert result.exit_code == 2
    output = result.stdout + result.stderr
    assert "Missing argument" not in output
    for key in load_default_schedule():
        assert key in output


def test_schedule_validate_returns_zero_on_default():
    result = runner.invoke(app, ["schedule", "validate"])
    assert result.exit_code == 0, result.stdout + result.stderr


def test_schedule_init_writes_vault_yaml(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    result = runner.invoke(app, ["schedule", "init"])
    assert result.exit_code == 0, result.stdout + result.stderr
    written = tmp_path / ".scout-state" / "schedule.yaml"
    assert written.exists()
    assert "morning-briefing" in written.read_text()


def test_schedule_init_refuses_to_overwrite_existing_without_force(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    target = tmp_path / ".scout-state" / "schedule.yaml"
    target.parent.mkdir(parents=True)
    target.write_text("# existing user content\n")
    result = runner.invoke(app, ["schedule", "init"])
    assert result.exit_code != 0
    assert "exists" in (result.stdout + result.stderr).lower()
    # Existing content preserved.
    assert target.read_text() == "# existing user content\n"


def test_schedule_init_force_overwrites_existing(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    target = tmp_path / ".scout-state" / "schedule.yaml"
    target.parent.mkdir(parents=True)
    target.write_text("# old content\n")
    result = runner.invoke(app, ["schedule", "init", "--force"])
    assert result.exit_code == 0
    assert "morning-briefing" in target.read_text()


def test_schedule_reload_succeeds():
    result = runner.invoke(app, ["schedule", "reload"])
    assert result.exit_code == 0
    assert "reloaded" in result.stdout.lower()


# ---------------------------------------------------------------------------
# list-upcoming tests
# ---------------------------------------------------------------------------


def test_list_upcoming_exits_zero():
    result = runner.invoke(app, ["schedule", "list-upcoming"])
    assert result.exit_code == 0, result.stdout + (result.stderr or "")


def test_list_upcoming_json_is_array():
    result = runner.invoke(app, ["schedule", "list-upcoming", "--json"])
    assert result.exit_code == 0, result.stdout
    records = json.loads(result.stdout)
    assert isinstance(records, list)


def test_list_upcoming_json_has_required_fields():
    result = runner.invoke(app, ["schedule", "list-upcoming", "--json"])
    assert result.exit_code == 0
    records = json.loads(result.stdout)
    # With a 24h window there should be at least some slots (defaults fire daily)
    # We just need at least one to validate shape; but if zero, still assert schema.
    for rec in records:
        assert "slot_key" in rec
        assert "slot_type" in rec
        assert "scheduled_at_local" in rec
        assert "scheduled_at_utc" in rec


def test_list_upcoming_json_slot_type_values_are_valid():
    result = runner.invoke(app, ["schedule", "list-upcoming", "--json"])
    assert result.exit_code == 0
    records = json.loads(result.stdout)
    valid_types = {"briefing", "consolidation", "dreaming", "research", "manual"}
    for rec in records:
        assert rec["slot_type"] in valid_types


def test_list_upcoming_json_sorted_alphabetically_by_slot_key():
    result = runner.invoke(app, ["schedule", "list-upcoming", "--json"])
    assert result.exit_code == 0
    records = json.loads(result.stdout)
    keys = [r["slot_key"] for r in records]
    assert keys == sorted(keys), f"Expected alphabetical order, got: {keys}"


def test_list_upcoming_window_zero_returns_empty_array():
    """A zero-hour window should return no upcoming slots."""
    result = runner.invoke(app, ["schedule", "list-upcoming", "--window", "0"])
    assert result.exit_code == 0
    records = json.loads(result.stdout)
    assert records == []


def test_list_upcoming_large_window_returns_all_slots():
    """With a 200h window (~8 days), all 10 default slots should appear."""
    result = runner.invoke(app, ["schedule", "list-upcoming", "--window", "200"])
    assert result.exit_code == 0
    records = json.loads(result.stdout)
    keys = {r["slot_key"] for r in records}
    expected_keys = {
        "morning-briefing",
        "weekend-briefing",
        "morning-consolidation",
        "midday-consolidation",
        "afternoon-consolidation",
        "evening-consolidation",
        "dreaming-evening",
        "dreaming-nightly",
        "dreaming-weekend-morning",
        "research",
    }
    assert keys == expected_keys


def test_list_upcoming_no_json_emits_tab_separated_lines():
    """--no-json should emit tab-separated lines (not JSON)."""
    result = runner.invoke(app, ["schedule", "list-upcoming", "--window", "200", "--no-json"])
    assert result.exit_code == 0
    # Should NOT be parseable as JSON array
    output = result.stdout.strip()
    if output:
        # At least one line; each should have tab separators
        first_line = output.splitlines()[0]
        parts = first_line.split("\t")
        assert len(parts) == 3, f"Expected 3 tab-separated fields, got: {parts}"
        slot_key, slot_type, scheduled_at_local = parts
        assert slot_key  # non-empty
        assert slot_type in {"briefing", "consolidation", "dreaming", "research", "manual"}
        # scheduled_at_local should look like an ISO datetime
        assert "T" in scheduled_at_local or ":" in scheduled_at_local


# ---------------------------------------------------------------------------
# validate --target tests (Plan 6 Task 3)
# ---------------------------------------------------------------------------


def test_schedule_validate_target_flag_passes_for_valid_yaml(tmp_path):
    """The --target flag points validate at an arbitrary path so the Schedules
    tab editor can validate a candidate before committing via atomic-rename."""
    target = tmp_path / "candidate.yaml"
    target.write_text(
        "schema_version: 1\n"
        "slots:\n"
        "  morning-briefing:\n"
        "    type: briefing\n"
        "    runner: run-scout.sh\n"
        "    fires_at_local: '08:00'\n"
        "    weekdays: [Mon, Tue, Wed, Thu, Fri]\n"
        "    missed_window_hours: 4\n"
        "    on_miss: fire\n"
        "    cooldown_minutes: 60\n"
    )
    runner = CliRunner()
    result = runner.invoke(app, ["schedule", "validate", "--target", str(target)])
    assert result.exit_code == 0
    assert "schedule OK" in result.output


def test_schedule_validate_target_flag_fails_for_invalid_yaml(tmp_path):
    target = tmp_path / "broken.yaml"
    target.write_text("schema_version: 99\nslots: {}\n")
    runner = CliRunner()
    result = runner.invoke(app, ["schedule", "validate", "--target", str(target)])
    assert result.exit_code == 1
    # ConfigError message is surfaced — both stdout and stderr captures may have it.
    combined = (result.stderr or "") + (result.output or "")
    assert "schema_version" in combined


def test_schedule_validate_target_flag_fails_for_missing_file(tmp_path):
    missing = tmp_path / "does-not-exist.yaml"
    runner = CliRunner()
    result = runner.invoke(app, ["schedule", "validate", "--target", str(missing)])
    assert result.exit_code == 1


def test_schedule_validate_no_flag_keeps_default_behavior(tmp_path, monkeypatch):
    """Without --target, validate reads from the vault path (or engine defaults).
    Backward-compat with pre-Plan-6 callers."""
    # Point the vault at an empty tmp_path so the defaults fallback kicks in.
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    runner = CliRunner()
    result = runner.invoke(app, ["schedule", "validate"])
    assert result.exit_code == 0
    assert "schedule OK" in result.output


def test_schedule_install_plist_passes_scout_data_dir_as_vault(tmp_path, monkeypatch):
    """`schedule install-plist` must point the plist at SCOUT_DATA_DIR, not the
    hardcoded ~/Scout, so a vault installed elsewhere still gets scheduled
    runs pointed at the right place (E6)."""
    from scout import paths as _paths

    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    calls: dict = {}

    def fake_install_plist(**kwargs):
        calls.update(kwargs)
        return tmp_path / "com.scout.schedule-tick.plist"

    monkeypatch.setattr("scout.scripts.install_schedule_plist.install_plist", fake_install_plist)

    result = runner.invoke(app, ["schedule", "install-plist", "--no-bootstrap"])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert calls["vault"] == _paths.data_dir()


def test_schedule_install_heartbeat_plist_passes_scout_data_dir_as_vault(tmp_path, monkeypatch):
    """`schedule install-heartbeat-plist` must point the plist at SCOUT_DATA_DIR (E6)."""
    from scout import paths as _paths

    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    calls: dict = {}

    def fake_install_plist(**kwargs):
        calls.update(kwargs)
        return tmp_path / "com.scout.heartbeat.plist"

    monkeypatch.setattr("scout.scripts.install_heartbeat_plist.install_plist", fake_install_plist)

    result = runner.invoke(app, ["schedule", "install-heartbeat-plist", "--no-bootstrap"])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert calls["vault"] == _paths.data_dir()


def test_schedule_install_all_passes_scout_data_dir_as_vault(tmp_path, monkeypatch):
    """`schedule install-all` (macOS branch) must forward SCOUT_DATA_DIR as
    vault to both the schedule-tick and heartbeat installers (E6)."""
    import platform as _platform

    from scout import paths as _paths

    if _platform.system() != "Darwin":
        pytest.skip("install-all's launchd branch only runs on macOS")

    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    calls: dict[str, dict] = {}

    def fake_install_st(**kwargs):
        calls["st"] = kwargs
        return tmp_path / "com.scout.schedule-tick.plist"

    def fake_install_hb(**kwargs):
        calls["hb"] = kwargs
        return tmp_path / "com.scout.heartbeat.plist"

    monkeypatch.setattr("scout.scripts.install_schedule_plist.install_plist", fake_install_st)
    monkeypatch.setattr("scout.scripts.install_heartbeat_plist.install_plist", fake_install_hb)

    result = runner.invoke(app, ["schedule", "install-all"])
    assert result.exit_code == 0, result.stdout + result.stderr
    assert calls["st"]["vault"] == _paths.data_dir()
    assert calls["hb"]["vault"] == _paths.data_dir()
