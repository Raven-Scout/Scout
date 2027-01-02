"""Unit tests for engine/scout/scripts/bootstrap_doctor.py."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from scout import health
from scout.scripts.bootstrap_auto import doctor_dict
from scout.scripts.bootstrap_doctor import (
    DoctorReport,
    Severity,
    run_doctor,
)


def _populate_minimal_vault(vault: Path) -> None:
    """Create the file structure a healthy vault has after bootstrap."""
    (vault / ".scout-state").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    (vault / ".scout-state" / "schedule.yaml").write_text("schema_version: 1\nslots: {}\n")
    (vault / ".scout-state" / "last-assembled").mkdir()
    for name in ("SKILL", "DREAMING", "RESEARCH", "RESPOND"):
        (vault / f"{name}.md").write_text(f"# {name}\n")
        (vault / ".scout-state" / "last-assembled" / f"{name}.md").write_text(f"# {name}\n")
    (vault / "scout-config.yaml").write_text(
        "user:\n  name: Test\nplugin:\n  version_at_last_setup: '0.4.0'\n  version_at_last_update: '0.4.0'\n"
    )
    (vault / "scripts").mkdir()
    (vault / "scripts" / "heartbeat.sh").write_text("#!/bin/bash\necho ok\n")
    (vault / "knowledge-base").mkdir()
    (vault / "knowledge-base" / "ontology").mkdir()
    (vault / "knowledge-base" / "ontology" / "parser.py").write_text("# parser\n")
    (vault / "action-items").mkdir()
    (vault / "action-items" / "render.py").write_text("# render\n")
    (vault / "hooks").mkdir()
    (vault / "hooks" / "kb-pre-filter.sh").write_text("#!/bin/bash\n")


def test_healthy_vault_returns_green(tmp_path):
    _populate_minimal_vault(tmp_path)
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert isinstance(report, DoctorReport)
    assert report.severity is Severity.GREEN
    assert report.errors == []


def test_a_vault_with_no_git_repo_is_yellow_with_the_fix(tmp_path):
    """Setup goes on without git, so the health check has to say the folder keeps no history."""
    _populate_minimal_vault(tmp_path)
    shutil.rmtree(tmp_path / ".git")
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.YELLOW  # red would hold every self-update of such a vault
    assert report.errors == []
    [warning] = report.warnings
    assert "keeps no history" in warning
    assert "scoutctl bootstrap upgrade" in warning


def test_a_vault_that_is_a_git_worktree_keeps_a_history(tmp_path):
    _populate_minimal_vault(tmp_path)
    shutil.rmtree(tmp_path / ".git")
    (tmp_path / ".git").write_text("gitdir: /elsewhere/.git/worktrees/x\n")
    assert run_doctor(vault=tmp_path, check_jobs=False).severity is Severity.GREEN


def test_missing_schedule_yaml_is_red(tmp_path):
    _populate_minimal_vault(tmp_path)
    (tmp_path / ".scout-state" / "schedule.yaml").unlink()
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.RED
    assert any("schedule.yaml" in e for e in report.errors)


def test_sidecar_proposed_merge_is_yellow(tmp_path):
    _populate_minimal_vault(tmp_path)
    (tmp_path / "SKILL.md.proposed-merge").write_text("conflict markers here")
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.YELLOW
    assert any("proposed-merge" in w for w in report.warnings)


def test_a_pending_brain_sidecar_says_upgrades_skip_the_file(tmp_path):
    _populate_minimal_vault(tmp_path)
    (tmp_path / "DREAMING.md.proposed-merge").write_text("<<<<<<< ours\nA\n=======\nB\n>>>>>>> theirs\n")
    report = run_doctor(vault=tmp_path, check_jobs=False)
    (warning,) = [w for w in report.warnings if "DREAMING.md.proposed-merge" in w]
    assert "upgrades leave DREAMING.md as is" in warning
    assert "mv DREAMING.md.proposed-merge DREAMING.md" in warning
    assert "before re-running" not in warning, "a pending sidecar no longer blocks /scout-update"
    assert "scoutctl bootstrap resolve DREAMING.md" in warning


def test_a_marker_free_proposal_is_not_offered_as_an_mv(tmp_path):
    """A sidecar without markers is the plugin's whole version: moving it into
    place would replace the vault's brain, so the hint is review + resolve."""
    _populate_minimal_vault(tmp_path)
    (tmp_path / "SKILL.md.proposed-merge").write_text("# SKILL\nthe plugin's whole version\n")
    report = run_doctor(vault=tmp_path, check_jobs=False)
    (warning,) = [w for w in report.warnings if "SKILL.md.proposed-merge" in w]
    assert "scoutctl bootstrap resolve SKILL.md" in warning
    assert "`mv SKILL.md.proposed-merge SKILL.md` and remove" not in warning
    assert "replace" in warning and "plugin's version" in warning


def test_a_live_brain_with_conflict_markers_is_yellow(tmp_path):
    _populate_minimal_vault(tmp_path)
    (tmp_path / "RESEARCH.md").write_text("# RESEARCH\n<<<<<<< ours\nA\n=======\nB\n>>>>>>> theirs\n")
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.YELLOW
    (warning,) = [w for w in report.warnings if w.startswith("RESEARCH.md")]
    assert "conflict markers" in warning and "upgrades leave RESEARCH.md as is" in warning


def test_a_sidecar_removed_without_resolve_is_flagged(tmp_path):
    """The proposal is still on record but the sidecar is gone and live isn't
    the proposal: the next upgrade would merge or propose from the old base."""
    _populate_minimal_vault(tmp_path)
    proposed = tmp_path / ".scout-state" / "last-assembled" / "proposed"
    proposed.mkdir()
    (proposed / "SKILL.md").write_text("# SKILL\nthe plugin's proposal\n")
    report = run_doctor(vault=tmp_path, check_jobs=False)
    (warning,) = [w for w in report.warnings if "SKILL.md" in w]
    assert "scoutctl bootstrap resolve SKILL.md" in warning


def test_a_proposal_adopted_verbatim_is_not_flagged(tmp_path):
    _populate_minimal_vault(tmp_path)
    proposed = tmp_path / ".scout-state" / "last-assembled" / "proposed"
    proposed.mkdir()
    (proposed / "SKILL.md").write_text((tmp_path / "SKILL.md").read_text())
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.GREEN


