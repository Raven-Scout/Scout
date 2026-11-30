"""Retention for the clones the run broker makes (``scoutctl engine clone``, :mod:`scout.sandbox.engine_clone`).

A run can't remove a clone (its write sandbox denies it), and each run may make up to ``max_per_run`` full clones of
Scout's repository, so the owner's side removes them: the broker as it starts, in the background, and
``scoutctl engine prune``. A run never prunes.

**Which clones.** Only ones the broker made, as its own log (``clone-events.jsonl`` in engine push's folder, which a
run can't write) records them: an ``engine_clone`` row from the broker with status ``cloned``, the size the clone
took on disk as it was made, and its ``.git`` folder's inode and device. A clone the owner made in their own
session, any folder the log doesn't name, and one whose ``.git`` isn't the folder the broker made (removed and made
again under the name) are never touched; the last is dropped from the log, left where it is.

**When.** Never within :data:`MIN_AGE` of being made: no run outlives its 24-hour record, and ``engine push`` takes
only a clone made in the asking run, so an older clone is no run's. After that a clone goes when:

- ``promoted``: its branch's review record says promoted, and it was staged after the clone was made;
- ``discarded``: a stage of its branch is logged after the clone was made, and no review record is left (``engine
  discard`` deletes the record);
- ``stale``: it is older than the owner's ``prune_after_days`` (7 by default) and nothing of it waits for review.

A clone whose branch waits for review (``pending``), or whose promotion or discard was interrupted, is kept
whatever its age.

**How.** The clone's folder is renamed inside ``~/.scout-worktrees`` to ``.scout-pruning.<name>.<random>`` in one
rename that never replaces, through a descriptor on the real folder, then removed by ``shutil.rmtree``'s
descriptor walk, which never follows a link. A ``engine_clone_pruned`` row in the same log takes it off the count;
what an interrupted removal left is removed next time. One prune at a time (a lock in the owner's folder).

**Health** sums the log (:func:`summary`): the count and the size measured as each clone was made, plus how many
the rules would prune now, from the review records and engine push's log. It never walks the clones.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import shutil
import stat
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


def clones(env: Mapping[str, str]) -> list[Clone]:
    """The clones the broker made and no prune took off its log, oldest first."""
    live: dict[str, Clone] = {}
    for row in _rows(env):
        p = row["payload"]
        name = p.get("name")
        if not ep._good_name(name):
            continue
        if row.get("kind") == engine_clone.EVENT and row.get("source") == "broker" and p.get("status") == "cloned":
            live[name] = Clone(name, row["ts"], _int(p.get("bytes")) or 0, _int(p.get("ino")), _int(p.get("dev")))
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
        if now - c.at < MIN_AGE:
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
    """Health's view, from the logs and the review records alone."""
    found = clones(env)
    due = reasons(found, env, now=now, stale_days=ep.load_limits(env).prune_after_days)
    return Summary(
        count=len(found),
        bytes=sum(c.bytes for c in found),
        prunable=len(due),
        prunable_bytes=sum(c.bytes for c, _ in due),
        oldest=found[0].at if found else None,
    )


# -- the prune -----------------------------------------------------------------------------------------------------


@dataclass
class PruneResult:
    exit: int
    lines: list[str] = field(default_factory=list)
    removed: int = 0
    freed: int = 0


def _worktrees_fd(env: Mapping[str, str]) -> int | None:
    """A descriptor on ``~/.scout-worktrees``, a real folder of this user's reached through no link; None when
    there is none."""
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
    return fd


def _remove(fd: int, c: Clone) -> str:
    """Remove ``c``'s folder if it is still the one the broker made: "removed", "gone" (no folder), "replaced" (not
    the broker's) or "unknown" (the log has no identity for it)."""
    try:
        st = os.stat(c.name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return "gone"
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return "replaced"
    if c.ino is None or c.dev is None:
        return "unknown"
    try:
        sub = os.open(c.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    except OSError:  # pragma: no cover - swapped for a link since the stat
        return "replaced"
    try:
        g = os.stat(".git", dir_fd=sub, follow_symlinks=False)
    except FileNotFoundError:
        return "replaced"
    finally:
        os.close(sub)
    if not stat.S_ISDIR(g.st_mode) or (g.st_ino, g.st_dev) != (c.ino, c.dev):
        return "replaced"
    trash = f"{TRASH_PREFIX}{c.name}.{secrets.token_hex(4)}"
    try:
        engine_clone.rename_no_replace(fd, c.name, fd, trash)
    except FileNotFoundError:  # pragma: no cover - another prune took it meanwhile
        return "gone"
    shutil.rmtree(trash, dir_fd=fd, ignore_errors=True)
    return "removed"


def _sweep(fd: int) -> None:
    """Remove what an interrupted prune left (``.scout-pruning.*``: a name only a prune gives)."""
    for name in os.listdir(fd):
        if not name.startswith(TRASH_PREFIX):
            continue
        try:
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except OSError:  # pragma: no cover - removed meanwhile
            continue
        if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid():
            shutil.rmtree(name, dir_fd=fd, ignore_errors=True)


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
    for a folder it can't read: that clone is kept and said."""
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
        if not apply:
            return _plan(due)
        fd = _worktrees_fd(env)
        if fd is None:
            return _no_folder() if due else PruneResult(0, ["engine prune: nothing to remove"])
        try:
            _sweep(fd)
            result = PruneResult(0)
            for c, reason in due:
                outcome = _remove(fd, c)
                if outcome == "unknown":
                    result.lines.append(f"kept ~/{ep.WORKTREES_DIR}/{c.name}: the log has no identity for it")
                    continue
                _record(env, c, reason, outcome, source)
                if outcome == "removed":
                    result.removed += 1
                    result.freed += c.bytes
                    result.lines.append(f"removed ~/{ep.WORKTREES_DIR}/{c.name} ({reason}, {_mb(c.bytes)})")
                elif outcome == "gone":
                    result.lines.append(f"~/{ep.WORKTREES_DIR}/{c.name} was already gone; no longer counted")
                elif outcome == "replaced":
                    result.lines.append(
                        f"kept ~/{ep.WORKTREES_DIR}/{c.name}: it isn't the clone the broker made; no longer counted"
                    )
        finally:
            os.close(fd)
    result.lines.append(
        f"engine prune: removed {ep._count(result.removed, 'clone')}, freed {_mb(result.freed)}"
        if result.removed
        else "engine prune: nothing to remove"
    )
    return result


def _plan(due: Sequence[tuple[Clone, str]]) -> PruneResult:
    if not due:
        return PruneResult(0, ["engine prune: nothing to remove"])
    lines = [f"would remove ~/{ep.WORKTREES_DIR}/{c.name} ({reason}, {_mb(c.bytes)})" for c, reason in due]
    total = sum(c.bytes for c, _ in due)
    lines.append(f"Nothing removed ({_mb(total)} in all). Run again with --yes to remove them.")
    return PruneResult(ep.EXIT_ASK, lines)


def _no_folder() -> PruneResult:
    return PruneResult(
        ep.EXIT_FAILED, [f"engine prune failed: ~/{ep.WORKTREES_DIR} isn't a real folder of yours; nothing removed"]
    )


def _mb(n: int) -> str:
    return f"{n / (1 << 20):.0f} MB"
