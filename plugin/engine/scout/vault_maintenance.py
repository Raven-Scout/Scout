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

It works only on the vault's own repository. git is kept from climbing to a repository that merely contains the
vault's folder (dotfiles tracked from the home folder) and from taking another one, or settings, from the
environment; a fan-out folder that is a symlink is not cleaned through. Nothing it prints or puts in ``--json``
names a path outside the vault: one inside it is shown from the vault's top, and a message of git's that names
any other is replaced by the exit code.

It works only on the repository whose top folder is the vault: the first git call asks git where that top is.

The schedule tick starts it about once a week (``scoutctl vault maintenance --scheduled``; see "the weekly run"
below): a git job in its own process, never a session. :func:`due` says when, and ``.scout-logs/
vault-maintenance.json`` records what became of each try. The command run by hand reads and writes none of that.

:func:`doctor_warnings` is the read-only half ``scoutctl bootstrap doctor`` calls: the stale lock, the loose
object count, missing worktrees, the size of ``.scout-logs``, ``.scout-cache`` and ``.scout-state``, and a
weekly run that failed. It starts no process. A warning's text carries the doubling band a figure is in
(``more than 20,000``), never the figure, so an owner's review of it (:mod:`scout.doctor_triage` matches the
text) holds until the next doubling.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import signal
import stat
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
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
# How long a stopped git gets to remove its own lock and temp files before it is killed.
STOP_GRACE_S = 10
# What points a git call at some other repository, object store or ref namespace than the folder it is run in,
# or hands it settings from outside the repository's own config (a hook's environment). The same names
# scout.sandbox.integrity drops; its runner is not reused, since it also hides .git/shallow, which gc must see.
_REPO_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_PARAMETERS",
)
_CONFIG_ENV_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
NOT_A_REPOSITORY = (
    "not a git repository of its own: the vault's folder has no .git (pass --vault, or set SCOUT_DATA_DIR, "
    "if this is the wrong folder)"
)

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


class RunInProgress(MaintenanceError):
    """A Scout run holds the vault's session lock. Nothing is wrong: the weekly run tries again later."""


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
        inner: Iterator[os.DirEntry[str]] = iter((entry,))
        if _is_fanout(entry.name):
            # Not through a symlink: what it points at is outside this store, and not this command's to delete.
            inner = _entries(Path(entry.path)) if entry.is_dir(follow_symlinks=False) else iter(())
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
        raise MaintenanceError(NOT_A_REPOSITORY)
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


def _git_env(vault: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _REPO_ENV and not k.startswith(_CONFIG_ENV_PREFIXES)}
    env["LC_ALL"] = "C"  # the "Removing worktrees/…" lines are counted below
    # Only the vault's own repository: git stops here instead of climbing to one that contains the vault's folder.
    env["GIT_CEILING_DIRECTORIES"] = str(Path(os.path.realpath(vault)).parent)
    return env


def _stop_group(proc: subprocess.Popen[str]) -> None:
    """Stop git and what it started (gc's repack and pack-objects). Asked first, so git removes its own lock and
    temp files; killed after :data:`STOP_GRACE_S`."""
    with contextlib.suppress(OSError):
        os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=STOP_GRACE_S)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=STOP_GRACE_S)
    for pipe in filter(None, (proc.stdout, proc.stderr)):
        pipe.close()


# A byte of git's output that is not UTF-8, as ``surrogateescape`` hands it over, and the seven of them that a
# terminal not in UTF-8 takes for the start or the end of an escape code: "\x9b" is its "\x1b[".
_NOT_UTF8 = re.compile(r"[\udc80-\udcff]")
_ONE_BYTE_CODES = frozenset("\udc90\udc98\udc9b\udc9c\udc9d\udc9e\udc9f")