def test_missing_version_stamp_is_red(tmp_path):
    _populate_minimal_vault(tmp_path)
    (tmp_path / "scout-config.yaml").write_text("user:\n  name: Test\n")
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.RED
    assert any("version_at_last" in e for e in report.errors)


def test_exit_code_matches_severity(tmp_path):
    _populate_minimal_vault(tmp_path)
    g = run_doctor(vault=tmp_path, check_jobs=False)
    assert g.exit_code == 0
    (tmp_path / "SKILL.md.proposed-merge").write_text("x")
    y = run_doctor(vault=tmp_path, check_jobs=False)
    assert y.exit_code == 1
    (tmp_path / ".scout-state" / "schedule.yaml").unlink()
    r = run_doctor(vault=tmp_path, check_jobs=False)
    assert r.exit_code == 2


# ---------------------------------------------------------------------------
# IMPORTANT 2 — missing-vault and vault-is-file paths
# ---------------------------------------------------------------------------


def test_missing_vault_is_red(tmp_path):
    """run_doctor against a non-existent vault returns RED with a clear error."""
    report = run_doctor(vault=tmp_path / "nonexistent", check_jobs=False)
    assert report.severity is Severity.RED
    assert any("vault directory missing" in e for e in report.errors)


def test_vault_is_file_is_red(tmp_path):
    """If the vault path is a regular file (not a directory), returns RED with a clear error."""
    vault_as_file = tmp_path / "vault.txt"
    vault_as_file.write_text("not a directory\n")
    report = run_doctor(vault=vault_as_file, check_jobs=False)
    assert report.severity is Severity.RED
    assert any("not a directory" in e for e in report.errors)


# ---------------------------------------------------------------------------
# IMPORTANT 3 — invalid schedule.yaml
# ---------------------------------------------------------------------------


def test_invalid_schedule_yaml_is_red(tmp_path):
    """Corrupt schedule.yaml triggers the YAML parse error path."""
    _populate_minimal_vault(tmp_path)
    (tmp_path / ".scout-state" / "schedule.yaml").write_text("key: :\n  bad: [\n")
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.RED
    assert any("schedule.yaml invalid" in e for e in report.errors)


def test_a_slot_the_scheduler_refuses_is_red(tmp_path):
    """The YAML parses, but the tick refuses the whole file over one slot, so no schedule starts."""
    _populate_minimal_vault(tmp_path)
    (tmp_path / ".scout-state" / "schedule.yaml").write_text(
        "schema_version: 1\nslots:\n  morning-briefing:\n    type: briefing\n    runner: run-scout.sh\n"
        "    fires_at_local: '08:00'\n    weekdays: [Monday]\n    missed_window_hours: 4\n    on_miss: fire\n"
        "    cooldown_minutes: 60\n"
    )
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.RED
    assert any("schedule.yaml invalid: slot morning-briefing: invalid weekday 'Monday'" in e for e in report.errors)


# ---------------------------------------------------------------------------
# Run health (D2): an expired login is a run-health finding, never an install error
# ---------------------------------------------------------------------------

_AUTH_LOG_TAIL = (
    "=== Scout run starting at Tue Jun 23 13:11:28 CEST 2026 ===\n"
    "Failed to authenticate. API Error: 401 Invalid authentication credentials\n"
    "=== Authentication failure (HTTP 401/403) — no retry (exit 1) ===\n"
)


def _expired_ledger(vault: Path) -> None:
    logs = vault / ".scout-logs"
    logs.mkdir(exist_ok=True)
    now = int(time.time())
    row = {
        "slot": "morning-briefing",
        "mode": "scout",
        "started_at": now - 600,
        "finished_at": now - 300,
        "duration_s": 300,
        "exit_code": 1,
        "failure_class": "oauth_expired",
        "log": "scout-1.log",
    }
    (logs / "run-outcomes.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")


def test_expired_login_is_green_install_red_run_health(tmp_path):
    _populate_minimal_vault(tmp_path)
    _expired_ledger(tmp_path)
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.GREEN
    assert report.exit_code == 0
    assert report.errors == []
    assert report.run_health is not None
    assert report.run_health.severity == "red"
    assert "auth.expired" in {f.id for f in report.run_health.findings}


def test_an_auth_failure_log_without_a_ledger_is_also_run_health_only(tmp_path):
    _populate_minimal_vault(tmp_path)
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    (logs / "scout-2026-06-23_13-11.log").write_text(_AUTH_LOG_TAIL)
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.GREEN
    assert report.run_health is not None
    assert "auth.expired" in {f.id for f in report.run_health.findings}


def test_a_clean_vault_has_green_run_health(tmp_path):
    _populate_minimal_vault(tmp_path)
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.run_health is not None
    assert report.run_health.severity == "green"


def test_doctor_json_carries_run_health(tmp_path):
    _populate_minimal_vault(tmp_path)
    _expired_ledger(tmp_path)
    payload = doctor_dict(run_doctor(vault=tmp_path, check_jobs=False))
    assert set(payload) == {
        "severity",
        "errors",
        "warnings",
        "notes",
        "run_health",
        "warning_groups",
        "warning_triage",
        "items",
    }
    assert payload["warning_groups"] == []
    assert payload["run_health"]["findings"][0]["id"] == "auth.expired"


def test_doctor_dict_run_health_is_null_for_a_stand_in_report():
    class _Stub:
        severity = Severity.GREEN

    assert doctor_dict(_Stub())["run_health"] is None


def test_missing_vault_has_null_run_health(tmp_path):
    report = run_doctor(vault=tmp_path / "nope", check_jobs=False)
    assert report.run_health is None
    assert doctor_dict(report)["run_health"] is None


