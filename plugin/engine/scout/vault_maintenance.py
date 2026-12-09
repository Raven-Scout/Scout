"""Upkeep of the vault's own git store: ``scoutctl vault maintenance`` and the doctor's size checks (#923).

Scout commits to the vault many times a day, and git is meant to keep up on its own: after a commit it starts
``git maintenance run --auto``, which packs the loose objects once there are enough of them. That command takes
``objects/maintenance.lock`` first and, when the file is already there, **exits 0 without a word**. The lock is
an empty file with no owner recorded in it, so git can never tell a live one from one a killed process left
behind. One such leftover therefore switches a repository's upkeep off for good: every commit adds loose objects
and nothing ever packs them (seen on a long-running vault: tens of thousands of loose objects, gigabytes, beside
a pack of a few megabytes, with the lock some months old and no ``gc.*`` setting anywhere).

:func:`run` does what git would have done, and removes what stops it:

- removes ``objects/maintenance.lock`` when it is more than a day old (no maintenance takes a day; a newer one
  is left alone, git's own may be running);
- removes ``tmp_obj_*`` files more than a day old (an object a killed git process was still writing; a newer
  one may belong to a live process);
- runs ``git worktree prune``, which drops only the records of worktrees whose folder is gone, and keeps a
  locked one;
- runs ``git gc --auto`` in the foreground: git's own thresholds and its own two-week grace for unreachable
  objects, never ``--prune=now`` or ``--aggressive``.

It refuses while a run holds the vault's session lock. It doesn't take that lock itself: git's packing is safe
beside commits, and holding the lock for a first, long pack would make the scheduler skip a run.

:func:`doctor_warnings` is the read-only half ``scoutctl bootstrap doctor`` calls: the stale lock, the loose
object count, missing worktrees, and the size of ``.scout-logs``, ``.scout-cache`` and ``.scout-state``. It
starts no process. A warning's text carries the doubling band a figure is in (``more than 20,000``), never the
figure, so an owner's review of it (:mod:`scout.doctor_triage` matches the text) holds until the next doubling.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from scout.plural import count
from scout.scripts.bootstrap_lock import is_lock_held_by_live_pid

SCHEMA_VERSION = 1
SESSION_LOCK = Path(".scout-logs") / ".scout-session.lock"
MAINTENANCE_LOCK = "maintenance.lock"
TEMP_PREFIX = "tmp_obj_"
# Older than this, a temp object or a maintenance lock was left by a process that is gone.
STALE_AFTER_S = 24 * 3600
GC_TIMEOUT_S = 30 * 60
GIT_TIMEOUT_S = 60
_TIMED_OUT, _NOT_STARTED = 124, 127
# git's own defaults (git-config(1)): it packs past about gc.auto loose objects or gc.autoPackLimit packs.
GC_AUTO_DEFAULT = 6700
GC_AUTO_PACK_LIMIT_DEFAULT = 50
# What points a git call at some other repository than the folder it is run in (a hook's environment).
_REPO_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")

# The doctor's thresholds. Loose objects: three times what git lets pile up when its packing works.
LOOSE_OBJECTS_WARN = 20_000
MISSING_WORKTREES_WARN = 10
STATE_DIR_WARN_BYTES: dict[str, int] = {
    ".scout-logs": 200 * 1024**2,
    ".scout-cache": 200 * 1024**2,
    ".scout-state": 50 * 1024**2,
}


class MaintenanceError(Exception):
    """Maintenance can't run here now: a run is live, or the vault is not a git repository."""


@dataclass(frozen=True)
class StoreCounts:
    loose_objects: int
    loose_bytes: int
    packs: int
    pack_bytes: int
    temp_files: int
    stale_temp_files: int
    worktrees: int
    missing_worktrees: int
    stale_maintenance_lock: bool


@dataclass(frozen=True)
class Action:
    id: str  # "maintenance_lock" | "temp_files" | "worktrees" | "gc"
    summary: str
    changed: bool  # something was changed; in a dry run, would be
    failed: bool = False