def _as_text(decoded: str) -> str:
    r"""Git's output with each byte that was not UTF-8 put right. One that starts or ends an escape code becomes
    the control character it stands for, so :data:`_ESCAPES` sees the code: read as "\ufffd" like the rest,
    "\x9b1m/…" was a "1m" glued to a path. Any other becomes "\ufffd", so a file name in another encoding
    reads as it always did, and nothing is left that could not be written to a log."""
    return _NOT_UTF8.sub(lambda m: chr(ord(m[0]) - 0xDC00) if m[0] in _ONE_BYTE_CODES else "\ufffd", decoded)


def _git(vault: Path, *args: str, timeout: float = GIT_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    """Run git in the vault. A git that can't be started or doesn't finish comes back as a failed result."""
    argv = ["git", "-C", str(vault), *args]
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="surrogateescape",  # which bytes were not UTF-8 is kept for `_as_text`
            env=_git_env(vault),
            start_new_session=True,  # its own process group, so stopping it stops what it started too
        )
    except OSError as e:
        return subprocess.CompletedProcess(argv, _NOT_STARTED, "", _os_reason(e))
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop_group(proc)
        return subprocess.CompletedProcess(argv, _TIMED_OUT, "", f"did not finish in {_minutes(timeout)}")
    except BaseException:
        # Ctrl-C reaches only this process (git leads its own group), so git would be left packing.
        _stop_group(proc)
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, _as_text(out), _as_text(err))


def _minutes(seconds: float) -> str:
    return count(max(1, round(seconds / 60)), "minute")


def _os_reason(e: OSError) -> str:
    """Why the system refused, without the path ``str(e)`` would add."""
    return e.strerror or type(e).__name__


# A path that is not inside the vault, once the vault's own root has been taken out of the text: one that starts
# with "/" (any number of them, so "file:///…" and "file://host/…" count), one under a home folder ("~/…",
# "~name/…"), or one that climbs out with "../". Each counts wherever it does not carry on a relative path, which
# is all a letter, digit, "_", "." or "-" before it can mean (".git/objects", "notes-old/a.md"). Nothing is
# assumed about what else stands before it: git's own messages put a space or a quote there, but `git gc --auto`
# also runs the user's pre-auto-gc hook, and its output can be anything ("x >/…", "x|~/…"). Text that only looks
# like such a path ("https://…") is hidden too, which is the safe way to be wrong. One thing gets through: a path
# glued to a word ("-L/usr/lib"), which reads the same as a relative one. Escape codes are out of the text before
# this is asked of it (``_ESCAPES``).
#
# It is read after git has ended, where no timeout applies and the run's lock is still held, so the time it takes
# must grow with the line and no faster: no part of a line is read from more than one start. That is why the name
# after "~" stops at the next "~". Allowed to run on, each "~" of a line of them read to the end of the line: 20
# seconds for 50,000. What it gives up is "~a~b/…", the home folder of a user with a "~" in the name, which user
# names do not have.
_OUTSIDE_PATH = re.compile(
    r"""(?<![\w./-])(?:/+(?=[^\s/])|~[^\s/'"`~]*/)|(?<![\w.-])\.\./""",
)
_PATH_GOES_ON = r"""(?![^\s'"`:;,)\]>])"""

# What a terminal acts on and does not show, which a hook that prints in colour puts around its paths: in
# "\x1b[1m/…" the "m" would otherwise read as a word the path carries on. Tried in this order:
#   - a control sequence ("\x1b[1m", "\x1b[38;5;196m", "\x1b[?25l"): colour, bold, moving the cursor;
#   - a string with all it carries, up to the bell or "\x1b\\" that ends it, or to the end of the line when
#     nothing does: a window title ("\x1b]0;…"), a link's target ("\x1b]8;;file:///…", shown as the text after
#     it), and the device, privacy and application strings;
#   - any other escape ("\x1b(B", which `tput sgr0` prints; "\x1bM");
#   - an escape that is none of these, so cut short or no code at all ("\x1b[1/…"), with the rest of the line:
#     nothing can say where it ends. For the same reason "/" and "~" never count as part of a code, though the
#     standard lets a code hold one: "\x1b[1/s" and "\x1b[1~" would take the start off a path ("/somewhere/…",
#     "~/…") and leave the rest to be shown as a relative one;
#   - any control character left (a bell, a backspace). Tab stays: it is white space.
# The two-character starts also have a one-character form ("\x9b" for "\x1b["), which some terminals act on,
# whether it came as the character in UTF-8 or as the bare byte (``_as_text``).
_ESCAPES = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -.]*[@-}]"
    r"|(?:\x1b[\]PX^_]|[\x90\x98\x9d-\x9f]).*?(?:\x07|\x1b\\|\x9c|$)"
    r"|\x1b[ -.]*[0-OQ-WYZ\\`-}]"
    r"|[\x1b\x90\x98\x9b\x9d-\x9f].*"
    r"|[\x00-\x08\x0b-\x1f\x7f-\x9f]"
)
_NAMES_AN_OUTSIDE_PATH = "git's own message names a folder outside the vault, so it is not repeated here"