def test_doctor_survives_an_evaluator_crash(tmp_path, monkeypatch):
    _populate_minimal_vault(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("kaput")

    monkeypatch.setattr(health, "evaluate", boom)
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.GREEN
    assert report.run_health is None
    assert any("run health could not be evaluated" in n for n in report.notes)


def test_run_health_rides_along_on_a_red_and_a_yellow_report(tmp_path):
    (tmp_path / "x").mkdir()
    red = run_doctor(vault=tmp_path, check_jobs=False)
    assert red.severity is Severity.RED and red.run_health is not None
    _populate_minimal_vault(tmp_path / "y")
    (tmp_path / "y" / ".scout-state" / "last-assembled" / "SKILL.md").unlink()
    yellow = run_doctor(vault=tmp_path / "y", check_jobs=False)
    assert yellow.severity is Severity.YELLOW and yellow.run_health is not None


# ---------------------------------------------------------------------------
# MINOR 4 — cat-1 file missing + empty
# ---------------------------------------------------------------------------


def test_missing_cat1_file_is_red(tmp_path):
    """A required cat-1 file missing → RED."""
    _populate_minimal_vault(tmp_path)
    (tmp_path / "scripts" / "heartbeat.sh").unlink()
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.RED
    assert any("cat-1 file missing" in e for e in report.errors)


def test_empty_cat1_file_is_red(tmp_path):
    """A cat-1 file present but zero-byte → RED."""
    _populate_minimal_vault(tmp_path)
    (tmp_path / "scripts" / "heartbeat.sh").write_text("")
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.RED
    assert any("cat-1 file empty" in e for e in report.errors)


# ---------------------------------------------------------------------------
# MINOR 5 — snapshot missing → YELLOW
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["SKILL", "RESPOND"])
def test_missing_snapshot_is_yellow(tmp_path, name):
    """Missing snapshot file → YELLOW warning, for every brain file, RESPOND included."""
    _populate_minimal_vault(tmp_path)
    (tmp_path / ".scout-state" / "last-assembled" / f"{name}.md").unlink()
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.YELLOW
    assert any(f"snapshot missing: .scout-state/last-assembled/{name}.md" in w for w in report.warnings)


@pytest.mark.parametrize("name", ["SKILL", "DREAMING", "RESEARCH", "RESPOND"])
def test_missing_live_brain_file_is_yellow_with_the_fix(tmp_path, name):
    """A live brain file missing (v0.18.22 recorded RESPOND.md as installed without writing it) → YELLOW."""
    _populate_minimal_vault(tmp_path)
    (tmp_path / f"{name}.md").unlink()
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert report.severity is Severity.YELLOW
    [warning] = [w for w in report.warnings if w.startswith("brain file missing")]
    assert f"{name}.md" in warning
    assert "scoutctl bootstrap upgrade" in warning
    assert "deleted in vault commit" not in warning  # not a git repo


def test_missing_brain_file_deleted_in_git_names_the_commit(tmp_path):
    """An owner who deleted a brain file is told that doesn't switch the run off, and that upgrades restore it."""
    import subprocess

    _populate_minimal_vault(tmp_path)

    def git(*args):
        subprocess.run(
            ["git", "-C", str(tmp_path), "-c", "user.name=Alex", "-c", "user.email=alex@example.com", *args],
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "seed")
    (tmp_path / "RESPOND.md").unlink()
    git("commit", "-qam", "drop the reply brain")
    sha = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", "--short", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()

    report = run_doctor(vault=tmp_path, check_jobs=False)
    [warning] = [w for w in report.warnings if w.startswith("brain file missing")]
    assert f"RESPOND.md — deleted in vault commit {sha}" in warning
    assert "doesn't switch its run off" in warning
    assert "triggers.yaml" in warning


# ---------------------------------------------------------------------------
# MINOR 6 — check_jobs=True with monkeypatched subprocess.run
# ---------------------------------------------------------------------------


def test_check_jobs_missing_launchd_jobs_is_red(tmp_path, monkeypatch):
    """check_jobs=True flags missing launchd jobs as RED."""
    _populate_minimal_vault(tmp_path)

    from subprocess import CompletedProcess

    def fake_run(args, **_kwargs):
        # launchctl list output without scout jobs
        return CompletedProcess(args, 0, stdout="some.other.job\n", stderr="")

    monkeypatch.setattr("scout.scripts.bootstrap_doctor.subprocess.run", fake_run)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.os.name", "posix")
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    report = run_doctor(vault=tmp_path, check_jobs=True)
    assert report.severity is Severity.RED
    assert any("schedule-tick not registered" in e for e in report.errors)
    assert any("heartbeat not registered" in e for e in report.errors)


def test_check_jobs_with_both_jobs_present_is_green(tmp_path, monkeypatch):
    """check_jobs=True with both launchd jobs present → GREEN."""
    _populate_minimal_vault(tmp_path)

    from subprocess import CompletedProcess

    def fake_run(args, **_kwargs):
        return CompletedProcess(
            args,
            0,
            stdout="-\t0\tcom.scout.schedule-tick\n-\t0\tcom.scout.heartbeat\n",
            stderr="",
        )

    monkeypatch.setattr("scout.scripts.bootstrap_doctor.subprocess.run", fake_run)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.os.name", "posix")
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert report.severity is Severity.GREEN


# MINOR 7 — scoutctl-bin-path checks (macOS plist + Linux cron)


def _write_plist(home: Path, scoutctl_bin: Path) -> Path:
    """Write a minimal schedule-tick plist that points at scoutctl_bin."""
    import plistlib

    plist_dir = home / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True, exist_ok=True)
    plist_path = plist_dir / "com.scout.schedule-tick.plist"
    with plist_path.open("wb") as f:
        plistlib.dump(
            {
                "Label": "com.scout.schedule-tick",
                "ProgramArguments": [str(scoutctl_bin), "schedule", "tick"],
                "StartInterval": 300,
            },
            f,
        )
    return plist_path


def _stub_jobs_present(monkeypatch) -> None:
    """Make the launchctl-list check pass so the bin-path check is what drives severity."""
    from subprocess import CompletedProcess

    def fake_run(args, **_kwargs):
        return CompletedProcess(
            args,
            0,
            stdout="-\t0\tcom.scout.schedule-tick\n-\t0\tcom.scout.heartbeat\n",
            stderr="",
        )

    monkeypatch.setattr("scout.scripts.bootstrap_doctor.subprocess.run", fake_run)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.os.name", "posix")
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")


