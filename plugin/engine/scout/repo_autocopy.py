"""The linked vault goes up to Agnes on its own, every 15 minutes while this computer is awake.

``scoutctl repo sync`` sends the vault only when the owner runs it, so the copy an assistant reads with the laptop
closed is as old as that. Once the owner turns this on (:func:`enable`, ``scoutctl repo auto-copy --enable``), the
schedule tick starts :func:`run` between runs, as it starts a research pull (:mod:`scout.repo_research`):

- **It sends the same files a sync by hand sends,** through the same gates (:func:`scout.repo_sync.sync`), so a
  Local-Only Path, a new trading-looking file or privacy settings that can't be read stop it as they stop the owner.
- **It only sends.** When Agnes holds a commit that would change a file here, it stops (``agnes_ahead``) and leaves
  it for a ``scoutctl repo sync`` by the owner. Research notes are the exception, and only when the owner turned
  those pulls on: :func:`run` pulls them first, so the two never want the Repository Writer Lease at once.
- **It waits rather than collide** (``skipped``): for a live run, another holder of the lease, and a HEAD that is
  detached or in a merge, rebase, cherry-pick or revert.
- **It sends commits.** An edit nobody has committed waits for the next run's commit. Each sync that goes through
  tells Agnes how old the oldest such edit is (:func:`scout.repo_sync.uncommitted_age`), and an unchanged vault
  reports too, so the age Agnes gives with an answer is the age of the notes, not of the last push.

How the last copy went is in :data:`STATE_REL`, which :func:`status`, ``scoutctl health`` and the doctor read.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import fcntl
import json
import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout import delegate_inbox_sync as dis
from scout import events, paths, repo_lease, safe_write
from scout import repo_research as rr
from scout import repo_sync as rs
from scout.kb.privacy import load_policy
from scout.repo_sync import Host, RepoSyncError
from scout.sessions.cli_home import pid_alive

STATE_NAME = "auto-copy.json"
STATE_REL = f".scout-state/{STATE_NAME}"  # the owner's: hook_paths keeps a run from writing it
COPY_LOCK_REL = ".scout-state/auto-copy.lock"  # held by a copy, from start to end
STATE_LOCK_REL = ".scout-state/auto-copy-state.lock"  # held while the state is read, changed and written
LOG_NAME = "auto-copy.log"
TURN_ON = "scoutctl repo auto-copy --enable"
_STATE: dict[str, Any] = {
    "enabled": False,
    "enabled_at": None,
    "last_started": None,  # when the tick last started a copy
    "last_ok": None,  # when a copy last went through, with or without something new to send
    "stopped": None,  # the code of the refusal the owner has to settle
    "stopped_at": None,  # since when it stops for that reason
    "skipped": None,  # why the last copy waited for the next tick
    "last_error": None,  # the code of a failure the next tick may not meet again
}
# Failures that may be gone by the next tick: a laptop with no network has these all day. Any other refusal is one
# only the owner settles, and stops the copying at once.
PASSING = frozenset(
    {
        "host_unreachable",
        "host_error",
        "git_failed",
        "push_failed",
        "repository_busy",
        "repository_lease_lost",
        "repository_lease_not_held",
    }
)
SILENT_FOR = dt.timedelta(days=1)  # how long copies may only wait or fail in passing before health says so


@dataclass
class CopyResult:
    sent: int = 0  # commits that went up; 0 when Agnes already had everything
    uncommitted: bool = False  # an edit nobody has committed is still only here
    skipped: str | None = None  # why it waited: busy | git_busy | lease_held | running
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


# ----- the state -------------------------------------------------------------------------------


def state_path(vault: Path) -> Path:
    return vault / ".scout-state" / STATE_NAME


@contextlib.contextmanager
def _locked(vault: Path, rel: str, *, wait: bool) -> Iterator[bool]:
    """Hold the lock at ``rel``: True when held, False when another process holds it and ``wait`` is off."""
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    on_unsafe = events.unsafe_file_recorder(
        paths.logs_dir(vault), kind="auto_copy.unsafe_file_replaced", source="repo_autocopy"
    )
    try:
        fh = safe_write.open_lock(path, on_unsafe=on_unsafe)
    except safe_write.UnsafeFileError as e:
        raise RepoSyncError("state_unsafe", f"refused: {rel} isn't a plain file ({e.strerror})") from e
    with fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def running(vault: Path) -> bool:
    """Whether a copy holds :data:`COPY_LOCK_REL`; True too when the lock can't be opened, so none is started beside
    one that may be going."""
    try:
        with _locked(vault, COPY_LOCK_REL, wait=False) as held:
            return not held
    except (OSError, RepoSyncError):
        return True


def load(vault: Path) -> dict[str, Any]:
    """Every field of :data:`STATE_REL`; off (the defaults) when there is none or it can't be read."""
    try:
        with safe_write.open_read(state_path(vault)) as f:
            data = json.loads(f.read())
    except (OSError, ValueError):
        return dict(_STATE)
    if not isinstance(data, dict):
        return dict(_STATE)
    return {key: data.get(key, default) for key, default in _STATE.items()}