def _from_the_vaults_top(line: str, vault: Path) -> str:
    for root in sorted({str(vault), os.path.realpath(vault)}, key=len, reverse=True):
        line = line.replace(root + os.sep, "")
        line = re.sub(re.escape(root) + _PATH_GOES_ON, "the vault", line)
    return line


def _why(done: subprocess.CompletedProcess[str], vault: Path) -> str:
    """The last line git printed, safe for the report: escape codes are left out, a path inside the vault is shown
    from the vault's top, and a line that names any other path (absolute, a ``file://`` URL, under ``~`` or
    reached with ``../``) is not repeated: the exit code stands in for it."""
    code = f"exit {done.returncode}"
    # Codes go before the last line is picked: a hook's closing "\x1b[0m" often has a line to itself.
    said = [line for line in (done.stderr or done.stdout or "").splitlines() if _ESCAPES.sub("", line).strip()]
    if not said:
        return code
    # Read twice. Without its codes, which is what is repeated and what a terminal shows: a code in the middle
    # of a path does not split it. And with a gap where each code stood: what stands before a code is not the
    # start of a relative path ("name\x1b[0m/…"). The second costs a coloured folder name before its "/"
    # ("\x1b[34mnotes\x1b[0m/a.md"), which is not repeated either.
    line, apart = (_from_the_vaults_top(_ESCAPES.sub(gap, said[-1]).strip(), vault) for gap in ("", " "))
    if _OUTSIDE_PATH.search(line) or _OUTSIDE_PATH.search(apart):
        return f"{code} ({_NAMES_AN_OUTSIDE_PATH})"
    return line


def _git_common_dir(vault: Path) -> Path:
    """The git folder of the repository whose top is the vault. The first git call of a run, and the one that
    refuses any other repository: git splits ``GIT_CEILING_DIRECTORIES`` on ``:``, so under a parent folder with a
    colon in its name the ceiling stops nothing, and git climbs to a repository that contains the vault."""
    done = _git(vault, "rev-parse", "--show-toplevel", "--git-common-dir")
    if done.returncode in (_NOT_STARTED, _TIMED_OUT):
        raise MaintenanceError(f"git could not be run: {_why(done, vault)}")
    found = done.stdout.splitlines()
    if done.returncode != 0 or len(found) != 2 or not all(found):
        raise MaintenanceError(NOT_A_REPOSITORY)
    try:
        own = os.path.samefile(found[0], vault)
    except OSError:
        own = False
    if not own:
        raise MaintenanceError(NOT_A_REPOSITORY)
    path = Path(found[1])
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
        return Action("maintenance_lock", f"could not remove the stale {name}: {_os_reason(e)}", False, failed=True)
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
            errors.append(_os_reason(e))
    summary = f"removed {count(removed, 'temp file')} older than a day"
    if errors:
        summary += f"; could not remove {len(errors)} ({errors[0]})"
    return Action("temp_files", summary, removed > 0, failed=bool(errors))