def test_plist_scoutctl_bin_missing_is_red(tmp_path, monkeypatch):
    """plist references a path that doesn't exist → RED with fix hint."""
    _populate_minimal_vault(tmp_path)
    _stub_jobs_present(monkeypatch)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    _write_plist(tmp_path, tmp_path / "nonexistent" / "scoutctl")

    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert report.severity is Severity.RED
    assert any("non-existent scoutctl" in e for e in report.errors)
    assert any("install-plist --force" in e for e in report.errors)


def test_plist_scoutctl_bin_not_executable_is_red(tmp_path, monkeypatch):
    """plist references a file that exists but isn't executable → RED with fix hint."""
    _populate_minimal_vault(tmp_path)
    _stub_jobs_present(monkeypatch)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    scoutctl = tmp_path / "venv" / "bin" / "scoutctl"
    scoutctl.parent.mkdir(parents=True)
    scoutctl.write_text("#!/bin/sh\nexit 0\n")
    scoutctl.chmod(0o644)  # not executable
    _write_plist(tmp_path, scoutctl)

    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert report.severity is Severity.RED
    assert any("non-executable scoutctl" in e for e in report.errors)


def test_plist_scoutctl_bin_in_documents_is_red_with_tcc_hint(tmp_path, monkeypatch):
    """scoutctl resolves under ~/Documents/ → RED with TCC-aware explanation."""
    _populate_minimal_vault(tmp_path)
    _stub_jobs_present(monkeypatch)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    # The actual binary lives under tmp_path/Documents/... and is executable.
    scoutctl = tmp_path / "Documents" / "scout-plugin" / ".venv" / "bin" / "scoutctl"
    scoutctl.parent.mkdir(parents=True)
    scoutctl.write_text("#!/bin/sh\nexit 0\n")
    scoutctl.chmod(0o755)
    _write_plist(tmp_path, scoutctl)

    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert report.severity is Severity.RED
    assert any("~/Documents" in e and "TCC" in e for e in report.errors)


def test_plist_scoutctl_bin_in_documents_via_symlink_is_red(tmp_path, monkeypatch):
    """scoutctl reachable via a symlink that resolves into ~/Documents → still RED.

    This catches the LOCAL_PLUGINS-symlinked-into-home pattern that originally
    motivated the bin-path-configurable refactor.
    """
    _populate_minimal_vault(tmp_path)
    _stub_jobs_present(monkeypatch)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    real = tmp_path / "Documents" / "LOCAL_PLUGINS" / "scout-plugin" / ".venv" / "bin" / "scoutctl"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\nexit 0\n")
    real.chmod(0o755)
    link = tmp_path / "scout-plugin"
    link.symlink_to(real.parent.parent.parent)  # ~/scout-plugin -> Documents/LOCAL_PLUGINS/scout-plugin
    via_symlink = link / ".venv" / "bin" / "scoutctl"
    _write_plist(tmp_path, via_symlink)

    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert report.severity is Severity.RED
    assert any("~/Documents" in e for e in report.errors)


def test_plist_scoutctl_bin_outside_protected_dirs_is_green(tmp_path, monkeypatch):
    """Happy path: plist references a real executable scoutctl outside protected dirs."""
    _populate_minimal_vault(tmp_path)
    _stub_jobs_present(monkeypatch)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    scoutctl = tmp_path / "scout-plugin" / ".venv" / "bin" / "scoutctl"
    scoutctl.parent.mkdir(parents=True)
    scoutctl.write_text("#!/bin/sh\nexit 0\n")
    scoutctl.chmod(0o755)
    _write_plist(tmp_path, scoutctl)

    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert report.severity is Severity.GREEN


def test_bin_path_check_skipped_when_check_jobs_false(tmp_path, monkeypatch):
    """check_jobs=False suppresses both launchctl AND the new bin-path check."""
    _populate_minimal_vault(tmp_path)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    _write_plist(tmp_path, tmp_path / "definitely-missing" / "scoutctl")

    report = run_doctor(vault=tmp_path, check_jobs=False, home=tmp_path)
    assert report.severity is Severity.GREEN


def test_cron_scoutctl_bin_missing_is_red_on_linux(tmp_path, monkeypatch):
    """Linux: crontab references a non-existent scoutctl → RED with fix hint."""
    _populate_minimal_vault(tmp_path)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Linux")
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.os.name", "posix")

    from subprocess import CompletedProcess

    missing = tmp_path / "missing" / "scoutctl"
    crontab_output = (
        f"# >>> scout-managed >>>\n*/5 * * * * {missing} schedule tick >> /tmp/cron.log 2>&1\n# <<< scout-managed <<<\n"
    )

    def fake_run(args, **_kwargs):
        if args[:2] == ["crontab", "-l"]:
            return CompletedProcess(args, 0, stdout=crontab_output, stderr="")
        # launchctl on Linux returns FileNotFoundError → demoted to warning
        if args[:2] == ["launchctl", "list"]:
            raise FileNotFoundError("launchctl")
        return CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr("scout.scripts.bootstrap_doctor.subprocess.run", fake_run)
    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert any("non-existent scoutctl" in e and "install-cron" in e for e in report.errors)


# Defensive branches: corrupt plist, empty ProgramArguments, no-cron-block


def test_plist_corrupt_xml_yields_warning(tmp_path, monkeypatch):
    """plistlib raises InvalidFileException on a malformed plist → warning, not error."""
    _populate_minimal_vault(tmp_path)
    _stub_jobs_present(monkeypatch)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    plist_dir = tmp_path / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True)
    (plist_dir / "com.scout.schedule-tick.plist").write_text("not a valid plist <<<")

    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    # The corrupt-plist branch is informational; a separate launchctl-list
    # error would already mark this RED, but the plist parse failure itself
    # is a warning (yellow) — we don't want to escalate on a parse glitch
    # when launchctl might still load it.
    assert any("could not parse" in w and "com.scout.schedule-tick.plist" in w for w in report.warnings)


def test_plist_truncated_xml_yields_warning(tmp_path, monkeypatch):
    """Truncated XML plist (ExpatError) also yields a warning, not a crash."""
    _populate_minimal_vault(tmp_path)
    _stub_jobs_present(monkeypatch)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    plist_dir = tmp_path / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True)
    # Truncated XML plist — valid header but no closing tags, triggers ExpatError.
    truncated = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        "<key>Label</key>\n"
        "<string>com.scout.schedule-tick"
    )
    (plist_dir / "com.scout.schedule-tick.plist").write_text(truncated)

    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert any("could not parse" in w and "com.scout.schedule-tick.plist" in w for w in report.warnings)


