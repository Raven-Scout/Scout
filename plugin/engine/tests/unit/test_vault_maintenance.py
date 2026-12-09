"""``scoutctl vault maintenance`` and the doctor's store-size checks (#923).

Every repository here is made in a temp directory. Auto-maintenance is off in each one, so no detached
``git maintenance run --auto`` (git 2.47+) is left running when pytest removes the directory.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import vault_maintenance as vm
from scout.cli import app

runner = CliRunner()

DAY = 24 * 3600
NO_AUTO = ("-c", "maintenance.auto=false", "-c", "gc.auto=0")


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *NO_AUTO, "-C", str(repo), *args], check=True, capture_output=True, text=True)
    return done.stdout


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    v.mkdir()
    _git(v, "init", "-q", "-b", "main")
    _git(v, "config", "user.email", "alex@example.com")
    _git(v, "config", "user.name", "Alex")
    _git(v, "config", "maintenance.auto", "false")
    (v / "note.md").write_text("one\n", encoding="utf-8")
    _git(v, "add", "note.md")
    _git(v, "commit", "-q", "-m", "first")
    return v


def _objects(vault: Path) -> Path:
    return vault / ".git" / "objects"


def _aged(path: Path, days: float) -> Path:
    """Make ``path`` (created if missing) look last written ``days`` ago."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_bytes(b"x" * 10)
    then = time.time() - days * DAY
    os.utime(path, (then, then))
    return path


def _hold_session_lock(vault: Path, pid: int) -> Path:
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(str(pid), encoding="utf-8")
    return lock


def _dead_pid() -> int:
    done = subprocess.Popen(["true"])
    done.wait()
    return done.pid


def _worktree(vault: Path, name: str) -> Path:
    path = vault.parent / name
    _git(vault, "worktree", "add", "-q", "-b", name, str(path))
    return path


def _action(report: vm.Report, action_id: str) -> vm.Action:
    return next(a for a in report.actions if a.id == action_id)


# ----- the session lock -----------------------------------------------------------------


def test_refuses_while_a_run_holds_the_session_lock(vault: Path) -> None:
    _hold_session_lock(vault, os.getpid())
    stale = _aged(_objects(vault) / "ab" / "tmp_obj_old", days=3)

    with pytest.raises(vm.MaintenanceError, match="a Scout run holds the vault's lock"):
        vm.run(vault)

    assert stale.exists()  # refused before anything was touched


def test_dry_run_is_refused_too_while_a_run_holds_the_lock(vault: Path) -> None:
    _hold_session_lock(vault, os.getpid())
    with pytest.raises(vm.MaintenanceError):
        vm.run(vault, dry_run=True)


def test_a_dead_runs_leftover_lock_does_not_refuse(vault: Path) -> None:
    _hold_session_lock(vault, _dead_pid())
    assert vm.run(vault).ok