def _prune_worktrees(vault: Path, dry_run: bool) -> Action:
    done = _git(vault, "worktree", "prune", "--verbose", *(["--dry-run"] if dry_run else []))
    if done.returncode != 0:
        return Action("worktrees", f"git worktree prune failed: {_why(done, vault)}", False, failed=True)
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
        return Action("gc", f"`git gc --auto` {_why(done, vault)}; run this again later", False, failed=True)
    if done.returncode != 0:
        return Action("gc", f"`git gc --auto` failed: {_why(done, vault)}", False, failed=True)
    packed = before.loose_objects - after.loose_objects
    if packed > 0 or after.packs != before.packs:
        return Action("gc", f"`git gc --auto` packed {count(max(packed, 0), 'loose object')}", True)
    auto, _ = _gc_thresholds(vault)
    limit = f"git packs past about {auto:,}" if auto > 0 else "gc.auto is 0, so git never packs here"
    return Action("gc", f"`git gc --auto` had nothing to pack ({before.loose_objects:,} loose objects; {limit})", False)


def run(vault: Path, *, dry_run: bool = False, now: float | None = None, gc_timeout_s: float = GC_TIMEOUT_S) -> Report:
    """Do (or, in a dry run, describe) the vault's git upkeep. Raises :class:`MaintenanceError` when refused."""
    if is_lock_held_by_live_pid(vault / SESSION_LOCK):
        raise RunInProgress("refused: a Scout run holds the vault's lock; try again when it has finished")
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


# ----- the weekly run -------------------------------------------------------------------
#
# The schedule tick starts ``scoutctl vault maintenance --scheduled`` about once a week (see
# ``schedule_tick._maintain_vault``): a plain git job in its own process, never a session. This half decides
# when (:func:`due`), keeps the record both sides read (``.scout-logs/vault-maintenance.json``) and is what the
# started process runs (:func:`run_scheduled`). The command run by hand uses none of it.

# Both beside the run's log in .scout-logs, which every vault's .gitignore covers. .scout-state is not ignored as
# a whole (the schedule and the id map there are vault content), so a file of this computer's there would be
# committed by the next session, and reach the owner's other computers as if the pack had happened on them.
STATE_REL = Path(".scout-logs") / "vault-maintenance.json"
RUN_LOCK_REL = Path(".scout-logs") / "vault-maintenance.lock"
_STATE_SCHEMA = 1
_STATE_MAX_BYTES = 64 * 1024
DEFAULT_INTERVAL_DAYS = 7
MAX_INTERVAL_DAYS = 365
# No second start this soon after one, whatever became of the first: the tick comes every five minutes, and a
# first pack of a store nothing ever packed can take most of GC_TIMEOUT_S.
MIN_GAP_S = 3600
# After a failure: a day, then two, then four… and never further apart than the interval itself.
RETRY_AFTER_S = 24 * 3600
# The longest a scheduled run takes, from the tick that starts it to its last git call. Each git call gets its
# timeout and then, when it is stopped, the two waits of _stop_group. Beside the gc there are four: rev-parse,
# worktree prune, and gc.auto and gc.autoPackLimit read for the report (a test counts them). The allowance is
# for Python starting and the store being counted twice; nothing enforces it.
GIT_CALLS_BESIDE_GC = 4
START_ALLOWANCE_S = 60
LONGEST_RUN_S = (
    START_ALLOWANCE_S + GIT_CALLS_BESIDE_GC * (GIT_TIMEOUT_S + 2 * STOP_GRACE_S) + GC_TIMEOUT_S + 2 * STOP_GRACE_S
)
# Not started this close before a slot's time, so a run that did start has finished, or been stopped, when the
# slot fires. That holds while the Mac stays awake: the timeouts are counted on a clock that stands still while
# it sleeps, so a run that slept part of the way can still be packing when a slot fires after the wake. That
# is no worse than a run the heartbeat or a person starts meanwhile: safe beside the pack, only slower.
SLOT_GUARD_S = LONGEST_RUN_S
_OFF_UNTIL_FIXED = "the weekly run is off until that is fixed"
STOPPED_EARLY = "it never started, or was stopped before it finished (the Mac shut down, or it was killed)"
_SUMMARY_MAX = 300