def test_plist_empty_program_arguments_yields_warning(tmp_path, monkeypatch):
    """ProgramArguments=[] in the plist is structurally valid but unusable → warning."""
    import plistlib

    _populate_minimal_vault(tmp_path)
    _stub_jobs_present(monkeypatch)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    plist_dir = tmp_path / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True)
    with (plist_dir / "com.scout.schedule-tick.plist").open("wb") as f:
        plistlib.dump({"Label": "com.scout.schedule-tick", "ProgramArguments": []}, f)

    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    assert any("ProgramArguments empty" in w for w in report.warnings)


def test_cron_no_scout_managed_block_yields_no_errors_on_linux(tmp_path, monkeypatch):
    """Linux: crontab has user content but no scout-managed block → check returns silently.

    Useful: a user mid-uninstall, or a fresh Linux machine with cron entries
    that aren't Scout. Doctor shouldn't complain about Scout's cron when
    Scout's cron isn't there.
    """
    _populate_minimal_vault(tmp_path)
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Linux")
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.os.name", "posix")

    from subprocess import CompletedProcess

    def fake_run(args, **_kwargs):
        if args[:2] == ["crontab", "-l"]:
            return CompletedProcess(args, 0, stdout="0 * * * * /usr/bin/something-else\n", stderr="")
        if args[:2] == ["launchctl", "list"]:
            raise FileNotFoundError("launchctl")
        return CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr("scout.scripts.bootstrap_doctor.subprocess.run", fake_run)
    report = run_doctor(vault=tmp_path, check_jobs=True, home=tmp_path)
    # The bin-path check has nothing to inspect, so it stays silent; the job
    # check (#449) reports that nothing is scheduled.
    assert not any("references" in e for e in report.errors)
    assert not any("scoutctl" in w for w in report.warnings)
    assert any("schedule tick not installed" in e for e in report.errors)


# ---------------------------------------------------------------------------
# Interactive scoutctl shim reachability (#99)
# ---------------------------------------------------------------------------


def _write_shim(home: Path, target: Path) -> Path:
    from scout.scripts.install_scoutctl_shim import SHIM_MARKER

    d = home / ".local" / "bin"
    d.mkdir(parents=True, exist_ok=True)
    shim = d / "scoutctl"
    shim.write_text(f'#!/bin/sh\n{SHIM_MARKER}\nexec "{target}" "$@"\n', encoding="utf-8")
    return shim


def test_shim_check_quiet_when_no_shim(tmp_path):
    """A missing shim is not flagged — install/upgrade always (re)writes it,
    and the check must stay independent of the ambient PATH."""
    from scout.scripts.bootstrap_doctor import _check_scoutctl_shim

    _errors, warnings = _check_scoutctl_shim(home=tmp_path)
    assert warnings == []


def test_shim_check_quiet_when_shim_points_at_live_target(tmp_path):
    from scout.scripts.bootstrap_doctor import _check_scoutctl_shim

    target = tmp_path / "venv" / "scoutctl"
    target.parent.mkdir(parents=True)
    target.write_text("#!/bin/sh\n")
    _write_shim(tmp_path, target)
    _errors, warnings = _check_scoutctl_shim(home=tmp_path)
    assert warnings == []


def test_shim_check_warns_when_shim_target_missing(tmp_path):
    from scout.scripts.bootstrap_doctor import _check_scoutctl_shim

    _write_shim(tmp_path, tmp_path / "gone" / "scoutctl")
    _errors, warnings = _check_scoutctl_shim(home=tmp_path)
    assert any("missing target" in w for w in warnings)


# ---------------------------------------------------------------------------
# Engine pointer ↔ plist consistency (A3 / E2b)
# ---------------------------------------------------------------------------


def _write_pointer(home: Path, scoutctl: Path) -> None:
    from scout.scripts.engine_pointer import EnginePointer, write_pointer

    write_pointer(
        EnginePointer(
            version="0.0.0",
            engine_root=str(scoutctl.parents[2]),
            python=str(scoutctl.parent / "python"),
            scoutctl=str(scoutctl),
            vault=str(home / "Scout"),
            managed_by="scout-app",
            written_at="2026-01-01T00:00:00Z",
        ),
        home=home,
    )


def test_doctor_silent_when_pointer_and_plist_agree(tmp_path):
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    home = tmp_path / "home"
    scoutctl = home / ".local" / "share" / "scout" / "venv" / "0.0.0" / "bin" / "scoutctl"
    scoutctl.parent.mkdir(parents=True)
    scoutctl.write_text("#!/bin/sh\n")
    _write_pointer(home, scoutctl)
    _write_plist(home, scoutctl)
    assert _check_engine_pointer(home=home) == ([], [])


def test_doctor_warns_when_pointer_and_plist_disagree(tmp_path, monkeypatch):
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    home = tmp_path / "home"
    scoutctl = home / "venv" / "bin" / "scoutctl"
    scoutctl.parent.mkdir(parents=True)
    scoutctl.write_text("#!/bin/sh\n")
    _write_pointer(home, scoutctl)
    _write_plist(home, Path("/somewhere/else/scoutctl"))
    errors, warnings = _check_engine_pointer(home=home)
    assert errors == []
    assert len(warnings) == 1 and "different scoutctl" in warnings[0]
    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Linux")
    assert _check_engine_pointer(home=home) == ([], [])  # no launchd there: the plist is a leftover


def test_doctor_warns_when_pointer_scoutctl_is_missing(tmp_path):
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    home = tmp_path / "home"
    _write_pointer(home, home / "gone" / "bin" / "scoutctl")
    _, warnings = _check_engine_pointer(home=home)
    assert len(warnings) == 1 and "missing scoutctl" in warnings[0]


def test_doctor_silent_without_pointer(tmp_path):
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    assert _check_engine_pointer(home=tmp_path / "home") == ([], [])


