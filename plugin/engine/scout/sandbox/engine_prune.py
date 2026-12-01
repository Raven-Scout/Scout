"""Retention for the clones the run broker makes (``scoutctl engine clone``, :mod:`scout.sandbox.engine_clone`).

A run can't remove a clone (its write sandbox denies it), and each run may make up to ``max_per_run`` full clones of
Scout's repository, so the owner's side removes them: the broker as it starts, in the background, and
``scoutctl engine prune``. A run never prunes.

**Which clones.** Only ones the broker made, as its own log (``clone-events.jsonl`` in engine push's folder, which a
run can't write) records them: an ``engine_clone`` row from the broker with status ``cloned``, the size the clone
took on disk as it was made, the random token the broker wrote in its ``.git/scout-clone-id``
(:data:`scout.sandbox.engine_clone.CLONE_ID_NAME`), and its ``.git`` folder's inode and device. A clone the owner
made in their own session, any folder the log doesn't name, and one whose ``.git`` isn't the folder the broker made
(removed and made again under the name) are never touched; the last is dropped from the log, left where it is.

**When.** Never within :data:`MIN_AGE` of being made: no run outlives its 24-hour record, and ``engine push`` takes
only a clone made in the asking run, so an older clone is no run's. After that a clone goes when:

- ``promoted``: its branch's review record says promoted, and it was staged after the clone was made;
- ``discarded``: a stage of its branch is logged after the clone was made, and no review record is left (``engine
  discard`` deletes the record);
- ``stale``: it is older than the owner's ``prune_after_days`` (7 by default) and nothing of it waits for review.

A clone whose branch waits for review (``pending``), or whose promotion or discard was interrupted, is kept
whatever its age.

**How.** The clone's folder must still be the one the broker made: its ``.git`` holds the token the log has (a
filesystem may give a folder made again the removed one's inode at once, as Linux's do, so the inode alone proves
nothing), and its inode and device, and its birth time where the log and the filesystem both have one, match too. A
sandboxed run can't write the token file (the sandbox allows back no other name in a clone's ``.git``) nor make a
folder under ``~/.scout-worktrees``. With the sandbox off, anything running as the owner could copy the token into a
folder it makes under the name: the token keeps an honest folder made again from being pruned, not a process that
could remove the folder itself. It is renamed inside ``~/.scout-worktrees`` to
``.scout-pruning.<name>.<random>`` in one rename that never replaces, through a descriptor on the real folder, then
removed with ``rm -rf``, whose walk is iterative (a run can make its tree thousands of folders deep) and never
follows a link. A ``engine_clone_pruned`` row takes it off the count. A clone that can't be removed is kept and said,
the others go on, and whatever is left under ``.scout-pruning.*`` is retried next time. One prune at a time (a lock
in the owner's folder). A clone whose run is still open (a run asleep past a day) is kept.

**Health** sums the log (:func:`summary`): the count and the size measured as each clone was made, plus how many
the rules would prune now, from the review records and engine push's log. It never walks the clones.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import secrets
import stat
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout.sandbox import engine_clone
from scout.sandbox import engine_push as ep

PRUNED = "engine_clone_pruned"
MIN_AGE = dt.timedelta(hours=24)
TRASH_PREFIX = ".scout-pruning."
LOCK_NAME = "prune.lock"

PROMOTED = "promoted"
DISCARDED = "discarded"
STALE = "stale"


@dataclass(frozen=True)
class Clone:
    """A clone the broker made and hasn't pruned, as its log says."""

    name: str
    at: dt.datetime
    bytes: int
    ino: int | None
    dev: int | None
    born: float | None = None  # its .git folder's birth time, where the filesystem keeps one
    run: str = ""
    clone_id: str = ""  # the token the broker wrote in its .git (engine_clone.CLONE_ID_NAME)


def _log(env: Mapping[str, str]) -> Path:
    return ep.push_dir(env) / engine_clone.EVENTS_NAME


def _rows(env: Mapping[str, str]) -> list[dict[str, Any]]:
    try:
        text = _log(env).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict) or not isinstance(obj.get("payload"), dict):
            continue
        ts = _ts(obj.get("ts"))
        if ts is not None:
            out.append({**obj, "ts": ts})
    return out