@dataclass(frozen=True)
class Settings:
    """``vault_maintenance:`` in scout-config.yaml. ``problem`` names a value that could not be used, and what
    is done instead."""

    enabled: bool = True
    interval_days: int = DEFAULT_INTERVAL_DAYS
    problem: str | None = None


def settings(vault: Path) -> Settings:
    """The vault's own ``vault_maintenance:`` block over the defaults above (the packaged scout-config.yaml only
    documents them). Read quietly: the tick asks on every pass, and a config that doesn't load is the doctor's to
    report (``config_load_problem``), once, not a line in the tick's log every five minutes."""
    from scout import config as scout_config

    raw = scout_config.user_value("vault_maintenance", vault)
    if raw is not None and not isinstance(raw, dict):
        # `vault_maintenance: false` is the off switch written one level too high; only a plain `true` stays on.
        shape = "it must be a mapping with enabled and interval_days under it"
        if raw is True:
            return Settings(problem=f"{shape}; the defaults are used instead")
        return Settings(enabled=False, problem=f"{shape}; {_OFF_UNTIL_FIXED}")
    block = raw or {}
    enabled, days = block.get("enabled", True), block.get("interval_days", DEFAULT_INTERVAL_DAYS)
    wrong = []
    if not isinstance(enabled, bool):
        # Off, not the default: whoever wrote `enabled: "false"` or `enabled: 0` was switching it off.
        wrong.append(f"enabled must be true or false; {_OFF_UNTIL_FIXED}")
        enabled = False
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_INTERVAL_DAYS:
        wrong.append(
            f"interval_days must be a whole number from 1 to {MAX_INTERVAL_DAYS}; "
            f"{DEFAULT_INTERVAL_DAYS} days is used instead"
        )
        days = DEFAULT_INTERVAL_DAYS
    return Settings(enabled=enabled, interval_days=days, problem="; ".join(wrong) or None)


@dataclass(frozen=True)
class Record:
    """What became of the weekly run so far. Times are seconds since the epoch; None is "never"."""

    last_started: float | None = None
    last_finished: float | None = None
    last_ok: float | None = None
    last_failed: float | None = None
    failures: int = 0  # in a row, since the last good run
    outcome: str | None = None  # "ok" | "failed" | "deferred" (a Scout run held the vault's lock)
    summary: str = ""  # why the last failure failed, until a good run clears it; never a path


_RECORD_TIMES = ("last_started", "last_finished", "last_ok", "last_failed")