def test_doctor_pointer_check_ignores_truncated_xml_plist(tmp_path, monkeypatch):
    """A truncated XML plist (malformed mid-document) must not crash the pointer
    check — xml.parsers.expat.ExpatError is now caught alongside InvalidFileException."""
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    home = tmp_path / "home"
    scoutctl = home / "venv" / "bin" / "scoutctl"
    scoutctl.parent.mkdir(parents=True)
    scoutctl.write_text("#!/bin/sh\n")
    _write_pointer(home, scoutctl)
    plist_dir = home / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True)
    # Truncated XML plist — valid header but no closing tags, triggers ExpatError.
    truncated = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        "<key>Label</key>\n"
        "<string>com.scout.schedule-tick"
    )
    (plist_dir / "com.scout.schedule-tick.plist").write_text(truncated)
    assert _check_engine_pointer(home=home) == ([], [])


def test_doctor_pointer_check_ignores_invalid_format_plist(tmp_path):
    """A plist that isn't valid XML at all (InvalidFileException) is also silently ignored."""
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    home = tmp_path / "home"
    scoutctl = home / "venv" / "bin" / "scoutctl"
    scoutctl.parent.mkdir(parents=True)
    scoutctl.write_text("#!/bin/sh\n")
    _write_pointer(home, scoutctl)
    plist_dir = home / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True)
    (plist_dir / "com.scout.schedule-tick.plist").write_text("not a valid plist <<<")
    assert _check_engine_pointer(home=home) == ([], [])


# ---------- #254: runner CLAUDE_BIN must be executable ----------


def test_plist_with_double_hyphen_in_its_comment_warns_with_the_fix(tmp_path):
    """#249: a plist installed before #221 can carry a `--` path inside its XML
    comment. launchd loads it; plistlib refuses it. The doctor warns (never
    crashes) and says how to get a clean plist."""
    from scout.scripts.bootstrap_doctor import _check_macos_plist_scoutctl_bin
    from scout.scripts.install_schedule_plist import install_plist

    home = tmp_path / "my--home"
    (home / "Library" / "LaunchAgents").mkdir(parents=True)
    plist = install_plist(home=home)
    plist.write_text(plist.read_text().replace("<!--", f"<!-- installed for {home} ", 1))

    vault = tmp_path / "Vaults" / "My Scout"
    errors, warnings = _check_macos_plist_scoutctl_bin(home=home, vault=vault)
    assert errors == []
    assert len(warnings) == 1
    assert "could not parse com.scout.schedule-tick.plist" in warnings[0]
    # The fix names the vault: install-plist alone would aim the plist at ~/Scout.
    assert f"SCOUT_DATA_DIR='{vault}' scoutctl schedule install-plist --force" in warnings[0]


def _real_scoutctl(home: Path) -> Path:
    scoutctl = home / "venv" / "bin" / "scoutctl"
    scoutctl.parent.mkdir(parents=True, exist_ok=True)
    scoutctl.write_text("#!/bin/sh\n")
    return scoutctl


def _write_live_shim(home: Path, target: Path) -> None:
    from scout.scripts.install_scoutctl_shim import install_scoutctl_shim

    target.parent.mkdir(parents=True, exist_ok=True)
    target.touch()
    assert install_scoutctl_shim(home=home, target_bin=target) is not None


def test_doctor_warns_when_the_shim_runs_another_scoutctl(tmp_path):
    """#271: what bare `scoutctl` runs in a session (the ~/.local/bin shim) and
    the engine the pointer names have drifted apart."""
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    home = tmp_path / "home"
    scoutctl = _real_scoutctl(home)
    _write_pointer(home, scoutctl)
    _write_live_shim(home, home / "old-checkout" / ".venv" / "bin" / "scoutctl")
    errors, warnings = _check_engine_pointer(home=home, vault=home / "Scout")
    assert errors == []
    assert len(warnings) == 1
    assert "~/.local/bin/scoutctl" in warnings[0] and "old-checkout" in warnings[0]


def test_doctor_silent_when_the_shim_runs_the_pointer_scoutctl(tmp_path):
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    home = tmp_path / "home"
    scoutctl = _real_scoutctl(home)
    _write_pointer(home, scoutctl)
    _write_live_shim(home, scoutctl)
    assert _check_engine_pointer(home=home, vault=home / "Scout") == ([], [])


def test_doctor_ignores_a_scoutctl_on_path_it_did_not_write(tmp_path):
    """A symlink or a foreign file at ~/.local/bin/scoutctl is the user's: bootstrap
    never rewrites it, so a warning there could never be cleared by its fix."""
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    home = tmp_path / "home"
    _write_pointer(home, _real_scoutctl(home))
    (home / ".local" / "bin").mkdir(parents=True)
    on_path = home / ".local" / "bin" / "scoutctl"
    on_path.symlink_to(_real_scoutctl(home / "elsewhere"))
    assert _check_engine_pointer(home=home, vault=home / "Scout") == ([], [])
    on_path.unlink()
    on_path.write_text('#!/bin/sh\nexec "/opt/pipx/scoutctl" "$@"\n')
    assert _check_engine_pointer(home=home, vault=home / "Scout") == ([], [])


def test_doctor_warns_when_the_pointer_is_for_another_vault(tmp_path):
    """#271: the pointer (what Scout.app and scheduled runs follow) names a
    different vault from the one being checked."""
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    home = tmp_path / "home"
    _write_pointer(home, _real_scoutctl(home))  # vault: home/Scout
    _, warnings = _check_engine_pointer(home=home, vault=tmp_path / "Other")
    assert len(warnings) == 1
    assert f"engine pointer is for {home / 'Scout'}" in warnings[0] and str(tmp_path / "Other") in warnings[0]


def test_doctor_pointer_vault_compares_resolved_paths(tmp_path):
    """The same folder spelled through a symlink is the same vault."""
    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    home = tmp_path / "home"
    _write_pointer(home, _real_scoutctl(home))
    (home / "Scout").mkdir()
    (tmp_path / "alias").symlink_to(home / "Scout")
    assert _check_engine_pointer(home=home, vault=tmp_path / "alias") == ([], [])