@dataclass(frozen=True)
class Report:
    dry_run: bool
    before: StoreCounts
    after: StoreCounts | None  # None in a dry run
    actions: tuple[Action, ...]

    @property
    def ok(self) -> bool:
        return not any(a.failed for a in self.actions)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "ok": self.ok,
            "dry_run": self.dry_run,
            "before": asdict(self.before),
            "after": asdict(self.after) if self.after is not None else None,
            "actions": [asdict(a) for a in self.actions],
        }

    def render(self) -> str:
        rows = (
            ("loose objects", lambda c: f"{c.loose_objects:,}"),
            ("loose size", lambda c: human_size(c.loose_bytes)),
            ("packs", lambda c: f"{c.packs:,}"),
            ("pack size", lambda c: human_size(c.pack_bytes)),
            ("temp files", lambda c: f"{c.temp_files:,}"),
            ("worktree records", lambda c: f"{c.worktrees:,}"),
        )
        after = self.after
        out = ["vault maintenance" + (" (dry run: nothing was changed)" if self.dry_run else "")]
        out.append(f"{'':<18}{'before':>12}" + (f"{'after':>12}" if after is not None else ""))
        for label, show in rows:
            out.append(f"{label:<18}{show(self.before):>12}" + (f"{show(after):>12}" if after is not None else ""))
        out.extend(f"- {a.summary}" for a in self.actions)
        if not any(a.changed or a.failed for a in self.actions):
            out.append("nothing to do" if self.dry_run else "nothing needed doing")
        return "\n".join(out)


# ----- measuring ------------------------------------------------------------------------


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    size = float(n)
    for unit in ("KB", "MB", "GB"):
        size /= 1024
        if size < 1024 or unit == "GB":
            return f"{size:.1f} {unit}"
    raise AssertionError("unreachable")  # pragma: no cover


def band(n: int, threshold: int) -> int | None:
    """The largest of ``threshold``, twice it, four times it… that ``n`` is past; None at or under ``threshold``."""
    if n <= threshold:
        return None
    step = threshold
    while n > step * 2:
        step *= 2
    return step


def _on_disk(st: os.stat_result) -> int:
    """What the file takes on disk, as ``du`` and ``git count-objects`` count it."""
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


def _entries(folder: Path) -> Iterator[os.DirEntry[str]]:
    try:
        with os.scandir(folder) as it:
            yield from it
    except OSError:
        return


def _is_fanout(name: str) -> bool:
    return len(name) == 2 and all(c in "0123456789abcdef" for c in name)


def _is_object(name: str) -> bool:
    return len(name) in (38, 62) and all(c in "0123456789abcdef" for c in name)


def _temp_files(objects: Path) -> list[tuple[Path, float]]:
    """Every ``tmp_obj_*`` in the object store (its top folder and the 256 below it), with when it was written."""
    found: list[tuple[Path, float]] = []
    for entry in _entries(objects):
        inner = _entries(Path(entry.path)) if _is_fanout(entry.name) else iter((entry,))
        for f in inner:
            if f.name.startswith(TEMP_PREFIX):
                with contextlib.suppress(OSError):
                    found.append((Path(f.path), f.stat(follow_symlinks=False).st_mtime))
    return found


def _loose(objects: Path, *, sizes: bool) -> tuple[int, int]:
    n = size = 0
    for entry in _entries(objects):
        if not _is_fanout(entry.name):
            continue
        for f in _entries(Path(entry.path)):
            if _is_object(f.name):
                n += 1
                if sizes:
                    with contextlib.suppress(OSError):
                        size += _on_disk(f.stat(follow_symlinks=False))
    return n, size


def _packs(objects: Path) -> tuple[int, int]:
    n = size = 0
    for f in _entries(objects / "pack"):
        n += f.name.endswith(".pack")
        with contextlib.suppress(OSError):
            size += _on_disk(f.stat(follow_symlinks=False))
    return n, size