def _ts(value: object) -> dt.datetime | None:
    try:
        ts = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=dt.UTC)


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _float(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def clones(env: Mapping[str, str]) -> list[Clone]:
    """The clones the broker made and no prune took off its log, oldest first."""
    live: dict[str, Clone] = {}
    for row in _rows(env):
        p = row["payload"]
        name = p.get("name")
        if not ep._good_name(name):
            continue
        if row.get("kind") == engine_clone.EVENT and row.get("source") == "broker" and p.get("status") == "cloned":
            run, clone_id = p.get("run"), p.get("clone_id")
            live[name] = Clone(
                name,
                row["ts"],
                _int(p.get("bytes")) or 0,
                _int(p.get("ino")),
                _int(p.get("dev")),
                _float(p.get("born")),
                run if isinstance(run, str) else "",
                clone_id if isinstance(clone_id, str) else "",
            )
        elif row.get("kind") == PRUNED and name in live and live[name].at <= row["ts"]:
            del live[name]
    return sorted(live.values(), key=lambda c: c.at)


def _staged_branches(env: Mapping[str, str], since: dt.datetime) -> dict[str, dt.datetime]:
    """Each branch's latest stage in engine push's log since ``since``."""
    out: dict[str, dt.datetime] = {}
    for row in ep.read_events(env, since=since):
        branch = row.get("branch")
        if row.get("status") == "staged" and isinstance(branch, str):
            out[branch] = max(out.get(branch, row["ts"]), row["ts"])
    return out


def _run_live(env: Mapping[str, str], run: str) -> bool:
    """Whether the run that made a clone is still on record as open with its broker alive: a run that slept past
    :data:`MIN_AGE` of wall-clock time may still use its clone."""
    from scout.sandbox.broker import _alive, _read_record

    record = _read_record(env, run) if run else None
    if record is None or record.get("open") is not True:
        return False
    pid = record.get("pid")
    return not isinstance(pid, int) or _alive(pid)


def reasons(
    found: Sequence[Clone], env: Mapping[str, str], *, now: dt.datetime, stale_days: int
) -> list[tuple[Clone, str]]:
    """The clones in ``found`` the rules prune now, each with its reason (no folder is read)."""
    if not found:
        return []
    reviews = {str(r["name"]): r for r in ep.reviews(env)}
    staged = _staged_branches(env, min(c.at for c in found))
    out: list[tuple[Clone, str]] = []
    for c in found:
        if now - c.at < MIN_AGE or _run_live(env, c.run):
            continue
        rec = reviews.get(c.name)
        rec_at = _ts(rec.get("at")) if rec is not None else None
        if rec is not None and rec.get("status") != PROMOTED:
            continue  # waiting for the owner, or the owner's step was interrupted
        # A review record's time is in whole seconds: a stage in the clone's own second is after it.
        if rec is not None and rec_at is not None and rec_at >= c.at.replace(microsecond=0):
            out.append((c, PROMOTED))
        elif rec is None and staged.get(f"scout/{c.name}", c.at - dt.timedelta(seconds=1)) >= c.at:
            out.append((c, DISCARDED))
        elif now - c.at >= dt.timedelta(days=stale_days):
            out.append((c, STALE))
    return out


@dataclass(frozen=True)
class Summary:
    count: int
    bytes: int
    prunable: int
    prunable_bytes: int
    oldest: dt.datetime | None


def summary(env: Mapping[str, str], *, now: dt.datetime) -> Summary:
    """Health's view: the count and size from the logs alone; what is due also checked against each due clone's
    folder (two ``stat`` calls a clone, never a walk), as the prune would."""
    found = clones(env)
    due = reasons(found, env, now=now, stale_days=ep.load_limits(env).prune_after_days)
    ok: list[Clone] = []
    folder = _worktrees(env) if due else None
    if folder is not None:
        fd, _ = folder
        try:
            ok = [c for c, _ in due if _identity(fd, c) == OK]
        finally:
            os.close(fd)
    return Summary(
        count=len(found),
        bytes=sum(c.bytes for c in found),
        prunable=len(ok),
        prunable_bytes=sum(c.bytes for c in ok),
        oldest=found[0].at if found else None,
    )


# -- the prune -----------------------------------------------------------------------------------------------------

OK = "ok"
GONE = "gone"
REPLACED = "replaced"
UNKNOWN = "unknown"
RM = "/bin/rm"
RM_TIMEOUT_S = 600.0
RENAME_TRIES = 5


@dataclass
class PruneResult:
    exit: int
    lines: list[str] = field(default_factory=list)
    removed: int = 0
    freed: int = 0


def _worktrees(env: Mapping[str, str]) -> tuple[int, Path] | None:
    """A descriptor on ``~/.scout-worktrees``, a real folder of this user's reached through no link, and its path;
    None when there is none."""
    folder = Path(env.get("HOME") or Path.home()) / ep.WORKTREES_DIR
    if not folder.is_absolute() or os.path.realpath(folder) != str(folder):
        return None
    try:
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    if os.fstat(fd).st_uid != os.getuid():  # pragma: no cover - a test's own folder
        os.close(fd)
        return None
    return fd, folder


def _identity(fd: int, c: Clone) -> str:
    """Whether ``c``'s folder is still the clone the broker made (read only): :data:`OK`, :data:`GONE` (no folder),
    :data:`REPLACED` (not the broker's) or :data:`UNKNOWN` (the log has no identity for it). Its ``.git`` must hold
    the token the broker logged, and be the folder it logged: inode and device, and birth time where both the log and
    the filesystem have one (never the change time, which a run moves). Every step is a descriptor opened without
    following a link."""
    try:
        st = os.stat(c.name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return GONE
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return REPLACED
    if c.ino is None or c.dev is None or not c.clone_id:
        return UNKNOWN
    try:
        sub = os.open(c.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    except OSError:  # pragma: no cover - swapped for a link since the stat
        return REPLACED
    try:
        gfd = os.open(".git", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=sub)
    except OSError:  # none, a file, a link
        return REPLACED
    finally:
        os.close(sub)
    try:
        g = os.fstat(gfd)
        if (g.st_ino, g.st_dev) != (c.ino, c.dev):
            return REPLACED
        born = getattr(g, "st_birthtime", None)
        if c.born is not None and born is not None and float(born) != c.born:
            return REPLACED
        return OK if _clone_id(gfd) == c.clone_id else REPLACED
    finally:
        os.close(gfd)


def _clone_id(gfd: int) -> str | None:
    """The token in the ``.git`` folder ``gfd``'s ``scout-clone-id``: a plain file, never through a link; None when
    there is none."""
    try:
        f = os.open(engine_clone.CLONE_ID_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=gfd)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(f).st_mode):
            return None
        return os.read(f, 256).decode("ascii", "replace").strip()
    finally:
        os.close(f)


def _remove(fd: int, root: Path, c: Clone) -> str:
    """Remove ``c``'s folder if it is still the one the broker made: :func:`_identity`'s answer, "removed", or
    "trash_left" (moved aside but not all removed: the next prune's sweep retries it)."""
    who = _identity(fd, c)
    if who != OK:
        return who
    for _ in range(RENAME_TRIES):
        trash = f"{TRASH_PREFIX}{c.name}.{secrets.token_hex(4)}"
        try:
            engine_clone.rename_no_replace(fd, c.name, fd, trash)
        except FileExistsError:  # that random name is taken: another
            continue
        except FileNotFoundError:  # pragma: no cover - another prune took it meanwhile
            return GONE
        return "removed" if _remove_tree(root, trash) else "trash_left"
    raise OSError(f"no free name to move ~/{ep.WORKTREES_DIR}/{c.name} aside")


def _remove_tree(root: Path, name: str) -> bool:
    """Remove ``root/name`` (a name only a prune gives, in the real ``~/.scout-worktrees``) with ``rm -rf``: its
    walk (fts) is iterative, so a tree a run made thousands of folders deep is removed (``shutil.rmtree`` recurses
    and stops at Python's recursion limit), and it never follows a link. True when nothing is left."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            [RM, "-rf", "--", str(root / name)],
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=RM_TIMEOUT_S,
            check=False,
        )
    return not os.path.lexists(root / name)


def _sweep(fd: int, root: Path) -> int:
    """Remove what an interrupted prune left (``.scout-pruning.*``: a name only a prune gives); how many are left."""
    left = 0
    for name in os.listdir(fd):
        if not name.startswith(TRASH_PREFIX):
            continue
        try:
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except OSError:  # pragma: no cover - removed meanwhile
            continue
        if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not _remove_tree(root, name):
            left += 1
    return left


def _record(env: Mapping[str, str], c: Clone, reason: str, outcome: str, source: str) -> None:
    from scout import safe_write
    from scout.events import now_iso

    payload = {"name": c.name, "reason": reason, "outcome": outcome, "bytes": c.bytes if outcome == "removed" else 0}
    row = {"ts": now_iso(), "kind": PRUNED, "source": source, "payload": payload}
    try:
        with safe_write.open_append(_log(env), mode=0o600) as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
    except OSError:  # pragma: no cover - the owner's folder was writable a moment ago; the next prune finds it gone
        pass


def prune(
    env: Mapping[str, str],
    *,
    apply: bool,
    source: str,
    now: dt.datetime | None = None,
    stale_days: int | None = None,
) -> PruneResult:
    """Prune the broker's clones the rules pick (see the module); with ``apply`` off, only say which. Never raises
    for one clone: a clone that can't be checked or removed is kept and said, and the next prune retries it."""
    from scout.sandbox.broker import _locked

    now = now or dt.datetime.now(dt.UTC)
    days = stale_days if stale_days is not None else ep.load_limits(env).prune_after_days
    try:
        ep._private_dir(ep.push_dir(env))
    except (OSError, ep.Refusal):
        return PruneResult(ep.EXIT_NOT_RUN, ["engine prune not run: the run brokers' folder isn't the owner's"])
    with _locked(ep.push_dir(env) / LOCK_NAME, blocking=False) as held:
        if not held:
            return PruneResult(0, ["engine prune: another prune is running"])
        due = reasons(clones(env), env, now=now, stale_days=days)
        folder = _worktrees(env)
        if folder is None:
            return _no_folder() if due else PruneResult(0, ["engine prune: nothing to remove"])
        fd, root = folder
        try:
            if not apply:
                return _plan(fd, due)
            result = PruneResult(0)
            try:
                left = _sweep(fd, root)
            except Exception as e:  # noqa: BLE001 - a sweep that fails never stops the prune of the clones
                left, result.exit = 1, ep.EXIT_FAILED
                result.lines.append(f"engine prune: the sweep of earlier leftovers failed ({type(e).__name__})")
            if left:
                result.lines.append(f"{ep._count(left, 'leftover')} of an earlier prune can't be removed yet")
            for c, reason in due:
                _prune_one(env, fd, root, c, reason, source, result)
        finally:
            os.close(fd)
    result.lines.append(
        f"engine prune: removed {ep._count(result.removed, 'clone')}, freed {_mb(result.freed)}"
        if result.removed
        else "engine prune: nothing removed"
    )
    return result


def _prune_one(
    env: Mapping[str, str], fd: int, root: Path, c: Clone, reason: str, source: str, result: PruneResult
) -> None:
    where = f"~/{ep.WORKTREES_DIR}/{c.name}"
    try:
        outcome = _remove(fd, root, c)
    except Exception as e:  # noqa: BLE001 - one clone that fails never stops the others
        result.exit = ep.EXIT_FAILED
        result.lines.append(f"kept {where}: it couldn't be pruned ({type(e).__name__}); the next prune retries")
        return
    if outcome == UNKNOWN:
        result.lines.append(f"kept {where}: the log has no identity for it")
        return
    if outcome == "trash_left":
        result.exit = ep.EXIT_FAILED
        result.lines.append(f"moved {where} aside, but not all of it could be removed; the next prune retries")
        return
    _record(env, c, reason, outcome, source)
    if outcome == "removed":
        result.removed += 1
        result.freed += c.bytes
        result.lines.append(f"removed {where} ({reason}, {_mb(c.bytes)})")
    elif outcome == GONE:
        result.lines.append(f"{where} was already gone; no longer counted")
    else:
        result.lines.append(f"kept {where}: it isn't the clone the broker made; no longer counted")


def _plan(fd: int, due: Sequence[tuple[Clone, str]]) -> PruneResult:
    """List mode: what a prune would do now, with the same read-only identity check."""
    lines: list[str] = []
    total = 0
    count = 0
    for c, reason in due:
        where = f"~/{ep.WORKTREES_DIR}/{c.name}"
        who = _identity(fd, c)
        if who == OK:
            count += 1
            total += c.bytes
            lines.append(f"would remove {where} ({reason}, {_mb(c.bytes)})")
        elif who == GONE:
            lines.append(f"{where} is already gone; a prune stops counting it")
        elif who == REPLACED:
            lines.append(f"would keep {where}: it isn't the clone the broker made")
        else:
            lines.append(f"would keep {where}: the log has no identity for it")
    if not count:
        return PruneResult(0, [*lines, "engine prune: nothing to remove"])
    lines.append(f"Nothing removed ({_mb(total)} in all). Run again with --yes to remove them.")
    return PruneResult(ep.EXIT_ASK, lines)


def _no_folder() -> PruneResult:
    return PruneResult(
        ep.EXIT_FAILED, [f"engine prune failed: ~/{ep.WORKTREES_DIR} isn't a real folder of yours; nothing removed"]
    )


def _mb(n: int) -> str:
    return f"{n / (1 << 20):.0f} MB"