def record(vault: Path, **fields: Any) -> dict[str, Any]:
    """Set these fields (a datetime as ISO text) under :data:`STATE_LOCK_REL`, so a ``--disable`` meanwhile stays."""
    unknown = set(fields) - set(_STATE)
    if unknown:
        raise ValueError(f"not an auto-copy field: {', '.join(sorted(unknown))}")
    with _locked(vault, STATE_LOCK_REL, wait=True):
        state = load(vault)
        state.update(
            {key: value.isoformat() if isinstance(value, dt.datetime) else value for key, value in fields.items()}
        )
        safe_write.atomic_write_text(state_path(vault), json.dumps(state, indent=2, sort_keys=True) + "\n", mode=0o600)
    return state


def forget(vault: Path) -> None:
    """Unlinking turns it off: a later link is a new decision."""
    for rel in (STATE_REL, COPY_LOCK_REL, STATE_LOCK_REL):
        (vault / rel).unlink(missing_ok=True)


# ----- the owner's switch and the tick ---------------------------------------------------------


def enable(vault: Path, *, env: Mapping[str, str] | None = None) -> None:
    rs.headless_gate(os.environ if env is None else env, "Turning on automatic copying to Agnes")
    vault = vault.resolve()
    if rs.load_state(vault) is None:
        raise RepoSyncError("not_linked", "refused: this vault isn't linked; run scoutctl repo link")
    rs.ensure_ignored(vault, (STATE_REL, COPY_LOCK_REL, STATE_LOCK_REL))  # a run's commit would take them otherwise
    record(vault, **{**_STATE, "enabled": True, "enabled_at": dt.datetime.now(dt.UTC)})


def disable(vault: Path, *, env: Mapping[str, str] | None = None) -> None:
    rs.headless_gate(os.environ if env is None else env, "Turning off automatic copying to Agnes")
    record(vault.resolve(), enabled=False)


def due(vault: Path, *, now: dt.datetime | None = None, slot_times: list[dt.datetime] | None = None) -> bool:
    """Whether the tick should start a copy: it is on, none is running or started in
    :data:`~scout.delegate_inbox_sync.SYNC_INTERVAL`, and no slot's time is within
    :data:`~scout.delegate_inbox_sync.SLOT_GUARD` ahead."""
    state = load(vault)
    if state["enabled"] is not True:
        return False
    now = now or dt.datetime.now(dt.UTC)
    if any(now <= target <= now + dis.SLOT_GUARD for target in slot_times or []):
        return False
    started = rr._when(state["last_started"])
    if started is not None and dt.timedelta(0) <= now - started < dis.SYNC_INTERVAL:
        return False
    return not running(vault)


def mark_started(vault: Path, *, now: dt.datetime | None = None) -> None:
    """A copy pulls research first when that is on, so the tick starts no pull of its own beside it."""
    now = now or dt.datetime.now(dt.UTC)
    record(vault, last_started=now)
    if rr.load(vault)["enabled"] is True:
        rr.mark_started(vault, now=now)


# ----- one copy --------------------------------------------------------------------------------


def copy(vault: Path, host: Host, *, env: Mapping[str, str] | None = None) -> CopyResult:
    """Send what Agnes doesn't have, after bringing research home when the owner turned that on."""
    env = os.environ if env is None else env
    local = repo_lease.load(vault)
    if local is not None and pid_alive(local.pid):
        return CopyResult(skipped="busy" if local.owner == "run" else "lease_held")
    if rr._git_busy(vault):
        return CopyResult(skipped="git_busy")
    notes: list[str] = []
    if rr.load(vault)["enabled"] is True:
        notes += rr.run(vault, host, env=env).notes
    try:
        result = rs.sync(vault, rr._StallBounded(host), env=env, push_only=True)
    except RepoSyncError as e:
        if e.code == repo_lease.HELD_CODE:
            return CopyResult(skipped="lease_held", notes=notes)
        raise
    waits = rs.uncommitted_age(vault, rs.sync_scope(vault, load_policy(vault))) > 0
    return CopyResult(sent=len(result.pushed), uncommitted=waits, notes=[*notes, *result.notes])