def _worktree_missing(record: Path) -> bool:
    """Would ``git worktree prune`` drop this record: its folder is gone and it isn't locked."""
    if (record / "locked").exists():
        return False
    try:
        target = (record / "gitdir").read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return True
    if not target:
        return True
    path = Path(target)
    return not (path if path.is_absolute() else record / path).exists()


def _lock_age(objects: Path, now: float) -> float | None:
    """Seconds since git's maintenance lock was made; None when there is none."""
    try:
        return now - (objects / MAINTENANCE_LOCK).stat().st_mtime
    except OSError:
        return None


def _plain_git_dir(vault: Path) -> Path | None:
    """The vault's ``.git`` folder, found without starting git; None when the vault isn't a plain repository."""
    git_dir = vault / ".git"
    return git_dir if (git_dir / "objects").is_dir() else None


def measure(vault: Path, *, now: float | None = None, git_dir: Path | None = None, sizes: bool = True) -> StoreCounts:
    """Count what is in the vault's git store. Read-only, and starts no process."""
    git_dir = git_dir or _plain_git_dir(vault)
    if git_dir is None:
        raise MaintenanceError(f"not a git repository: {vault}")
    clock = time.time() if now is None else now
    objects = git_dir / "objects"
    loose, loose_bytes = _loose(objects, sizes=sizes)
    packs, pack_bytes = _packs(objects)
    temps = _temp_files(objects)
    records = [Path(e.path) for e in _entries(git_dir / "worktrees") if e.is_dir(follow_symlinks=False)]
    lock_age = _lock_age(objects, clock)
    return StoreCounts(
        loose_objects=loose,
        loose_bytes=loose_bytes,
        packs=packs,
        pack_bytes=pack_bytes,
        temp_files=len(temps),
        stale_temp_files=sum(clock - mtime > STALE_AFTER_S for _, mtime in temps),
        worktrees=len(records),
        missing_worktrees=sum(_worktree_missing(r) for r in records),
        stale_maintenance_lock=lock_age is not None and lock_age > STALE_AFTER_S,
    )


# ----- the command ----------------------------------------------------------------------


def _git(vault: Path, *args: str, timeout: float = GIT_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    """Run git in the vault. A git that can't be started or doesn't finish comes back as a failed result."""
    env = {k: v for k, v in os.environ.items() if k not in _REPO_ENV}
    env["LC_ALL"] = "C"  # the "Removing worktrees/…" lines are counted below
    argv = ["git", "-C", str(vault), *args]
    try:
        return subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, _TIMED_OUT, "", f"did not finish in {_minutes(timeout)}")
    except OSError as e:
        return subprocess.CompletedProcess(argv, _NOT_STARTED, "", str(e))


def _minutes(seconds: float) -> str:
    return count(max(1, round(seconds / 60)), "minute")


def _why(done: subprocess.CompletedProcess[str]) -> str:
    lines = [line for line in (done.stderr or done.stdout or "").splitlines() if line.strip()]
    return lines[-1].strip() if lines else f"exit {done.returncode}"


def _git_common_dir(vault: Path) -> Path:
    done = _git(vault, "rev-parse", "--git-common-dir")
    if done.returncode in (_NOT_STARTED, _TIMED_OUT):
        raise MaintenanceError(f"git could not be run: {_why(done)}")
    if done.returncode != 0 or not done.stdout.strip():
        raise MaintenanceError(f"not a git repository: {vault}")
    path = Path(done.stdout.strip())
    return path if path.is_absolute() else vault / path


def _config_int(vault: Path, key: str, default: int) -> int:
    done = _git(vault, "config", "--type=int", "--get", key)  # git refuses a value that isn't a number
    return int(done.stdout.strip()) if done.returncode == 0 else default