def test_not_a_git_repository_is_refused(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(vm.MaintenanceError, match="not a git repository"):
        vm.run(plain)


def test_measure_refuses_a_folder_that_is_no_repository(tmp_path: Path) -> None:
    with pytest.raises(vm.MaintenanceError, match="not a git repository"):
        vm.measure(tmp_path)


def test_a_git_that_cannot_be_started_is_said_so(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(vault / "no-such-bin"))
    with pytest.raises(vm.MaintenanceError, match="git could not be run"):
        vm.run(vault)


# ----- temp files -----------------------------------------------------------------------


def test_removes_temp_files_older_than_a_day_and_keeps_fresh_ones(vault: Path) -> None:
    old_fanout = _aged(_objects(vault) / "ab" / "tmp_obj_old", days=2)
    old_root = _aged(_objects(vault) / "tmp_obj_root", days=30)
    fresh = _aged(_objects(vault) / "cd" / "tmp_obj_fresh", days=0.5)

    report = vm.run(vault)

    assert not old_fanout.exists()
    assert not old_root.exists()
    assert fresh.exists()
    assert (report.before.temp_files, report.before.stale_temp_files) == (3, 2)
    assert report.after is not None
    assert (report.after.temp_files, report.after.stale_temp_files) == (1, 0)
    assert _action(report, "temp_files").changed
    assert "2 temp files" in _action(report, "temp_files").summary


def test_an_object_is_never_taken_for_a_temp_file(vault: Path) -> None:
    before = _git(vault, "rev-list", "--all", "--objects")
    _aged(_objects(vault) / "ab" / "tmp_obj_old", days=2)
    for loose in _objects(vault).glob("[0-9a-f][0-9a-f]/*"):
        if not loose.name.startswith("tmp_obj_"):
            _aged(loose, days=40)  # old, but an object

    vm.run(vault)

    assert _git(vault, "rev-list", "--all", "--objects") == before
    _git(vault, "fsck", "--strict")


def test_a_temp_file_that_cannot_be_removed_fails_the_run(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stuck = _aged(_objects(vault) / "ab" / "tmp_obj_stuck", days=2)
    loose = _aged(_objects(vault) / "ab" / "tmp_obj_loose", days=2)
    real = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == "tmp_obj_stuck":
            raise PermissionError("no permission")
        real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    report = vm.run(vault)

    action = _action(report, "temp_files")
    assert not report.ok and action.failed and action.changed
    assert "removed 1 temp file" in action.summary and "could not remove 1 (no permission)" in action.summary
    assert stuck.exists() and not loose.exists()


# ----- worktrees ------------------------------------------------------------------------


def test_prunes_the_record_of_a_worktree_whose_folder_is_gone(vault: Path) -> None:
    gone = _worktree(vault, "gone")
    kept = _worktree(vault, "kept")
    shutil.rmtree(gone)

    report = vm.run(vault)

    assert (report.before.worktrees, report.before.missing_worktrees) == (2, 1)
    assert report.after is not None
    assert (report.after.worktrees, report.after.missing_worktrees) == (1, 0)
    listed = _git(vault, "worktree", "list", "--porcelain")
    assert str(kept.resolve()) in listed
    assert str(gone) not in listed
    assert "1 worktree record" in _action(report, "worktrees").summary


def test_a_locked_worktree_is_kept_though_its_folder_is_gone(vault: Path) -> None:
    away = _worktree(vault, "away")
    _git(vault, "worktree", "lock", str(away))
    shutil.rmtree(away)

    report = vm.run(vault)

    assert report.before.missing_worktrees == 0
    assert report.after is not None and report.after.worktrees == 1
    assert not _action(report, "worktrees").changed


def test_a_record_with_no_usable_pointer_counts_as_missing(vault: Path) -> None:
    for name in ("unreadable", "empty"):
        _worktree(vault, name)
    (vault / ".git" / "worktrees" / "unreadable" / "gitdir").unlink()
    (vault / ".git" / "worktrees" / "empty" / "gitdir").write_text("\n", encoding="utf-8")
    assert vm.measure(vault).missing_worktrees == 2


def test_a_failed_worktree_prune_is_reported(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = vm._git

    def failing(vault_: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        if "worktree" in args:
            return subprocess.CompletedProcess(["git", *args], 1, "", "")
        return real(vault_, *args, timeout=timeout)

    monkeypatch.setattr(vm, "_git", failing)
    report = vm.run(vault)
    assert not report.ok
    assert _action(report, "worktrees").summary == "git worktree prune failed: exit 1"


# ----- the stale maintenance lock (why auto-gc never ran) ---------------------------------


def test_clears_a_maintenance_lock_older_than_a_day(vault: Path) -> None:
    lock = _aged(_objects(vault) / "maintenance.lock", days=120)

    report = vm.run(vault)

    assert not lock.exists()
    assert report.before.stale_maintenance_lock
    assert report.after is not None and not report.after.stale_maintenance_lock
    assert _action(report, "maintenance_lock").changed


def test_a_maintenance_lock_that_cannot_be_removed_fails_the_run(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _aged(_objects(vault) / "maintenance.lock", days=120)

    def unlink(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("no permission")

    monkeypatch.setattr(Path, "unlink", unlink)
    report = vm.run(vault)
    assert not report.ok
    assert "could not remove the stale objects/maintenance.lock: no permission" in report.render()


def test_leaves_a_fresh_maintenance_lock_alone(vault: Path) -> None:
    lock = _aged(_objects(vault) / "maintenance.lock", days=0.01)

    report = vm.run(vault)

    assert lock.exists()  # git's own maintenance may be running right now
    assert not report.before.stale_maintenance_lock
    assert not _action(report, "maintenance_lock").changed


# ----- git gc --auto --------------------------------------------------------------------


def _commit_objects_in_bucket_17(vault: Path, n: int) -> None:
    """Commit ``n`` files whose blobs land in ``objects/17/``: the one folder ``gc --auto`` counts."""
    if _git(vault, "rev-parse", "--show-object-format").strip() != "sha1":
        pytest.skip("the blob names below are computed for sha1 repositories")
    made, i = 0, 0
    while made < n:
        data = f"note {i}\n".encode()
        i += 1
        if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest().startswith("17"):  # noqa: S324
            (vault / f"n{made}.md").write_bytes(data)
            made += 1
    _git(vault, "add", ".")
    _git(vault, "commit", "-q", "-m", "more")
    assert len(list((_objects(vault) / "17").iterdir())) >= n


def test_gc_auto_packs_loose_objects_past_gits_threshold(vault: Path) -> None:
    _commit_objects_in_bucket_17(vault, 3)
    _git(vault, "config", "gc.auto", "1")
    tip = _git(vault, "rev-parse", "HEAD")

    report = vm.run(vault)

    assert report.ok
    assert report.before.loose_objects > 3 and report.before.packs == 0
    assert report.after is not None
    assert report.after.loose_objects == 0 and report.after.packs == 1
    assert report.after.loose_bytes == 0 and report.after.pack_bytes > 0
    assert _action(report, "gc").changed
    assert _git(vault, "rev-parse", "HEAD") == tip
    _git(vault, "fsck", "--strict")


def test_gc_runs_in_the_foreground_and_never_aggressive_or_prune_now(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []
    real = subprocess.run

    def recording(argv: list[str], *a: object, **k: object) -> object:
        calls.append(list(argv))
        return real(argv, *a, **k)  # type: ignore[call-overload]

    monkeypatch.setattr(vm.subprocess, "run", recording)
    vm.run(vault)

    gc = [c for c in calls if "gc" in c]
    assert len(gc) == 1
    assert gc[0][-2:] == ["gc", "--auto"]
    assert "gc.autoDetach=false" in gc[0]  # the counts printed afterwards are the finished pack's
    flat = [word for c in calls for word in c]
    assert not any(w.startswith("--prune") or w == "--aggressive" for w in flat)
    prune = [c for c in calls if "worktree" in c]
    assert prune and all("--expire" not in c for c in prune)


def test_nothing_to_pack_is_not_a_change(vault: Path) -> None:
    report = vm.run(vault)
    assert report.ok
    assert not _action(report, "gc").changed
    assert report.after is not None and report.after.loose_objects == report.before.loose_objects


def test_a_failed_gc_is_reported_and_the_rest_still_ran(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stale = _aged(_objects(vault) / "ab" / "tmp_obj_old", days=2)
    real = vm._git

    def failing(vault_: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        if "gc" in args:
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: could not write the pack\n")
        return real(vault_, *args, timeout=timeout)

    monkeypatch.setattr(vm, "_git", failing)
    report = vm.run(vault)

    assert not report.ok
    assert "could not write the pack" in _action(report, "gc").summary
    assert not stale.exists()
    assert report.after is not None


def test_a_gc_that_outlives_its_timeout_is_reported(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = subprocess.run

    def slow(argv: list[str], *a: object, **k: object) -> object:
        if "gc" in argv:
            raise subprocess.TimeoutExpired(argv, 1)
        return real(argv, *a, **k)  # type: ignore[call-overload]

    monkeypatch.setattr(vm.subprocess, "run", slow)
    report = vm.run(vault, gc_timeout_s=1)

    assert not report.ok
    assert "did not finish" in _action(report, "gc").summary


# ----- dry run --------------------------------------------------------------------------


def test_dry_run_reports_what_it_would_do_and_changes_nothing(vault: Path) -> None:
    lock = _aged(_objects(vault) / "maintenance.lock", days=120)
    stale = _aged(_objects(vault) / "ab" / "tmp_obj_old", days=2)
    gone = _worktree(vault, "gone")
    shutil.rmtree(gone)
    _commit_objects_in_bucket_17(vault, 3)
    _git(vault, "config", "gc.auto", "1")
    loose_before = sorted(p.name for p in _objects(vault).glob("[0-9a-f][0-9a-f]/*"))

    report = vm.run(vault, dry_run=True)

    assert report.dry_run and report.after is None and report.ok
    assert lock.exists() and stale.exists()
    assert (vault / ".git" / "worktrees" / "gone").is_dir()
    assert sorted(p.name for p in _objects(vault).glob("[0-9a-f][0-9a-f]/*")) == loose_before
    assert not list((_objects(vault) / "pack").glob("*.pack"))
    for action_id in ("maintenance_lock", "temp_files", "worktrees", "gc"):
        action = _action(report, action_id)
        assert action.changed, action_id
        assert action.summary.startswith("would "), action.summary


def test_dry_run_reads_gits_own_thresholds(vault: Path) -> None:
    counts = vm.measure(vault)
    quiet = vm._gc_plan(vault, counts)
    assert not quiet.changed and "nothing to pack yet (3 loose objects; git packs past about 6,700)" in quiet.summary

    many_packs = vm._gc_plan(vault, dataclasses.replace(counts, packs=60))
    assert many_packs.changed and "60 packs, and git joins them past 50" in many_packs.summary

    _git(vault, "config", "gc.auto", "0")
    off = vm._gc_plan(vault, dataclasses.replace(counts, loose_objects=50_000))
    assert not off.changed and "switched off" in off.summary
    assert "gc.auto is 0, so git never packs here" in _action(vm.run(vault), "gc").summary


def test_dry_run_with_nothing_to_do_says_so(vault: Path) -> None:
    report = vm.run(vault, dry_run=True)
    assert not any(a.changed for a in report.actions)
    assert "nothing to do" in report.render()


# ----- output ---------------------------------------------------------------------------


def test_render_prints_before_and_after_counts(vault: Path) -> None:
    _aged(_objects(vault) / "ab" / "tmp_obj_old", days=2)
    gone = _worktree(vault, "gone")
    shutil.rmtree(gone)

    text = vm.run(vault).render()

    lines = {line.split("  ")[0].strip(): line for line in text.splitlines()}
    assert "before" in text and "after" in text
    for label in ("loose objects", "loose size", "packs", "pack size", "temp files", "worktree records"):
        assert label in lines, label
    assert lines["temp files"].split() == ["temp", "files", "1", "0"]
    assert lines["worktree records"].split() == ["worktree", "records", "1", "0"]


def test_json_carries_no_path(vault: Path) -> None:
    data = vm.run(vault, dry_run=True).to_dict()
    assert data["schema_version"] == 1
    assert data["dry_run"] is True and data["ok"] is True and data["after"] is None
    assert set(data["before"]) == {
        "loose_objects",
        "loose_bytes",
        "packs",
        "pack_bytes",
        "temp_files",
        "stale_temp_files",
        "worktrees",
        "missing_worktrees",
        "stale_maintenance_lock",
    }
    assert {a["id"] for a in data["actions"]} == {"maintenance_lock", "temp_files", "worktrees", "gc"}
    assert str(vault) not in json.dumps(data)


def test_human_sizes() -> None:
    assert vm.human_size(0) == "0 B"
    assert vm.human_size(999) == "999 B"
    assert vm.human_size(2048) == "2.0 KB"
    assert vm.human_size(5 * 1024**2) == "5.0 MB"
    assert vm.human_size(3 * 1024**3) == "3.0 GB"


# ----- the command ----------------------------------------------------------------------


def test_cli_runs_and_prints_the_counts(vault: Path) -> None:
    stale = _aged(_objects(vault) / "ab" / "tmp_obj_old", days=2)
    result = runner.invoke(app, ["vault", "maintenance", "--vault", str(vault)])
    assert result.exit_code == 0, result.output
    assert "loose objects" in result.output and "removed 1 temp file" in result.output
    assert not stale.exists()


def test_cli_dry_run_json(vault: Path) -> None:
    stale = _aged(_objects(vault) / "ab" / "tmp_obj_old", days=2)
    result = runner.invoke(app, ["vault", "maintenance", "--vault", str(vault), "--dry-run", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["dry_run"] is True and data["before"]["stale_temp_files"] == 1
    assert stale.exists()


def test_cli_refuses_while_a_run_holds_the_lock(vault: Path) -> None:
    _hold_session_lock(vault, os.getpid())
    result = runner.invoke(app, ["vault", "maintenance", "--vault", str(vault)])
    assert result.exit_code == 1
    assert "a Scout run holds the vault's lock" in result.stderr

    as_json = runner.invoke(app, ["vault", "maintenance", "--vault", str(vault), "--json"])
    assert as_json.exit_code == 1
    data = json.loads(as_json.stdout)
    assert set(data) == {"schema_version", "ok", "error"}
    assert data["ok"] is False and "holds the vault's lock" in data["error"]


def test_cli_exits_1_when_gc_failed(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = vm._git

    def failing(vault_: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        if "gc" in args:
            return subprocess.CompletedProcess(["git", *args], 128, "", "fatal: no space left\n")
        return real(vault_, *args, timeout=timeout)

    monkeypatch.setattr(vm, "_git", failing)
    result = runner.invoke(app, ["vault", "maintenance", "--vault", str(vault)])
    assert result.exit_code == 1
    assert "no space left" in result.output


# ----- doctor ---------------------------------------------------------------------------


def test_doctor_is_quiet_on_a_healthy_vault(vault: Path) -> None:
    for name in (".scout-logs", ".scout-cache", ".scout-state"):
        (vault / name).mkdir()
        (vault / name / "a.jsonl").write_text("{}\n", encoding="utf-8")
    assert vm.doctor_warnings(vault) == []


def test_doctor_is_quiet_without_a_git_repository(tmp_path: Path) -> None:
    assert vm.doctor_warnings(tmp_path) == []


def test_doctor_names_the_stale_maintenance_lock(vault: Path) -> None:
    _aged(_objects(vault) / "maintenance.lock", days=120)
    (found,) = vm.doctor_warnings(vault)
    assert "git has stopped packing the vault's history" in found
    assert "scoutctl vault maintenance" in found

    now = datetime.fromtimestamp(time.time() - 121 * DAY, tz=UTC)  # a clock at which the lock is fresh
    assert vm.doctor_warnings(vault, now=now) == []


def test_doctor_warns_past_the_loose_object_threshold(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vm, "LOOSE_OBJECTS_WARN", 2)
    (found,) = vm.doctor_warnings(vault)
    assert found.startswith("the vault's git store holds more than 2 loose objects")
    assert "scoutctl vault maintenance" in found


def test_doctor_warning_text_holds_still_while_the_count_stays_in_its_band(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reviewed warning is matched by its text (scout.doctor_triage), so the text can't carry the exact count."""
    monkeypatch.setattr(vm, "LOOSE_OBJECTS_WARN", 2)
    first = vm.doctor_warnings(vault)
    assert vm.measure(vault).loose_objects == 3
    (vault / "more.md").write_text("two\n", encoding="utf-8")
    _git(vault, "add", "more.md")  # a fourth loose object: still between 2 and 4
    assert vm.measure(vault).loose_objects == 4
    assert vm.doctor_warnings(vault) == first
    _git(vault, "commit", "-q", "-m", "second")  # two more: past 4
    assert vm.doctor_warnings(vault) != first
    assert "more than 4 loose objects" in vm.doctor_warnings(vault)[0]


def test_doctor_warns_when_a_state_folder_outgrows_its_threshold(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    limit = 64 * 1024  # well over what a folder holding one small file takes on any filesystem
    monkeypatch.setattr(
        vm, "STATE_DIR_WARN_BYTES", dict.fromkeys((".scout-logs", ".scout-cache", ".scout-state"), limit)
    )
    (vault / ".scout-cache" / "sub").mkdir(parents=True)
    (vault / ".scout-cache" / "sub" / "big.jsonl").write_bytes(os.urandom(5 * limit))
    (vault / ".scout-cache" / "small.json").write_bytes(b"x" * 10)
    (vault / ".scout-logs").mkdir()
    (vault / ".scout-logs" / "run.log").write_bytes(b"x" * 10)

    (found,) = vm.doctor_warnings(vault)

    # Sizes are what the files take on disk, which depends on the filesystem's block size: only the shape is fixed.
    assert re.match(r"\.scout-cache holds more than \d+\.\d KB \(largest: sub\)\. ", found), found


def test_doctor_warns_about_many_missing_worktrees(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vm, "MISSING_WORKTREES_WARN", 2)
    for name in ("a", "b", "c"):
        shutil.rmtree(_worktree(vault, name))
    (found,) = vm.doctor_warnings(vault)
    assert found.startswith("more than 2 worktree records point at folders that are gone")
    assert "scoutctl vault maintenance" in found


def test_band_doubles_from_the_threshold() -> None:
    assert vm.band(5, 10) is None
    assert vm.band(10, 10) is None
    assert vm.band(11, 10) == 10
    assert vm.band(20, 10) == 10
    assert vm.band(21, 10) == 20
    assert vm.band(85, 10) == 80


def test_run_doctor_carries_the_store_warnings(vault: Path) -> None:
    from scout.scripts.bootstrap_doctor import run_doctor

    _aged(_objects(vault) / "maintenance.lock", days=120)
    report = run_doctor(vault=vault, check_jobs=False, home=vault.parent)
    assert any("scoutctl vault maintenance" in w for w in report.warnings)


def test_run_doctor_survives_a_bug_in_the_store_checks(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts.bootstrap_doctor import run_doctor

    def boom(*_a: object, **_k: object) -> list[str]:
        raise RuntimeError("boom")

    monkeypatch.setattr(vm, "doctor_warnings", boom)
    report = run_doctor(vault=vault, check_jobs=False, home=vault.parent)
    assert any("could not check the size of the vault's git store" in n and "boom" in n for n in report.notes)