def test_doctor_warns_when_the_plist_runs_another_vault(tmp_path, monkeypatch):
    """#271: the schedule-tick plist's SCOUT_DATA_DIR and the pointer's vault differ."""
    import plistlib

    from scout.scripts.bootstrap_doctor import _check_engine_pointer

    monkeypatch.setattr("scout.scripts.bootstrap_doctor.platform.system", lambda: "Darwin")
    home = tmp_path / "home"
    scoutctl = _real_scoutctl(home)
    _write_pointer(home, scoutctl)
    plist = _write_plist(home, scoutctl)
    data = plistlib.loads(plist.read_bytes())
    data["EnvironmentVariables"] = {"SCOUT_DATA_DIR": str(tmp_path / "Other")}
    plist.write_bytes(plistlib.dumps(data))
    _, warnings = _check_engine_pointer(home=home, vault=home / "Scout")
    assert len(warnings) == 1
    assert "SCOUT_DATA_DIR" in warnings[0] and str(tmp_path / "Other") in warnings[0]


def test_run_doctor_compares_the_pointer_with_the_checked_vault(tmp_path, monkeypatch):
    """run_doctor hands the vault it checks to the pointer check."""
    _populate_minimal_vault(tmp_path / "vault")
    _stub_jobs_present(monkeypatch)
    home = tmp_path / "home"
    _write_pointer(home, _real_scoutctl(home))  # vault: home/Scout
    report = run_doctor(vault=tmp_path / "vault", check_jobs=True, home=home)
    assert any("engine pointer is for" in w for w in report.warnings)


def _write_runner(vault: Path, claude_bin: str) -> None:
    vault.mkdir(parents=True, exist_ok=True)
    (vault / "run-scout.sh").write_text(f'#!/bin/bash\nset -euo pipefail\nCLAUDE_BIN="{claude_bin}"\n')


def test_runner_claude_bin_dead_path_is_red(tmp_path):
    from scout.scripts.bootstrap_doctor import _check_runner_claude_bin

    _write_runner(tmp_path, str(tmp_path / "nope" / "claude"))
    errors, _ = _check_runner_claude_bin(vault=tmp_path)
    assert len(errors) == 1
    assert "CLAUDE_BIN=" in errors[0] and "command -v claude" in errors[0]


def test_runner_claude_bin_executable_is_clean(tmp_path):
    from scout.scripts.bootstrap_doctor import _check_runner_claude_bin

    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir()
    claude.write_text("#!/bin/sh\n")
    claude.chmod(0o755)
    _write_runner(tmp_path, str(claude))
    assert _check_runner_claude_bin(vault=tmp_path) == ([], [])


def test_runner_claude_bin_skipped_without_runner(tmp_path):
    from scout.scripts.bootstrap_doctor import _check_runner_claude_bin

    assert _check_runner_claude_bin(vault=tmp_path) == ([], [])


# ---------- privacy: blocked outbound checks and denied reads (#453, spec §7.4) ----------


def _kb_read(ts: str, *, blocked: bool = False, denied: int = 0) -> str:
    row = {
        "ts": ts,
        "reader": "autonomous",
        "command": "check-outbound",
        "surface": "slack",
        "args_hash": "0" * 64,
        "paths_returned": 0,
        "paths_denied": denied,
        "private_paths": 0,
        "blocked": blocked,
        "scout_mode": "morning-briefing",
    }
    return json.dumps(row) + "\n"


def test_doctor_counts_blocked_and_denied_kb_reads_of_the_last_7_days(tmp_path):
    from datetime import UTC, datetime, timedelta

    _populate_minimal_vault(tmp_path)
    now = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    (logs / "kb-reads.jsonl").write_text(
        _kb_read((now - timedelta(days=1)).isoformat(), blocked=True)
        + _kb_read((now - timedelta(days=2)).isoformat(), denied=3)
        + _kb_read((now - timedelta(days=3)).isoformat())  # neither: not counted
        + _kb_read((now - timedelta(days=9)).isoformat(), blocked=True)  # too old
        + "not json\n"
    )
    report = run_doctor(vault=tmp_path, check_jobs=False, now=now)
    assert report.severity is Severity.YELLOW
    (line,) = [w for w in report.warnings if "privacy" in w]
    assert "2 " in line and "7 days" in line and "kb-reads.jsonl" in line


def test_doctor_says_nothing_without_blocked_reads(tmp_path):
    from datetime import UTC, datetime

    _populate_minimal_vault(tmp_path)
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    now = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
    (logs / "kb-reads.jsonl").write_text(_kb_read(now.isoformat()))
    report = run_doctor(vault=tmp_path, check_jobs=False, now=now)
    assert report.severity is Severity.GREEN
    assert not [w for w in report.warnings if "privacy" in w]


def test_doctor_privacy_count_takes_naive_times_as_utc(tmp_path):
    from datetime import UTC, datetime, timedelta

    from scout.scripts.bootstrap_doctor import privacy_blocked_count

    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    now = datetime(2026, 10, 21, 12, 0)  # naive
    (logs / "kb-reads.jsonl").write_text(
        _kb_read((now - timedelta(days=1)).isoformat(), blocked=True)  # naive row
        + _kb_read((now - timedelta(days=2)).replace(tzinfo=UTC).isoformat(), denied=1)
        + _kb_read((now - timedelta(days=8)).isoformat(), blocked=True)
    )
    assert privacy_blocked_count(tmp_path, now=now) == 2
    assert privacy_blocked_count(tmp_path / "nowhere", now=now) == 0


def test_doctor_privacy_count_reads_the_copy_moved_aside(tmp_path):
    from datetime import UTC, datetime, timedelta

    from scout.scripts.bootstrap_doctor import privacy_blocked_count

    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    now = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
    (logs / "kb-reads.1.jsonl").write_text(
        _kb_read((now - timedelta(days=8)).isoformat(), blocked=True)
        + _kb_read((now - timedelta(days=3)).isoformat(), blocked=True)
    )
    assert privacy_blocked_count(tmp_path, now=now) == 1
    (logs / "kb-reads.jsonl").write_text(_kb_read((now - timedelta(days=1)).isoformat(), denied=1))
    assert privacy_blocked_count(tmp_path, now=now) == 2


def _kb_lint_warnings(vault: Path, block: str) -> list[str]:
    _populate_minimal_vault(vault)
    config = vault / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + block, encoding="utf-8")
    report = run_doctor(vault=vault, check_jobs=False)
    return [w for w in report.warnings if w.startswith("kb-lint:")]