def _read_small(path: Path) -> bytes | None:
    """The regular file at ``path``. Not through a link and never waiting on a pipe: a run may write in
    ``.scout-logs``, and the tick reads this on every pass."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > _STATE_MAX_BYTES:
            return None
        return os.read(fd, _STATE_MAX_BYTES)
    finally:
        os.close(fd)


def read_record(vault: Path) -> Record:
    """The weekly run's record. One that is missing, or can't be made sense of, reads as "never ran"."""
    try:
        raw = _read_small(vault / STATE_REL)
        data = json.loads(raw) if raw else None
        if not isinstance(data, dict) or data.get("schema_version") != _STATE_SCHEMA:
            return Record()
        times = {
            key: datetime.fromisoformat(data[key]).timestamp() for key in _RECORD_TIMES if data.get(key) is not None
        }
        failures, outcome, summary = data.get("failures", 0), data.get("outcome"), data.get("summary", "")
        if isinstance(failures, bool) or not isinstance(failures, int) or failures < 0:
            return Record()
        if outcome not in (None, "ok", "failed", "deferred") or not isinstance(summary, str):
            return Record()
        return Record(failures=failures, outcome=outcome, summary=summary[:_SUMMARY_MAX], **times)
    except (ValueError, TypeError, OverflowError, OSError):
        return Record()


def _write_record(vault: Path, record: Record) -> None:
    from scout import safe_write

    data: dict[str, Any] = {"schema_version": _STATE_SCHEMA, **asdict(record)}
    for key in _RECORD_TIMES:
        if data[key] is not None:  # written so a person can read them
            data[key] = datetime.fromtimestamp(data[key], UTC).isoformat(timespec="seconds")
    path = vault / STATE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    safe_write.atomic_write_text(path, json.dumps(data, indent=2) + "\n")


def _unfinished(record: Record) -> bool:
    """Whether the last start has no end recorded."""
    started, finished = record.last_started, record.last_finished
    return started is not None and (finished is None or finished < started)


def _run_lock_held(vault: Path) -> bool:
    """Whether a scheduled run holds its lock (:func:`_only_one`) right now. Read-only: makes no file, and a lock
    that is missing, a link or not a plain file is held by nobody. Only asked about a start more than
    :data:`MIN_GAP_S` old, so never while a run the tick just started is on its way to taking the lock; and with
    a shared lock, so two who ask at once do not see each other."""
    try:
        fd = os.open(vault / RUN_LOCK_REL, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        pass  # a file system with no locks: no run can hold one there either
    finally:
        os.close(fd)  # which also gives the shared lock back
    return False


def _settled(vault: Path, record: Record, now: float, *, holds_lock: bool = False) -> Record:
    """``record`` with a start that never recorded its end counted as the failure it was (the Mac shut down
    mid-pack, the process was killed, or it could not be started at all), so it is retried with the same backoff
    as any other failure and the doctor can say so.

    Not while it may still be going: for :data:`MIN_GAP_S` after the start, and after that for as long as a
    scheduled run holds its lock. A pack's timeout does not count the time the Mac sleeps, so one can be running
    many hours after it started by the clock. ``holds_lock`` is for the scheduled run asking about itself: the
    lock is its own, so whatever started before it is gone."""
    started = record.last_started
    if not _unfinished(record) or started is None or 0 <= now - started < MIN_GAP_S:
        return record
    if not holds_lock and _run_lock_held(vault):
        return record
    return replace(
        record,
        last_finished=started,
        last_failed=started,
        failures=record.failures + 1,
        outcome="failed",
        summary=STOPPED_EARLY,
    )


def _since(then: float | None, now: float, wait: float) -> bool:
    """Whether ``wait`` seconds have passed since ``then``. Never, or a time ahead of now (the clock was set
    back), counts as passed: due, not stuck."""
    return then is None or not 0 <= now - then < wait


def due(vault: Path, *, now: float | None = None, slot_times: Iterable[float] = ()) -> bool:
    """Whether the schedule tick should start the weekly run now. Read-only, and starts no process.

    Not within :data:`SLOT_GUARD_S` before a slot's time (``slot_times``), not within :data:`MIN_GAP_S` of the
    last start, not while the one last started is still going, not in a folder with no ``.git``, not when
    switched off, and not while a Scout run holds the vault's lock: each of those is "ask again on the next
    tick", and none is recorded. Otherwise it is due a week (``vault_maintenance.interval_days``) after the last
    good run, or, after a failure, a day later, then two, then four, up to the interval.
    """
    clock = time.time() if now is None else now
    if any(clock <= at <= clock + SLOT_GUARD_S for at in slot_times):
        return False
    record = _settled(vault, read_record(vault), clock)
    if _unfinished(record) or not _since(record.last_started, clock, MIN_GAP_S):
        return False  # what was started may still be going, or only just ended
    if not os.path.lexists(vault / ".git"):
        return False
    conf = settings(vault)
    if not conf.enabled:
        return False
    interval = conf.interval_days * 86400
    if record.failures:
        waited = _since(record.last_failed, clock, min(interval, RETRY_AFTER_S * 2 ** min(record.failures - 1, 16)))
    else:
        waited = _since(record.last_ok, clock, interval)
    return waited and not is_lock_held_by_live_pid(vault / SESSION_LOCK)


def mark_started(vault: Path, *, now: float | None = None, holds_lock: bool = False) -> None:
    """Note that the weekly run is being started, so the next ticks leave it alone. ``holds_lock``: see
    :func:`_settled`."""
    clock = time.time() if now is None else now
    record = _settled(vault, read_record(vault), clock, holds_lock=holds_lock)
    _write_record(vault, replace(record, last_started=clock))


@contextlib.contextmanager
def _only_one(vault: Path) -> Iterator[bool]:
    """Hold the weekly run's own lock; False when another one holds it. The system drops it with the process, so
    nothing is ever left behind to clear."""
    from scout import events, paths, safe_write

    lock = vault / RUN_LOCK_REL
    lock.parent.mkdir(parents=True, exist_ok=True)
    on_unsafe = events.unsafe_file_recorder(
        paths.logs_dir(vault), kind="vault_maintenance.unsafe_file_replaced", source="cli:vault_maintenance"
    )
    with safe_write.open_lock(lock, on_unsafe=on_unsafe) as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def _finish(vault: Path, outcome: str, why: str = "") -> None:
    """Record how a scheduled run ended. One that was put off changes neither the count of failures nor the
    reason of the last one: the doctor goes on saying what it said."""
    now, record = time.time(), read_record(vault)
    if outcome == "ok":
        record = replace(record, last_ok=now, failures=0, summary="")
    elif outcome == "failed":
        record = replace(record, last_failed=now, failures=record.failures + 1, summary=why[:_SUMMARY_MAX])
    _write_record(vault, replace(record, last_finished=now, outcome=outcome))


def run_scheduled(vault: Path, *, echo: Callable[[str], object] = print) -> int:
    """What the schedule tick starts: :func:`run`, one at a time, with the outcome recorded for :func:`due` and
    the doctor. Returns the exit code: 1 when a step failed, 0 otherwise, also when a Scout run holds the
    vault's lock (that is "later", not a failure)."""
    echo(f"{datetime.now(UTC).isoformat(timespec='seconds')} scheduled vault maintenance")
    with _only_one(vault) as mine:
        if not mine:
            echo("vault maintenance: a scheduled one is already running here; nothing done")
            return 0
        mark_started(vault, holds_lock=True)
        try:
            report = run(vault)
        except RunInProgress:
            _finish(vault, "deferred")
            echo("vault maintenance: a Scout run holds the vault's lock; it is tried again when the run is over")
            return 0
        except MaintenanceError as e:
            _finish(vault, "failed", str(e))
            echo(f"vault maintenance: {e}")
            return 1
        except BaseException as e:
            _finish(vault, "failed", f"it stopped on an error ({type(e).__name__})")
            raise
        echo(report.render())
        _finish(vault, "ok" if report.ok else "failed", "; ".join(a.summary for a in report.actions if a.failed))
        return 0 if report.ok else 1