def _days(seconds: float) -> str:
    return count(int(seconds // 86400), "day")


def _clear_maintenance_lock(objects: Path, now: float, dry_run: bool) -> Action:
    age = _lock_age(objects, now)
    name = f"objects/{MAINTENANCE_LOCK}"
    if age is None:
        return Action("maintenance_lock", "no git maintenance lock was left behind", False)
    if age <= STALE_AFTER_S:
        return Action(
            "maintenance_lock",
            f"left {name} alone: it is less than a day old, so git's own maintenance may be running",
            False,
        )
    why = f"{name}, {_days(age)} old: while it exists git skips its own maintenance after every commit"
    if dry_run:
        return Action("maintenance_lock", f"would remove the stale {why}", True)
    try:
        (objects / MAINTENANCE_LOCK).unlink(missing_ok=True)
    except OSError as e:
        return Action("maintenance_lock", f"could not remove the stale {name}: {e}", False, failed=True)
    return Action("maintenance_lock", f"removed the stale {why}", True)


def _remove_temp_files(objects: Path, now: float, dry_run: bool) -> Action:
    stale = [path for path, mtime in _temp_files(objects) if now - mtime > STALE_AFTER_S]
    if not stale:
        return Action("temp_files", "no temp files older than a day", False)
    if dry_run:
        return Action("temp_files", f"would remove {count(len(stale), 'temp file')} older than a day", True)
    removed, errors = 0, []
    for path in stale:
        try:
            path.unlink(missing_ok=True)
            removed += 1
        except OSError as e:
            errors.append(str(e))
    summary = f"removed {count(removed, 'temp file')} older than a day"
    if errors:
        summary += f"; could not remove {len(errors)} ({errors[0]})"
    return Action("temp_files", summary, removed > 0, failed=bool(errors))


def _prune_worktrees(vault: Path, dry_run: bool) -> Action:
    done = _git(vault, "worktree", "prune", "--verbose", *(["--dry-run"] if dry_run else []))
    if done.returncode != 0:
        return Action("worktrees", f"git worktree prune failed: {_why(done)}", False, failed=True)
    n = sum(line.startswith("Removing ") for line in (done.stdout + done.stderr).splitlines())
    if not n:
        return Action("worktrees", "no worktree records point at a folder that is gone", False)
    verb = "would prune" if dry_run else "pruned"
    whose = "whose folder is gone" if n == 1 else "whose folders are gone"
    return Action("worktrees", f"{verb} {count(n, 'worktree record')} {whose}", True)


def _gc_thresholds(vault: Path) -> tuple[int, int]:
    return (
        _config_int(vault, "gc.auto", GC_AUTO_DEFAULT),
        _config_int(vault, "gc.autoPackLimit", GC_AUTO_PACK_LIMIT_DEFAULT),
    )


def _gc_plan(vault: Path, before: StoreCounts) -> Action:
    """A dry run's guess at ``git gc --auto``, from git's documented thresholds (git itself estimates the count)."""
    auto, pack_limit = _gc_thresholds(vault)
    if auto <= 0:
        return Action("gc", "git's automatic packing is switched off in this repository (gc.auto is 0)", False)
    if before.loose_objects > auto:
        why = f"{before.loose_objects:,} loose objects, and git packs past about {auto:,}"
    elif 0 < pack_limit < before.packs:
        why = f"{before.packs:,} packs, and git joins them past {pack_limit:,}"
    else:
        return Action(
            "gc",
            f"`git gc --auto` has nothing to pack yet ({before.loose_objects:,} loose objects; "
            f"git packs past about {auto:,})",
            False,
        )
    return Action("gc", f"would run `git gc --auto`: {why}", True)


def _gc(vault: Path, timeout: float) -> subprocess.CompletedProcess[str]:
    # In the foreground, so the counts reported afterwards are the finished pack's. Never --prune=now (an object
    # a live process just wrote can be unreachable for a moment) and never --aggressive.
    return _git(
        vault, "-c", "gc.autoDetach=false", "-c", "maintenance.autoDetach=false", "gc", "--auto", timeout=timeout
    )


def _gc_result(vault: Path, done: subprocess.CompletedProcess[str], before: StoreCounts, after: StoreCounts) -> Action:
    if done.returncode == _TIMED_OUT:
        return Action("gc", f"`git gc --auto` {_why(done)}; run this again later", False, failed=True)
    if done.returncode != 0:
        return Action("gc", f"`git gc --auto` failed: {_why(done)}", False, failed=True)
    packed = before.loose_objects - after.loose_objects
    if packed > 0 or after.packs != before.packs:
        return Action("gc", f"`git gc --auto` packed {count(max(packed, 0), 'loose object')}", True)
    auto, _ = _gc_thresholds(vault)
    limit = f"git packs past about {auto:,}" if auto > 0 else "gc.auto is 0, so git never packs here"
    return Action("gc", f"`git gc --auto` had nothing to pack ({before.loose_objects:,} loose objects; {limit})", False)


def run(vault: Path, *, dry_run: bool = False, now: float | None = None, gc_timeout_s: float = GC_TIMEOUT_S) -> Report:
    """Do (or, in a dry run, describe) the vault's git upkeep. Raises :class:`MaintenanceError` when refused."""
    if is_lock_held_by_live_pid(vault / SESSION_LOCK):
        raise MaintenanceError("refused: a Scout run holds the vault's lock; try again when it has finished")
    git_dir = _git_common_dir(vault)
    objects = git_dir / "objects"
    clock = time.time() if now is None else now
    before = measure(vault, now=clock, git_dir=git_dir)
    actions = [
        _clear_maintenance_lock(objects, clock, dry_run),
        _remove_temp_files(objects, clock, dry_run),
        _prune_worktrees(vault, dry_run),
    ]
    if dry_run:
        return Report(dry_run=True, before=before, after=None, actions=(*actions, _gc_plan(vault, before)))
    done = _gc(vault, gc_timeout_s)
    after = measure(vault, now=clock, git_dir=git_dir)
    return Report(dry_run=False, before=before, after=after, actions=(*actions, _gc_result(vault, done, before, after)))


# ----- doctor ---------------------------------------------------------------------------


def _dir_size(folder: Path) -> tuple[int, str | None]:
    """What ``folder`` takes on disk, and the name of the entry directly in it that takes the most."""
    total, largest, largest_size = 0, None, -1
    for top in _entries(folder):
        size, pending = 0, [top]
        while pending:
            entry = pending.pop()
            with contextlib.suppress(OSError):
                size += _on_disk(entry.stat(follow_symlinks=False))
                if entry.is_dir(follow_symlinks=False):
                    pending.extend(_entries(Path(entry.path)))
        total += size
        if size > largest_size:
            largest, largest_size = top.name, size
    return total, largest


FIX = "run `scoutctl vault maintenance` (add --dry-run to see what it would do first)"


def doctor_warnings(vault: Path, *, now: datetime | None = None) -> list[str]:
    """Doctor warnings about the vault's git store and Scout's own state folders. Read-only; starts no process."""
    clock = now.timestamp() if now is not None else time.time()
    out: list[str] = []
    git_dir = _plain_git_dir(vault)
    if git_dir is not None:
        counts = measure(vault, now=clock, git_dir=git_dir, sizes=False)
        if counts.stale_maintenance_lock:
            out.append(
                "git has stopped packing the vault's history: an interrupted git process left its maintenance "
                f"lock behind (.git/objects/{MAINTENANCE_LOCK}, more than a day old), and while it exists git "
                f"skips its own clean-up after every commit, so the store only grows — {FIX}"
            )
        if (past := band(counts.loose_objects, LOOSE_OBJECTS_WARN)) is not None:
            out.append(
                f"the vault's git store holds more than {past:,} loose objects (git packs them past about "
                f"{GC_AUTO_DEFAULT:,} when its own maintenance works), which slows every git call there — {FIX}"
            )
        if (past := band(counts.missing_worktrees, MISSING_WORKTREES_WARN)) is not None:
            out.append(f"more than {past:,} worktree records point at folders that are gone — {FIX}")
    for name, limit in STATE_DIR_WARN_BYTES.items():
        size, largest = _dir_size(vault / name)
        if (past := band(size, limit)) is not None:
            out.append(
                f"{name} holds more than {human_size(past)} (largest: {largest}). Nothing trims this folder on "
                "its own: if that entry keeps growing, report it as a bug"
            )
    return out