def test_doctor_names_a_kb_lint_config_mistake(tmp_path):
    block = "kb_lint:\n  path_modes:\n    - {glob: 'knowledge-base/**', mode: Block, checks: [megaline]}\n"
    warnings = _kb_lint_warnings(tmp_path, block)
    assert any("mode 'Block'" in w for w in warnings) and any("unknown check 'megaline'" in w for w in warnings)


def test_doctor_names_a_rule_that_matches_no_linted_file(tmp_path):
    block = "kb_lint:\n  path_modes:\n    - {glob: 'Knowledge-Base/**', mode: block}\n"
    (line,) = _kb_lint_warnings(tmp_path, block)
    assert "'Knowledge-Base/**' matches no file kb-lint checks" in line
    shutil.rmtree(tmp_path / ".git")  # not a git checkout: no file list to check against
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert [w for w in report.warnings if w.startswith("kb-lint:")] == []


def test_doctor_names_a_misspelt_kb_lint_key_and_a_misshapen_section(tmp_path):
    assert "kb_lint.pathmodes: unknown key" in _kb_lint_warnings(tmp_path / "a", "kb_lint:\n  pathmodes: []\n")[0]
    assert "want a mapping" in _kb_lint_warnings(tmp_path / "b", "kb_lint: nonsense\n")[0]


def test_doctor_names_a_bad_kb_lint_value_once_and_its_default(tmp_path):
    _populate_minimal_vault(tmp_path)
    config = tmp_path / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + 'kb_lint:\n  max_line_chars: "1,500"\n', encoding="utf-8")
    report = run_doctor(vault=tmp_path, check_jobs=False)
    (line,) = [w for w in (*report.warnings, *report.notes) if "max_line_chars" in w]
    assert line.startswith("kb-lint: kb_lint.max_line_chars: want a whole number") and "using 1500" in line


def test_doctor_says_when_the_kb_lint_config_cant_be_read(tmp_path, monkeypatch):
    import scout.kb.lint_config

    def broken(_vault):
        raise ValueError

    monkeypatch.setattr(scout.kb.lint_config, "load_lint_config", broken)
    (line,) = _kb_lint_warnings(tmp_path, "")
    assert "can't be read (ValueError)" in line


def test_doctor_counts_commits_made_while_the_privacy_check_was_down(tmp_path):
    from datetime import UTC, datetime, timedelta

    from scout.scripts.bootstrap_doctor import privacy_audit_counts

    _populate_minimal_vault(tmp_path)
    now = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    # The shell template's row, as it prints it, and an old one.
    row = (
        '{"args_hash": null, "blocked": false, "command": "kb lint --staged", "event": "privacy.check_unavailable", '
        '"paths_denied": 0, "paths_returned": 0, "private_paths": 0, "reader": "owner", '
        '"scout_mode": null, "surface": null, "ts": "%s"}\n'
    )
    (logs / "kb-reads.jsonl").write_text(
        row % (now - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        + row % (now - timedelta(days=10)).strftime("%Y-%m-%dT%H:%M:%S+00:00")
        + _kb_read((now - timedelta(days=1)).isoformat(), blocked=True)
    )
    assert privacy_audit_counts(tmp_path, now=now) == (1, 1)
    report = run_doctor(vault=tmp_path, check_jobs=False, now=now)
    assert report.severity is Severity.YELLOW
    (line,) = [w for w in report.warnings if "privacy check could not run" in w]
    assert line.startswith("privacy: 1 commit in the last 7 days was made") and "NOT checked" in line


# ---------- repo sync: the cached host Local-Only list (#596) ----------


def _repo_sync_warnings(vault: Path, *, cache_age_days: int | None, linked: bool = True) -> list[str]:
    from datetime import UTC, datetime, timedelta

    from scout import repo_sync as rs

    _populate_minimal_vault(vault)
    now = datetime(2026, 11, 7, 12, 0, tzinfo=UTC)
    if linked:
        rs.save_state(vault, rs.LinkState("https://agnes.example.com", "https://agnes.example.com/r.git", "", "a", "b"))
    if cache_age_days is not None:
        rs.save_host_cache(
            vault, ["raw/"], agnes_url="https://agnes.example.com", now=now - timedelta(days=cache_age_days)
        )
    report = run_doctor(vault=vault, check_jobs=False, now=now)
    return [w for w in report.warnings if w.startswith("repo sync:")]


def test_doctor_flags_a_linked_vault_without_the_host_cache(tmp_path):
    (line,) = _repo_sync_warnings(tmp_path, cache_age_days=None)
    assert "isn't cached" in line and "scoutctl repo sync" in line


def test_doctor_flags_a_stale_host_cache(tmp_path):
    (line,) = _repo_sync_warnings(tmp_path, cache_age_days=9)
    assert "9 days" in line and "scoutctl repo sync" in line and "raw" not in line


def test_doctor_is_quiet_on_a_fresh_cache_or_an_unlinked_vault(tmp_path):
    assert _repo_sync_warnings(tmp_path / "fresh", cache_age_days=1) == []
    assert _repo_sync_warnings(tmp_path / "unlinked", cache_age_days=None, linked=False) == []


def test_a_lab_comment_check_that_crashes_is_a_note_not_a_broken_doctor(tmp_path, monkeypatch):
    """The Lab's owner-comment check (review of #831) can't take the doctor down: a bug there is one note."""
    from scout.scripts import bootstrap_doctor

    def broken(*, vault):
        raise RuntimeError("record went sideways")

    _populate_minimal_vault(tmp_path)
    monkeypatch.setattr(bootstrap_doctor, "_check_lab_unverified_comments", broken)
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert "could not check the Lab's owner comments: record went sideways" in report.notes


def test_an_engine_error_log_check_that_crashes_is_a_note_not_a_broken_doctor(tmp_path, monkeypatch):
    """The engine error log check (#941) can't take the doctor down, and its note names only the type."""
    from scout.scripts import bootstrap_doctor

    def broken(*, vault, now):
        raise RuntimeError("text that is never shown")

    _populate_minimal_vault(tmp_path)
    monkeypatch.setattr(bootstrap_doctor, "_check_engine_errors", broken)
    report = run_doctor(vault=tmp_path, check_jobs=False)
    assert "could not read the engine error log: RuntimeError" in report.notes
    assert not any("never shown" in n for n in report.notes)