def run(vault: Path, host: Host, *, env: Mapping[str, str] | None = None) -> CopyResult:
    """:func:`copy`, holding :data:`COPY_LOCK_REL` throughout, with how it went recorded.

    While another copy holds the lock nothing is sent or recorded (``skipped: running``). An error is recorded and
    raised again: a refusal with since when it stands (``stopped``), a failure in passing (:data:`PASSING`) or anything
    unforeseen as ``last_error``."""
    env = os.environ if env is None else env
    rs.headless_gate(env, "Copying the vault to Agnes (the schedule tick starts it, outside any run)")
    vault = vault.resolve()
    with _locked(vault, COPY_LOCK_REL, wait=False) as held:
        if not held:
            return CopyResult(skipped="running")
        now = dt.datetime.now(dt.UTC)
        try:
            result = copy(vault, host, env=env)
        except RepoSyncError as e:
            if e.code in PASSING:
                record(vault, last_error=e.code, skipped=None)
            else:
                before = load(vault)
                since = before["stopped_at"] if before["stopped"] == e.code else None
                record(vault, stopped=e.code, stopped_at=since or now, skipped=None, last_error=None)
            raise
        except Exception as e:
            with contextlib.suppress(OSError, RepoSyncError):
                record(vault, last_error=type(e).__name__, skipped=None)
            raise
        if result.skipped:
            record(vault, skipped=result.skipped)
        else:
            record(vault, last_ok=now, stopped=None, stopped_at=None, skipped=None, last_error=None)
    return result


# ----- in words --------------------------------------------------------------------------------

_SKIP_WORDS = {
    "busy": "a run held the vault",
    "git_busy": "the vault's git was in the middle of a merge, rebase, cherry-pick or revert, or on no branch",
    "lease_held": "another writer held the copy on Agnes",
    "running": "an earlier copy was still going",
}
_STOP_WORDS = {
    "agnes_ahead": (
        "Agnes holds changes that aren't on this computer yet",
        "Run scoutctl repo sync: it brings them home, and copying goes on after it",
    ),
    "host_auth": (
        "your sign-in to Agnes ended",
        "Make a new access token in Agnes, then run scoutctl repo renew-token",
    ),
    "host_not_enabled": (
        "Agnes no longer offers this copy to your account",
        "Ask your Agnes admin to turn on Personal Knowledge Repositories for you",
    ),
    "trading_paths_unconfirmed": (
        "new files look like trading or brokerage data",
        "Run scoutctl repo sync: it lists them and says how to keep each here or send it",
    ),
}


def stopped_words(state: Mapping[str, Any]) -> tuple[str, str]:
    """Why copying stopped and what the owner does about it. Neither names a note: health's notifications carry it."""
    code = str(state["stopped"])
    if code in _STOP_WORDS:
        return _STOP_WORDS[code]
    return f"Scout won't send it as it is ({code})", "Run scoutctl repo sync: it says what to fix"


@dataclass(frozen=True)
class Status:
    """What a person needs to know, for ``--status`` and the app's screen."""

    state: str  # not_linked | off | on | stopped | quiet
    line: str
    fix: str | None = None
    last_ok: str | None = None
    since: str | None = None

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def status(vault: Path, *, now: dt.datetime | None = None) -> Status:
    if rs.load_state(vault) is None:
        return Status("not_linked", "This vault isn't linked to Agnes.", "Run scoutctl repo link")
    state = load(vault)
    last = state["last_ok"]
    if state["enabled"] is not True:
        return Status("off", "Your notes are copied to Agnes only when you run scoutctl repo sync.", TURN_ON, last)
    if state["stopped"]:
        why, fix = stopped_words(state)
        return Status("stopped", f"Your notes stopped copying to Agnes: {why}.", fix, last, state["stopped_at"])
    reached = [t for t in (rr._when(last), rr._when(state["enabled_at"])) if t is not None]
    now = now or dt.datetime.now(dt.UTC)
    if reached and now - max(reached) > SILENT_FOR:
        if state["skipped"]:
            why = f"each try since then waited, because {_SKIP_WORDS.get(state['skipped'], state['skipped'])}"
        elif state["last_error"] == "host_unreachable":
            why = "Agnes can't be reached"
        else:
            why = f"the last try failed ({state['last_error']})" if state["last_error"] else "no copy has finished"
        return Status(
            "quiet",
            f"Your notes haven't been copied to Agnes for over a day: {why}.",
            f"See why with: scoutctl repo auto-copy (the tick's tries go to .scout-logs/{LOG_NAME})",
            last,
            max(reached).isoformat(),
        )
    if last is None:
        return Status("on", "Your notes copy to Agnes every 15 minutes. The first copy hasn't run yet.")
    return Status("on", "Your notes copy to Agnes every 15 minutes while this computer is awake.", None, last)