def _weekly_run_warnings(vault: Path, now: float) -> list[str]:
    out: list[str] = []
    conf = settings(vault)
    if conf.problem:
        out.append(f"scout-config.yaml: vault_maintenance: {conf.problem}")
    record = _settled(vault, read_record(vault), now)
    if conf.enabled and record.failures:
        out.append(
            "the weekly maintenance of the vault's git store failed on its last try: "
            f"{record.summary or 'no reason recorded'}. It is tried again on its own, a day later and then less "
            "often; `scoutctl vault maintenance` runs it now and shows each step"
        )
    return out


# ----- doctor ---------------------------------------------------------------------------


def _dir_size(folder: Path) -> int:
    """What everything in ``folder`` takes on disk."""
    total, pending = 0, list(_entries(folder))
    while pending:
        entry = pending.pop()
        with contextlib.suppress(OSError):
            total += _on_disk(entry.stat(follow_symlinks=False))
            if entry.is_dir(follow_symlinks=False):
                pending.extend(_entries(Path(entry.path)))
    return total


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
        if (past := band(_dir_size(vault / name), limit)) is not None:
            # No entry's name here: the largest one changes from day to day (a dated log), and with it the text.
            out.append(
                f"{name} holds more than {human_size(past)}. Nothing trims this folder on its own: "
                f"`du -sh {name}/*` shows what takes the space, and one entry that keeps growing is a bug to report"
            )
    out.extend(_weekly_run_warnings(vault, clock))
    return out
