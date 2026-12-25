"""``scoutctl vault maintenance`` and the doctor's store-size checks (#923).

Every repository here is made in a temp directory. Auto-maintenance is off in each one, so no detached
``git maintenance run --auto`` (git 2.47+) is left running when pytest removes the directory.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import time
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import vault_maintenance as vm
from scout.cli import app
from tests._waits import has_text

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


def _refusing_unlink(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Make removing the file called ``name`` fail the way the system does: an error that carries the full path."""
    real = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == name:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)


def _git_failing(monkeypatch: pytest.MonkeyPatch, word: str, stderr: str, code: int = 128) -> None:
    """Make the git call whose arguments include ``word`` fail with ``stderr``."""
    real = vm._git

    def failing(vault_: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        if word in args:
            return subprocess.CompletedProcess(["git", *args], code, "", stderr)
        return real(vault_, *args, timeout=timeout)

    monkeypatch.setattr(vm, "_git", failing)


def _gc_failing_with_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: bytes) -> None:
    """Put a ``git`` first on PATH that is the real one except for ``gc``: there it writes these bytes to stderr
    and exits 128. Unlike :func:`_git_failing`, the message reaches the report the way git's own does: as bytes
    that maintenance has to turn into text."""
    real = shutil.which("git")
    assert real
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    said = tmp_path / "gc.stderr"
    said.write_bytes(stderr)
    script = bin_dir / "git"
    script.write_text(
        "#!/bin/sh\n"
        'for a in "$@"; do\n'
        '  if [ "$a" = gc ]; then\n'
        f'    cat "{said}" >&2\n'
        "    exit 128\n"
        "  fi\n"
        "done\n"
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def _no_path(report: vm.Report, *roots: Path) -> None:
    for text in (json.dumps(report.to_dict()), report.render()):
        for root in roots:
            assert str(root) not in text, text


def _hanging_gc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ignores_term: bool = False) -> Path:
    """Put a ``git`` first on PATH that is the real one except for ``gc``: there it starts a child, as a long pack
    does, writes the child's pid to the returned file and never finishes. ``ignores_term``: neither it nor the
    child ends when asked to."""
    real = shutil.which("git")
    assert real
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    pid_file = tmp_path / "child.pid"
    script = bin_dir / "git"
    script.write_text(
        "#!/bin/sh\n"
        'for a in "$@"; do\n'
        '  if [ "$a" = gc ]; then\n' + ("    trap '' TERM\n" if ignores_term else "") + "    sleep 300 &\n"
        f'    echo $! > "{pid_file}.new" && mv "{pid_file}.new" "{pid_file}"\n'
        "    wait\n"
        "    exit 0\n"
        "  fi\n"
        "done\n"
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return pid_file


def _gone(pid: int, within_s: float = 10.0) -> bool:
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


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
    with pytest.raises(vm.MaintenanceError, match="not a git repository") as refused:
        vm.run(plain)
    assert str(tmp_path) not in str(refused.value)


def test_measure_refuses_a_folder_that_is_no_repository(tmp_path: Path) -> None:
    with pytest.raises(vm.MaintenanceError, match="not a git repository") as refused:
        vm.measure(tmp_path)
    assert str(tmp_path) not in str(refused.value)


def test_a_vault_inside_another_repository_never_reaches_the_outer_one(vault: Path) -> None:
    """A vault with no ``.git`` of its own, in a folder some other repository tracks (dotfiles kept in the home
    folder): git would climb to that repository, and every step would then run on it."""
    lock = _aged(_objects(vault) / "maintenance.lock", days=120)
    stale = _aged(_objects(vault) / "ab" / "tmp_obj_old", days=3)
    gone = _worktree(vault, "gone")
    shutil.rmtree(gone)
    inner = vault / "notes"
    inner.mkdir()

    for dry_run in (True, False):
        with pytest.raises(vm.MaintenanceError, match="not a git repository of its own"):
            vm.run(inner, dry_run=dry_run)

    assert lock.exists() and stale.exists()
    assert (vault / ".git" / "worktrees" / "gone").is_dir()


def test_a_colon_in_the_parent_folders_name_does_not_open_the_way_to_the_outer_repository(tmp_path: Path) -> None:
    """git splits ``GIT_CEILING_DIRECTORIES`` on ``:``, so a parent folder with a colon in its name is no ceiling
    at all. The vault must still be the top of the repository git finds."""
    outer = tmp_path / "work: notes"
    outer.mkdir()
    _git(outer, "init", "-q", "-b", "main")
    _git(outer, "config", "maintenance.auto", "false")
    lock = _aged(_objects(outer) / "maintenance.lock", days=120)
    stale = _aged(_objects(outer) / "ab" / "tmp_obj_old", days=3)
    inner = outer / "vault"
    inner.mkdir()

    for dry_run in (True, False):
        with pytest.raises(vm.MaintenanceError, match="not a git repository of its own") as refused:
            vm.run(inner, dry_run=dry_run)
        assert str(tmp_path) not in str(refused.value)

    assert lock.exists() and stale.exists()


def test_a_vault_with_an_empty_git_folder_inside_another_repository_is_refused(tmp_path: Path) -> None:
    """A ``.git`` that is no repository (an empty folder) does not stop git either: it climbs past it."""
    outer = tmp_path / "work: notes"
    outer.mkdir()
    _git(outer, "init", "-q", "-b", "main")
    _git(outer, "config", "maintenance.auto", "false")
    stale = _aged(_objects(outer) / "ab" / "tmp_obj_old", days=3)
    inner = outer / "vault"
    (inner / ".git").mkdir(parents=True)

    with pytest.raises(vm.MaintenanceError, match="not a git repository of its own"):
        vm.run(inner)

    assert stale.exists()


def test_a_top_folder_that_cannot_be_compared_with_the_vault_is_refused(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gone(_a: object, _b: object) -> bool:
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(vault))

    monkeypatch.setattr(os.path, "samefile", gone)
    with pytest.raises(vm.MaintenanceError, match="not a git repository of its own") as refused:
        vm.run(vault)
    assert str(vault) not in str(refused.value)


def test_a_vault_reached_through_a_symlink_is_still_its_own_repository(vault: Path) -> None:
    link = vault.parent / "link"
    link.symlink_to(vault, target_is_directory=True)
    stale = _aged(_objects(vault) / "ab" / "tmp_obj_old", days=3)
    assert vm.run(link).ok
    assert not stale.exists()


def test_git_takes_no_other_repository_or_settings_from_the_environment(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    monkeypatch.setenv("GIT_ALTERNATE_OBJECT_DIRECTORIES", str(other / ".git" / "objects"))
    monkeypatch.setenv("GIT_NAMESPACE", "elsewhere")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'gc.auto=0'")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "gc.autoPackLimit")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "3")

    env = vm._git_env(vault)

    assert not [k for k in env if k in vm._REPO_ENV or k.startswith("GIT_CONFIG_")]
    assert env["GIT_CEILING_DIRECTORIES"] == str(vault.resolve().parent)
    assert vm._git_common_dir(vault) == vault / ".git"
    assert vm._gc_thresholds(vault) == (vm.GC_AUTO_DEFAULT, vm.GC_AUTO_PACK_LIMIT_DEFAULT)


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
    _refusing_unlink(monkeypatch, "tmp_obj_stuck")
    report = vm.run(vault)

    action = _action(report, "temp_files")
    assert not report.ok and action.failed and action.changed
    assert "removed 1 temp file" in action.summary and "could not remove 1 (Permission denied)" in action.summary
    assert stuck.exists() and not loose.exists()
    _no_path(report, vault)


def test_a_symlinked_object_folder_is_not_cleaned_through(vault: Path, tmp_path: Path) -> None:
    """``objects/xx`` pointing out of the store: what is behind it is not this repository's to delete."""
    outside = tmp_path / "outside"
    theirs = _aged(outside / "tmp_obj_theirs", days=30)
    free = next(n for n in (f"{i:02x}" for i in range(256)) if not (_objects(vault) / n).exists())
    (_objects(vault) / free).symlink_to(outside, target_is_directory=True)

    assert vm.measure(vault).temp_files == 0
    report = vm.run(vault)

    assert theirs.exists()
    assert report.ok and not _action(report, "temp_files").changed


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
    _git_failing(monkeypatch, "worktree", "", code=1)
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
    _refusing_unlink(monkeypatch, "maintenance.lock")
    report = vm.run(vault)
    assert not report.ok
    assert "could not remove the stale objects/maintenance.lock: Permission denied" in report.render()
    _no_path(report, vault)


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
    real = subprocess.Popen

    def recording(argv: list[str], *a: object, **k: object) -> object:
        calls.append(list(argv))
        return real(argv, *a, **k)  # type: ignore[call-overload]

    monkeypatch.setattr(vm.subprocess, "Popen", recording)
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
    _git_failing(monkeypatch, "gc", "fatal: could not write the pack\n")
    report = vm.run(vault)

    assert not report.ok
    assert "could not write the pack" in _action(report, "gc").summary
    assert not stale.exists()
    assert report.after is not None


def test_gits_message_shows_a_path_inside_the_vault_from_its_top(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    link = vault.parent / "link"
    link.symlink_to(vault, target_is_directory=True)
    # git names files by their real path, whichever way the vault was reached
    _git_failing(monkeypatch, "gc", f"fatal: Unable to create '{vault.resolve()}/.git/gc.pid.lock': File exists.\n")

    report = vm.run(link)

    assert "Unable to create '.git/gc.pid.lock': File exists." in _action(report, "gc").summary
    _no_path(report, vault, vault.resolve(), link)


@pytest.mark.parametrize(
    "stderr",
    [
        "fatal: unable to write '/somewhere/else/objects/pack/tmp_pack_x'\n",
        "error: could not lock config file /somewhere/else/.gitconfig: Permission denied\n",
        "fatal: bad alternate: {vault}-old/.git/objects\n",  # a sibling whose name starts like the vault's
        "fatal: unable to read from 'file:///somewhere/else/repo.git'\n",
        "fatal: unable to read from file://host/somewhere/else/repo.git\n",
        "warning: unable to access '~/somewhere/else/attributes': Permission denied\n",
        "warning: unable to access ~alex/somewhere/else/attributes: Permission denied\n",
        "fatal: bad alternate: ../vault-old/somewhere/else/.git/objects\n",
        "fatal: unable to read from 'file://{vault}/../vault-old/somewhere/else'\n",
        # `git gc --auto` runs the user's pre-auto-gc hook, whose output is not git's: no space or quote comes first
        "hook: wrote >/somewhere/else/out\n",
        "hook: sent |/somewhere/else/out\n",
        "hook: alex@/somewhere/else/out\n",
        "hook: {{/somewhere/else/out}}\n",
        "hook: a+/somewhere/else/out\n",
        "hook: */somewhere/else/out\n",
        "hook: !/somewhere/else/out\n",
        "hook: one&/somewhere/else/out\n",
        "hook: wrote >~/somewhere/else/out\n",
        "hook: sent |../vault-old/somewhere/else/out\n",
    ],
)
def test_gits_message_naming_a_path_outside_the_vault_is_not_repeated(
    vault: Path, monkeypatch: pytest.MonkeyPatch, stderr: str
) -> None:
    _git_failing(monkeypatch, "gc", stderr.format(vault=vault))

    report = vm.run(vault)

    summary = _action(report, "gc").summary
    assert not report.ok
    assert "`git gc --auto` failed: exit 128" in summary and "not repeated here" in summary
    assert "/somewhere" not in summary and "-old" not in summary
    _no_path(report, vault)


@pytest.mark.parametrize(
    "stderr",
    [
        "error: unable to write objects/pack/tmp_pack_x and/or notes-old/a.md",
        "fatal: bad object in ./.git/objects/ab/cd // 1/2 packed",
        "error: could not read {vault}/notes/a.b/c_d/e.md",
    ],
)
def test_gits_message_naming_only_paths_inside_the_vault_is_repeated(
    vault: Path, monkeypatch: pytest.MonkeyPatch, stderr: str
) -> None:
    _git_failing(monkeypatch, "gc", stderr.format(vault=vault) + "\n")

    report = vm.run(vault)

    assert stderr.format(vault=vault).replace(f"{vault}/", "") in _action(report, "gc").summary
    _no_path(report, vault)


def _control_characters(text: str) -> list[str]:
    return [c for c in text if unicodedata.category(c) == "Cc"]


@pytest.mark.parametrize(
    "stderr",
    [
        # a hook that prints in bold or colour: the code's last letter must not read as a word the path carries on
        "hook: \x1b[1m/somewhere/else/out\x1b[0m\n",
        "hook: \x1b[38;5;196m/somewhere/else/out\x1b[m\n",
        "hook: \x1b[?25l/somewhere/else/out\n",
        "hook: \x1b[1m~/somewhere/else/out\x1b[0m\n",
        "hook: \x1b[1m../vault-old/somewhere/else/out\x1b[0m\n",
        "hook: \x1b[1m{vault}\x1b[0m-old/somewhere/else/out\n",
        "hook: \x1b[1m/some\x1b[0mwhere/else/out\n",
        "hook: \x1b(B\x1b[m/somewhere/else/out\n",  # what `tput sgr0` prints
        "hook: \x1bM/somewhere/else/out\n",
        "hook: \x9b1m/somewhere/else/out\x9bm\n",  # the one-character form of "\x1b["
        # a code is a break in the text, so what stands before it is not the start of a relative path
        "hook: name\x1b[0m/somewhere/else/out\n",
        "hook: name\x1b[0m~/somewhere/else/out\n",
        # a terminal link shows its text, not its target: here the text is the path
        "hook: \x1b]8;;file:///somewhere/else/out\x1b\\/somewhere/else/out\x1b]8;;\x1b\\\n",
        "hook: \x1b]8;;file:///somewhere/else/out\x07/somewhere/else/out\x1b]8;;\x07\n",
        "hook: \x1b]0;packing\x07/somewhere/else/out\n",
        "hook: \x9d0;packing\x9c/somewhere/else/out\n",
    ],
)
def test_an_escape_code_does_not_get_a_path_outside_the_vault_repeated(
    vault: Path, monkeypatch: pytest.MonkeyPatch, stderr: str
) -> None:
    _git_failing(monkeypatch, "gc", stderr.format(vault=vault))

    report = vm.run(vault)

    summary = _action(report, "gc").summary
    assert "`git gc --auto` failed: exit 128" in summary and "not repeated here" in summary
    assert "/somewhere" not in summary and "/else" not in summary and "-old" not in summary
    assert _control_characters(summary) == []
    _no_path(report, vault)


@pytest.mark.parametrize(
    ("stderr", "shown"),
    [
        ("\x1b[31merror:\x1b[0m could not write the pack\n", "error: could not write the pack"),
        ("\x1b[1;31merror\x1b[m: \x1b[4m{vault}/notes/a.md\x1b[24m is bad\n", "error: notes/a.md is bad"),
        ("error: \x1b[1m{vault}\x1b[0m is locked\n", "error: the vault is locked"),
        ("hook: \x1b[34mnotes/\x1b[0ma.md is bad\n", "hook: notes/a.md is bad"),
        ("hook: \x1b(B\x1b[mcould not pack\n", "hook: could not pack"),
        # a link's target and a window title are not text: neither is repeated, wherever it points
        ("hook: see \x1b]8;;file:///somewhere/else/out\x1b\\the log\x1b]8;;\x1b\\\n", "hook: see the log"),
        ("hook: see \x1b]8;;file:///somewhere/else/out\x07the log\x1b]8;;\x07\n", "hook: see the log"),
        ("\x1b]0;/somewhere/else/out\x07hook: could not pack\n", "hook: could not pack"),
        ("\x1bP/somewhere/else/out\x1b\\hook: could not pack\n", "hook: could not pack"),
        ("hook: could not pack\x1b]8;;file:///somewhere/else/out\n", "hook: could not pack"),  # never closed
        ("hook: could\x07 not\x08 pack\x1b\n", "hook: could not pack"),
        # a code that is cut short, or is no code at all: nothing can say where it ends, so the rest goes with it
        ("hook: could not pack \x1b[1/somewhere/else/out\n", "hook: could not pack"),
        ("hook: could not pack \x1b/somewhere/else/out\n", "hook: could not pack"),
        ("hook: could not pack \x1b[1 /somewhere/else/out\n", "hook: could not pack"),
        ("hook: could not pack \x1b[1;~alex/somewhere/else/out\n", "hook: could not pack"),
        ("hook: could not pack \x1b(~/somewhere/else/out\n", "hook: could not pack"),
        ("hook: could not pack \x1b[1../vault-old/somewhere/else/out\n", "hook: could not pack"),
        # the reset on a line of its own is not the last thing git said
        ("fatal: could not write the pack\n\x1b[0m\n", "fatal: could not write the pack"),
        ("fatal: could not write the pack\n\x1b[0m \x1b(B\n\n", "fatal: could not write the pack"),
    ],
)
def test_escape_codes_are_left_out_of_a_message_that_is_repeated(
    vault: Path, monkeypatch: pytest.MonkeyPatch, stderr: str, shown: str
) -> None:
    _git_failing(monkeypatch, "gc", stderr.format(vault=vault))

    report = vm.run(vault)

    summary = _action(report, "gc").summary
    assert summary == f"`git gc --auto` failed: {shown}"
    _no_path(report, vault)


@pytest.mark.parametrize(
    "stderr",
    [
        # the one-byte form of "\x1b[", as a hook writes it to a terminal that is not in UTF-8: not valid UTF-8
        b"x \x9b1m/somewhere/else/out\n",
        b"hook: \x9b1m~/somewhere/else/out\x9bm\n",
        b"hook: name\x9bm/somewhere/else/out\n",
        b"hook: \x9d8;;file:///somewhere/else/out\x9c/somewhere/else/out\x9d8;;\x9c\n",
        b"hook: caf\xe9 \x9b1m/somewhere/else/out\n",
        b"hook: \xe2\x9b1m/somewhere/else/out\n",  # the byte as the end of a character that is cut short
    ],
)
def test_an_escape_code_written_as_one_byte_does_not_get_a_path_outside_the_vault_repeated(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: bytes
) -> None:
    _gc_failing_with_bytes(tmp_path, monkeypatch, stderr)

    report = vm.run(vault)

    summary = _action(report, "gc").summary
    assert "`git gc --auto` failed: exit 128" in summary and "not repeated here" in summary
    assert "/somewhere" not in summary and "/else" not in summary
    _no_path(report, vault)


@pytest.mark.parametrize(
    ("stderr", "shown"),
    [
        (b"hook: \x9b31mcould not pack\x9bm\n", "hook: could not pack"),
        (b"\x9d0;/somewhere/else/out\x9chook: could not pack\n", "hook: could not pack"),
        (b"\x90/somewhere/else/out\x9chook: could not pack\n", "hook: could not pack"),
        (b"hook: could not pack\x9c\n", "hook: could not pack"),
        # any other byte that is no character stays one mark, as it was: only code starts and ends are read
        (b"hook: could\x85 not\x93 pack\n", "hook: could\ufffd not\ufffd pack"),
        # a file name that is not UTF-8 stays as readable as it was: one mark for each byte that is no character
        (b"error: could not read notes/caf\xe9.md\n", "error: could not read notes/caf\ufffd.md"),
        (b"error: could not read notes/\xff\xfe.md\n", "error: could not read notes/\ufffd\ufffd.md"),
        (
            "error: could not read notes/caf\u00e9 \u2615.md\n".encode(),
            "error: could not read notes/caf\u00e9 \u2615.md",
        ),
    ],
)
def test_bytes_that_are_not_utf8_are_read_as_what_a_terminal_would_make_of_them(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: bytes, shown: str
) -> None:
    _gc_failing_with_bytes(tmp_path, monkeypatch, stderr)

    report = vm.run(vault)

    assert _action(report, "gc").summary == f"`git gc --auto` failed: {shown}"
    for text in (report.render(), json.dumps(report.to_dict(), ensure_ascii=False)):
        text.encode("utf-8")  # nothing in it that cannot be written to a log
    _no_path(report, vault)


_LONG = 50_000
_LINE_OVER_CONTROL = 50  # of the time a plain line as long takes; measured 0.2-2x


@pytest.mark.parametrize(
    "line",
    [
        "~" * _LONG,
        "~:" * (_LONG // 2),
        "x ~" * (_LONG // 3),
        "~a" * (_LONG // 2),
        "/" * _LONG,
        " /" * (_LONG // 2),
        "../" * (_LONG // 3),
        "." * _LONG,
        "a" * _LONG + "/x",
        "\x1b[" + "1" * _LONG,
        "\x1b[" * (_LONG // 2),
        "\x9b" * _LONG,
        "\x1b]" * (_LONG // 2),
        "\x1b[1m" * (_LONG // 4),
        "\x1b" + " " * _LONG,
        "{vault} " * (_LONG // 50),
        "{vault}" * (_LONG // 50),
    ],
    ids=lambda line: repr(line[:12]),
)
def test_a_very_long_line_is_read_in_time_that_grows_with_its_length(vault: Path, line: str) -> None:
    """Reading the message comes after git has ended, so no timeout covers it, and the run's lock is held
    throughout. Read one start at a time, 50,000 "~" took about 20 seconds; read once through, a line of this
    length takes a few milliseconds. The patterns run in the C regex engine, where no step can be counted, so the
    line is timed against a control on the same runner: a line of plain letters as long, which every pattern
    reads once through, rereading or not. On a dev Mac each line costs 0.2-2x the control; the ceiling is far
    from that and from the thousands of times a reread costs. It is CPU time, and a loaded runner slows both alike,
    so neither a slow nor a busy machine fails it."""
    text = line.format(vault=vault)
    done = subprocess.CompletedProcess(["git", "gc"], 128, "", text + "\n")
    control = subprocess.CompletedProcess(["git", "gc"], 128, "", "a" * len(text) + "\n")

    def cpu_seconds(message: subprocess.CompletedProcess[str]) -> float:
        started = time.process_time()
        vm._why(message, vault)
        return time.process_time() - started

    control_s = max(min(cpu_seconds(control) for _ in range(5)), 0.001)  # a floor, should a clock tick be coarse
    tries = []
    for _ in range(5):  # best of five, stopping at the first under the ceiling: a spike only slows one
        tries.append(cpu_seconds(done))
        if not _LINE_OVER_CONTROL * control_s <= tries[-1] < 10 * _LINE_OVER_CONTROL * control_s:
            break  # under the ceiling, or so far over it that no spike explains it
    print(f"\nline {min(tries) * 1e3:.2f} ms, control {control_s * 1e3:.2f} ms ({min(tries) / control_s:.1f}x)")
    assert min(tries) < _LINE_OVER_CONTROL * control_s, (
        f"the line took {min(tries):.3f}s, over {_LINE_OVER_CONTROL}x the {control_s:.4f}s control"
    )


def test_a_message_of_only_escape_codes_leaves_the_exit_code(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _git_failing(monkeypatch, "gc", "\x1b[1m\x1b[0m\n\x1b]0;/somewhere/else/out\x07\n")

    report = vm.run(vault)

    assert _action(report, "gc").summary == "`git gc --auto` failed: exit 128"


def test_a_gc_that_outlives_its_timeout_is_stopped_with_what_it_started(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """gc's work is done by processes it starts (repack, pack-objects): stopping only gc would leave them packing."""
    pid_file = _hanging_gc(tmp_path, monkeypatch)

    report = vm.run(vault, gc_timeout_s=3)

    child = int(pid_file.read_text(encoding="utf-8"))
    try:
        assert not report.ok
        assert "did not finish" in _action(report, "gc").summary
        assert _gone(child)
    finally:
        with contextlib.suppress(OSError):
            os.kill(child, signal.SIGKILL)


def test_a_gc_that_will_not_stop_when_asked_is_killed_with_what_it_started(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = _hanging_gc(tmp_path, monkeypatch, ignores_term=True)
    monkeypatch.setattr(vm, "STOP_GRACE_S", 0.5)

    report = vm.run(vault, gc_timeout_s=3)

    child = int(pid_file.read_text(encoding="utf-8"))
    try:
        assert not report.ok
        assert _gone(child)
    finally:
        with contextlib.suppress(OSError):
            os.kill(child, signal.SIGKILL)


def test_an_interrupted_gc_is_stopped_with_what_it_started(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """git runs in its own process group, so Ctrl-C reaches only this command: it has to take git down itself."""
    pid_file = _hanging_gc(tmp_path, monkeypatch)
    real = subprocess.Popen.communicate

    def interrupted(self: subprocess.Popen[str], *a: object, **k: object) -> object:
        if "gc" not in self.args:  # type: ignore[operator]
            return real(self, *a, **k)  # type: ignore[arg-type]
        deadline = time.monotonic() + 10
        while not has_text(pid_file) and time.monotonic() < deadline:
            time.sleep(0.02)
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "communicate", interrupted)
    with pytest.raises(KeyboardInterrupt):
        vm.run(vault)

    child = int(pid_file.read_text(encoding="utf-8"))
    try:
        assert _gone(child)
    finally:
        with contextlib.suppress(OSError):
            os.kill(child, signal.SIGKILL)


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
    _git_failing(monkeypatch, "gc", "fatal: no space left\n")
    result = runner.invoke(app, ["vault", "maintenance", "--vault", str(vault)])
    assert result.exit_code == 1
    assert "no space left" in result.output


def test_cli_names_no_path_when_the_folder_is_no_repository(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    as_text = runner.invoke(app, ["vault", "maintenance", "--vault", str(plain)])
    as_json = runner.invoke(app, ["vault", "maintenance", "--vault", str(plain), "--json"])
    assert as_text.exit_code == 1 and as_json.exit_code == 1
    assert "not a git repository" in as_text.stderr
    assert "not a git repository" in json.loads(as_json.stdout)["error"]
    assert str(tmp_path) not in as_text.output + as_json.output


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
    assert re.match(r"\.scout-cache holds more than \d+\.\d KB\. ", found), found
    assert "sub" not in found and "big" not in found  # no entry's name: it would change the text, and it is the owner's

    # Which entry is the largest changes from day to day (a dated log); the text a review is matched by must not.
    shutil.rmtree(vault / ".scout-cache" / "sub")
    (vault / ".scout-cache" / "other.jsonl").write_bytes(os.urandom(5 * limit))
    assert vm.doctor_warnings(vault) == [found]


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
