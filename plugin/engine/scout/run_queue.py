"""The run queue: a run that lost its wait for the session lock runs once the lock frees, not dropped (#936).

Every runner takes the vault's one session lock (scripts/scout-lock.sh) and waits up to ``SCOUT_LOCK_WAIT_SECS``
(30 minutes) for a busy one. A run that is still waiting then calls ``scoutctl run-queue add`` and exits; its
ledger row says ``queued``. The schedule tick, every five minutes, starts the queued run again once
:func:`scout.run_state.run_state` says no run is going or starting (:func:`drain`). That run writes its own
ledger row, with the real outcome and ``queued_since``. So the ledger reads ``queued``, then what happened.

The queue's rules:

- **What a run is** (:func:`kind_of`): the kind comes from the slot's own type in the schedule, or from the one-off
  modes (``briefing-oneoff``), or from the runner for respond, dreaming and research. Anything else a runner runs
  (a ``manual`` slot such as a weekly review, an event trigger's skill, a mode the schedule doesn't name) is
  ``manual``: never one of the schedule's kinds, so never mistaken for one.
- **Duplicates follow #218's redundant-run policy** (``SCOUT_REDUNDANT_WAIT``, :func:`redundant_policy`; the
  default is ``enforce`` for dreaming and research, ``warn`` for the scout and respond runners). A run whose
  policy is ``enforce``, of a scheduled kind, and not a one-off or an event trigger's run, is queued under its kind:
  a second such run while one is queued is redundant (its row says ``skipped_redundant``; the held entry's expiry
  moves to the later of the two), and the entry is dropped as ``skipped_redundant`` once a run of its kind
  finishes ``ok`` after it asked for the lock (superseded), exactly as #218 would have skipped it at the lock;
  any run of the kind but a one-off stands in, as #218's witness does.
  Every other run is queued as itself (:func:`entry_key`: its kind, slot or trigger, request time and run id), so a
  briefing, a consolidation, a manual slot or a trigger's run is never folded into another run, as #218 runs
  them. At most ``MAX_ENTRIES`` runs wait; past that a run is not queued and its row says ``skipped_lock``.
- **An expiry** (:func:`expiry_for`): two hours after the run first asked for the lock (``QUEUE_TTL``), and never
  past its slot's missed window, the time the owner set for how late a slot may still run. Two hours because the
  longest kind of run (dreaming) takes about 15 minutes, so a lock busy for two hours means a wedged holder (the
  reaper's own ceiling is two hours of no progress, ``SCOUT_LOCK_MAX_AGE_SECS``), and because scheduled slots are
  two to four hours apart: past that, the next slot of the kind does the work. A respond run expires after
  ``RESPOND_TTL`` (50 minutes), before the Telegram source's own ``DISPATCH_TIMEOUT`` (60 minutes) hands its
  messages to a new respond run, so the two never answer the same messages. An entry that expires is dropped and
  its run's row says ``skipped_lock``, the outcome a lost wait had before the queue, finished at its expiry.
- **Still wanted**: a queued run whose slot left the schedule, or whose trigger left triggers.yaml, is dropped as
  ``skipped_lock`` (``drain``'s ``wanted``).
- **One start per tick**, in :data:`KINDS` order (a person waits on a respond run; then the schedule's own
  priority), oldest request first within a kind, and only while no run is going or starting. A tick that fired a
  slot starts no queued run: the next tick does, once that run has ended.
- A queued run that loses the lock again (another run took it between the tick's look and its own) is queued
  again under its first request time, so its expiry never moves.
- The queue's flock is held only for reading and writing the file: the look at the ledger, the process table and
  the network happen outside it, so a runner's ``add`` never waits on them.

``.scout-state/run-queue.json`` and its lock are protected from runs (``hook_paths.SCHEDULE_FILES``): the tick
starts what the queue names, outside any run. And ``add`` refuses a caller that is part of the run holding the
lock: only a runner that lost the wait may queue.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import fcntl
import json
import os
import re
import subprocess
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from scout import paths, run_state, safe_write
from scout import run_id as run_ids

QUEUE_FILENAME = "run-queue.json"
QUEUE_LOCK_FILENAME = "run-queue.lock"
QUEUE_VERSION = 1

# The kinds of run, in the order a drain starts them. `manual` is everything the schedule's types don't name.
KINDS = ("respond", "briefing", "consolidation", "dreaming", "research", "manual")
# The kinds whose runs one queued run can stand in for, under an `enforce` redundant-run policy (#218).
FOLDED_KINDS = ("briefing", "consolidation", "dreaming", "research")
REDUNDANT_POLICIES = ("off", "warn", "enforce")
MAX_ENTRIES = 16
RUNNER_SCRIPTS = {
    "scout": "run-scout.sh",
    "dreaming": "run-dreaming.sh",
    "research": "run-research.sh",
    "respond": "run-respond.sh",
}
TRIGGERS = ("schedule", "heartbeat", "manual", "event")

QUEUE_TTL = _dt.timedelta(hours=2)
RESPOND_TTL = _dt.timedelta(minutes=50)  # < telegram_inbound.ledger.DISPATCH_TIMEOUT (60 min)

# `scoutctl run-queue add` exit codes, read by scout-lock.sh's scout_lock_lost.
ADD_QUEUED = 0
ADD_NOT_QUEUED = 3  # expired already, refused, or invalid: the run's row says skipped_lock
ADD_DUPLICATE = 4  # a run of its kind is already queued: the run's row says skipped_redundant

QUEUED = "queued"  # the ledger outcome of a run that lost its wait and was queued

_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
EVENT_PAYLOAD_DIR = Path(".scout-cache") / "trigger-events"  # triggers.actions.run_skill.EVENT_PAYLOAD_DIR


@dataclass
class Entry:
    """One queued run: enough to start the same run again."""

    kind: str
    runner: str  # scout | dreaming | research | respond (SCOUT_RUNNER_KIND)
    mode: str  # the runner's MODE
    slot: str  # SCOUT_FORCE_MODE as the run had it, or ""
    trigger: str  # schedule | heartbeat | manual | event
    requested_at: int  # epoch: when the run first asked for the lock
    queued_at: int
    expires_at: int
    log: str = ""  # the first run's log, by name
    trigger_id: str = ""
    event_path: str = ""  # a trigger run's event file (SCOUT_TRIGGER_EVENT_PATH)
    times: int = 1  # how many times a run of it has been queued
    folded: bool = False  # queued under its kind: one run of the kind stands in for the others (#218 enforce)
    run_id: str = ""  # the id of the run that was queued (SCOUT_RUN_ID, #941); its expired or superseded row keeps it
    # SCOUT_AGENT_RUNTIME and SCOUT_MODEL as the run was started with: a run asked for on this machine's model must
    # never start again on Claude Code.
    agent_runtime: str = ""
    model: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Entry | None:
        try:
            entry = cls(**{f: data[f] for f in cls.__dataclass_fields__ if f in data})
        except TypeError:
            return None
        return entry if _valid(entry) else None


def _valid(e: Entry) -> bool:
    """Every field in the shape add writes: an entry nobody else could have written is never started."""
    ints = (e.requested_at, e.queued_at, e.expires_at, e.times)
    if not all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in ints):
        return False
    if not isinstance(e.folded, bool) or (e.folded and e.kind not in FOLDED_KINDS):
        return False
    strs = (
        *(e.kind, e.runner, e.mode, e.slot, e.trigger, e.log),
        *(e.trigger_id, e.event_path, e.run_id, e.agent_runtime, e.model),
    )
    if not all(isinstance(s, str) for s in strs):
        return False
    return (
        e.kind in KINDS
        and e.runner in RUNNER_SCRIPTS
        and e.trigger in TRIGGERS
        and bool(_NAME_RE.fullmatch(e.mode))
        and (not e.slot or bool(_NAME_RE.fullmatch(e.slot)))
        and (not e.trigger_id or bool(_NAME_RE.fullmatch(e.trigger_id)))
        and (not e.log or bool(_NAME_RE.fullmatch(e.log)))
        and (not e.event_path or Path(e.event_path).is_absolute())
        and (not e.run_id or run_ids.valid(e.run_id))
        and all(not s or (len(s) <= 100 and s.isprintable()) for s in (e.agent_runtime, e.model))
    )


# ----- kind and expiry ------------------------------------------------------


def _one_off(*names: str) -> str | None:
    """The kind of a one-off run (``scoutctl schedule run-once``) one of ``names`` is, or None."""
    from scout.schedule import ONE_OFF_RUNS

    for kind, run in ONE_OFF_RUNS.items():
        if run.mode in names:
            return kind
    return None


def kind_of(runner: str | None, mode: str, slot: str = "", schedule: Any = None, *, trigger_id: str = "") -> str | None:
    """The kind of run (:data:`KINDS`) a runner, mode and slot make, or None for an unknown runner.

    Only what says what the run is counts: the respond runner; an event trigger's run (``manual``: a skill, whatever
    its name); the slot's own type in the schedule (a ``manual`` slot stays manual); a one-off mode; the dreaming
    and research runners. A scout run the schedule doesn't name is ``manual``, never guessed from its name.
    """
    if runner not in RUNNER_SCRIPTS:
        return None
    if runner == "respond":
        return "respond"
    if trigger_id:
        return "manual"
    if schedule is not None:
        for key in (slot, mode):
            if key and key in schedule:
                return str(schedule[key].type.value)
    one_off = _one_off(slot, mode)
    if one_off is not None:
        return one_off
    return runner if runner in ("dreaming", "research") else "manual"


def redundant_policy(runner: str, env: Mapping[str, str]) -> str:
    """#218's redundant-run policy for ``runner``, as scripts/scout-lock.sh reads it (``SCOUT_REDUNDANT_WAIT``)."""
    policy = env.get("SCOUT_REDUNDANT_WAIT", "")
    if policy in REDUNDANT_POLICIES:
        return policy
    return "enforce" if runner in ("dreaming", "research") else "warn"


def entry_key(e: Entry) -> str:
    """The queue's key for ``e``: its kind when it is folded (one run of the kind stands in for the rest), else the
    run itself: what it runs, when it first asked for the lock, and its run id, so two runs of one mode that asked in
    the same second are two entries. A folded run started on a runtime or model of its own stands in only for runs
    started on the same ones."""
    if e.folded:
        return ".".join(part for part in (e.kind, e.agent_runtime, e.model) if part)
    key = f"{e.kind}.{e.trigger_id or e.slot or e.mode}.{e.requested_at}"
    return f"{key}.{e.run_id}" if e.run_id else key


def expiry_for(
    kind: str, requested: _dt.datetime, *, slot: str = "", trigger: str = "", schedule: Any = None
) -> _dt.datetime:
    """When a queued run of ``kind`` first asked for the lock at ``requested`` stops being worth starting (see the
    module docstring). A slot's scheduled run never outlives its slot's missed window: the cap applies when the
    tick fired it (``trigger`` schedule) inside that window. Run now on a slot is a person's run, with no window."""
    expires = requested + (RESPOND_TTL if kind == "respond" else QUEUE_TTL)
    if schedule is not None and trigger == "schedule" and slot and slot in schedule:
        from scout.scripts.schedule_tick import _due_target

        sl = schedule[slot]
        target = _due_target(sl, requested.astimezone(_local_tz()))
        closes = sl.closes(target) if target is not None else None
        if target is not None and closes is not None and target <= requested <= closes:
            expires = min(expires, closes)
    return expires


def _local_tz() -> _dt.tzinfo:
    from scout.scripts.schedule_tick import _now

    tz = _now().tzinfo
    return tz if tz is not None else _dt.UTC


def _epoch(dt: _dt.datetime) -> int:
    return int(dt.timestamp())


def _at(epoch: int) -> _dt.datetime:
    return _dt.datetime.fromtimestamp(epoch, _dt.UTC)


# ----- the file ---------------------------------------------------------------


def queue_path(vault: Path) -> Path:
    return paths.state_dir(vault) / QUEUE_FILENAME


@contextlib.contextmanager
def _locked(vault: Path) -> Iterator[None]:
    """The queue's own flock (blocking: every holder is a few file operations). Never through a link."""
    state = paths.state_dir(vault)
    state.mkdir(parents=True, exist_ok=True)
    with safe_write.open_lock(state / QUEUE_LOCK_FILENAME, mode=0o600) as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def read(vault: Path) -> dict[str, Entry]:
    """The queued runs by :func:`entry_key`. A missing, unreadable or malformed file is an empty queue; a
    malformed entry is left out."""
    try:
        with safe_write.open_read(queue_path(vault), encoding="utf-8") as f:
            data = json.loads(f.read(1 << 20))
    except (OSError, ValueError):
        return {}
    raw = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Entry] = {}
    for key, item in raw.items():
        entry = Entry.from_dict(item) if isinstance(item, dict) else None
        if entry is not None and entry_key(entry) == key:
            out[key] = entry
    return out


def _write(vault: Path, entries: Mapping[str, Entry]) -> None:
    doc = {"version": QUEUE_VERSION, "entries": {k: asdict(e) for k, e in sorted(entries.items())}}
    safe_write.atomic_write_text(queue_path(vault), json.dumps(doc, indent=2) + "\n", mode=0o600)


# ----- add ----------------------------------------------------------------------


@dataclass(frozen=True)
class AddResult:
    code: int  # ADD_QUEUED | ADD_NOT_QUEUED | ADD_DUPLICATE
    message: str
    entry: Entry | None = None


def _ancestors(pid: int) -> set[int]:
    """``pid`` and every process it descends from (one ``ps`` call); just ``pid`` when ``ps`` can't run."""
    chain = {pid}
    try:
        out = subprocess.run(
            ["/bin/ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=10, check=False
        ).stdout
    except Exception:  # noqa: BLE001 - can't read the table: only the caller itself is known
        return chain
    parent: dict[int, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            parent[int(parts[0])] = int(parts[1])
    cur = parent.get(pid)
    while cur is not None and cur > 1 and cur not in chain and len(chain) < 256:
        chain.add(cur)
        cur = parent.get(cur)
    return chain


def add(
    vault: Path,
    *,
    runner: str,
    mode: str,
    run_start: int,
    log: str = "",
    env: Mapping[str, str] | None = None,
    now: _dt.datetime | None = None,
    schedule: Any = None,
    ancestors: Callable[[int], set[int]] = _ancestors,
) -> AddResult:
    """Queue the run that just lost its wait for the session lock (see the module docstring).

    ``env`` is the runner's environment: ``SCOUT_FORCE_MODE``, ``SCOUT_TRIGGER``, ``SCOUT_TRIGGER_ID``,
    ``SCOUT_TRIGGER_EVENT_PATH``, ``SCOUT_AGENT_RUNTIME``, ``SCOUT_MODEL``, and ``SCOUT_QUEUED_SINCE`` for a run the
    queue started that lost the lock again.
    """
    env = os.environ if env is None else env
    now = now if now is not None else _dt.datetime.now(_dt.UTC)
    state = run_state.run_state(vault)
    if state.holder is not None and state.holder in ancestors(os.getpid()):
        return AddResult(ADD_NOT_QUEUED, "refused: this is part of the run holding the lock, which can't queue a run")
    if env.get("SCOUT_RESUME_RUN"):
        # It continues a run that died partway (scout.lost_runs). Started again from here it would start from the top;
        # as a lost wait, the tick offers its slot again as the same resume.
        return AddResult(ADD_NOT_QUEUED, "not queued: this run continues one that died, which the schedule tick starts")
    slot = env.get("SCOUT_FORCE_MODE", "")
    since = env.get("SCOUT_QUEUED_SINCE", "")
    requested = int(since) if since.isdigit() and 0 < int(since) <= run_start else run_start
    trigger_id = env.get("SCOUT_TRIGGER_ID", "")
    trigger = env.get("SCOUT_TRIGGER", "")
    if trigger not in TRIGGERS:  # as run-outcome.sh's run_trigger reads it
        trigger = "event" if trigger_id else "schedule" if slot else "manual"
    kind = kind_of(runner, mode, slot, schedule, trigger_id=trigger_id)
    folded = (
        kind in FOLDED_KINDS
        and redundant_policy(runner, env) == "enforce"
        and trigger != "event"
        and _one_off(slot, mode) is None
    )
    entry = Entry(
        kind=kind or "",
        runner=runner,
        mode=mode,
        slot=slot,
        trigger=trigger,
        requested_at=requested,
        queued_at=_epoch(now),
        expires_at=0,
        log=Path(log).name if log else "",
        trigger_id=trigger_id,
        event_path=_event_path(vault, env.get("SCOUT_TRIGGER_EVENT_PATH", "")),
        folded=folded,
        run_id=run_ids.current(env) or "",
        agent_runtime=env.get("SCOUT_AGENT_RUNTIME", "").strip(),
        model=env.get("SCOUT_MODEL", "").strip(),
    )
    if kind is None or not _valid(entry):
        return AddResult(
            ADD_NOT_QUEUED, f"not queued: can't tell what to start again (runner {runner!r}, mode {mode!r})"
        )
    entry.expires_at = _epoch(expiry_for(kind, _at(requested), slot=slot, trigger=trigger, schedule=schedule))
    if entry.expires_at <= entry.queued_at:
        return AddResult(
            ADD_NOT_QUEUED,
            f"not queued: a {kind} run asked for at {_clock(requested)} expired at {_clock(entry.expires_at)}",
        )
    key = entry_key(entry)
    with _locked(vault):
        entries = read(vault)
        held = entries.get(key)
        if held is not None:
            held.expires_at = max(held.expires_at, entry.expires_at)
            _write(vault, entries)
            if held.folded:
                return AddResult(
                    ADD_DUPLICATE,
                    f"a {kind} run ({held.mode}, asked for at {_clock(held.requested_at)}) is already queued; "
                    f"it does this run's work (now until {_clock(held.expires_at)})",
                    held,
                )
            return AddResult(ADD_QUEUED, f"already queued: this run (until {_clock(held.expires_at)})", held)
        if len(entries) >= MAX_ENTRIES:
            return AddResult(ADD_NOT_QUEUED, f"not queued: {len(entries)} runs are waiting already")
        if since.isdigit():
            entry.times = 2  # a run the queue started that lost the lock again
        entries[key] = entry
        _write(vault, entries)
    return AddResult(
        ADD_QUEUED,
        f"queued: the next schedule tick after the lock frees starts it again (until {_clock(entry.expires_at)})",
        entry,
    )


def _event_path(vault: Path, raw: str) -> str:
    """A trigger run's event file, kept only when it is one run_skill wrote (under ``.scout-cache/trigger-events``)."""
    if not raw:
        return ""
    path = Path(raw)
    folder = vault / EVENT_PAYLOAD_DIR
    if not path.is_absolute() or path.parent != folder or not _NAME_RE.fullmatch(path.name):
        return ""
    return str(path)


def _clock(epoch: int) -> str:
    return _at(epoch).astimezone(_local_tz()).strftime("%H:%M %Z").strip()


# ----- drain -------------------------------------------------------------------


@dataclass
class DrainResult:
    started: Entry | None = None
    pid: int | None = None
    expired: list[Entry] = field(default_factory=list)
    superseded: list[Entry] = field(default_factory=list)
    unwanted: list[Entry] = field(default_factory=list)  # its slot or trigger is gone
    failed: list[tuple[Entry, str]] = field(default_factory=list)
    waiting: list[str] = field(default_factory=list)  # the kinds left queued, in drain order


def _order(e: Entry) -> tuple[int, int]:
    return KINDS.index(e.kind), e.requested_at


def _superseded(entry: Entry, rows: list[Any], schedule: Any) -> bool:
    """Whether a folded entry's work is done: a run of its kind finished ok after it asked for the lock. As in #218's
    witness (scripts/scout-lock.sh), a one-off never stands in for it; any other run of the kind does, whatever
    started it. An event trigger's own run is never folded (``add``), but its ok row can stand in."""
    if not entry.folded:
        return False
    since = _at(entry.requested_at)
    return any(
        r.outcome == "ok"
        and r.finished_at > since
        and _one_off(r.slot or "", r.mode or "") is None
        and kind_of(r.runner, r.mode or "", r.slot or "", schedule) == entry.kind
        for r in rows
    )


def drain(
    vault: Path,
    *,
    now: _dt.datetime,
    busy: Callable[[], bool],
    spawn: Callable[[Entry], int],
    outcomes: Callable[[], list[Any]],
    schedule: Any = None,
    ready: Callable[[], bool] = lambda: True,
    wanted: Callable[[Entry], bool] = lambda _e: True,
) -> DrainResult:
    """Settle the queue and start at most one queued run (see the module docstring).

    Expired, superseded and unwanted entries are dropped whatever is going on. A run starts only when ``busy()``
    says no run is going or starting and ``ready()`` (the network) says yes; both are asked outside the queue's
    lock, as is ``outcomes()``, so a runner's ``add`` never waits on them. ``spawn`` starts the entry's runner and
    returns its PID; the entry is removed first, so a spawn that fails loses that run as it was lost before the
    queue, recorded in ``failed``. The caller records the rows and events.
    """
    result = DrainResult()
    peek = read(vault)  # written atomically: a look needs no lock
    if not peek:
        return result
    rows = outcomes() if any(e.folded for e in peek.values()) else []
    stamp = _epoch(now)
    with _locked(vault):
        entries = read(vault)
        for key in list(entries):
            entry = entries[key]
            if entry.expires_at <= stamp:
                result.expired.append(entries.pop(key))
            elif not wanted(entry):
                result.unwanted.append(entries.pop(key))
            elif _superseded(entry, rows, schedule):
                result.superseded.append(entries.pop(key))
        _write(vault, entries)
    pick: Entry | None = None
    if entries and not busy() and ready():
        with _locked(vault):
            entries = read(vault)
            live = [e for e in entries.values() if e.expires_at > stamp]
            if live:
                pick = min(live, key=_order)
                del entries[entry_key(pick)]
                _write(vault, entries)
    result.waiting = [e.kind for e in sorted(entries.values(), key=_order)]
    if pick is not None:
        try:
            result.pid = spawn(pick)
            result.started = pick
        except (OSError, ValueError) as exc:
            result.failed.append((pick, f"{type(exc).__name__}: {exc}"))
    return result


def spawn_env(vault: Path, entry: Entry, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment a queued run starts with: the tick's, as for a slot, plus what makes it the same run."""
    env = dict(os.environ if base is None else base)
    # The run id too: the run started again is a run of its own, and whatever starts it gives it one (#941).
    for name in (
        "SCOUT_TRIGGER_ID",
        "SCOUT_TRIGGER_EVENT_PATH",
        "SCOUT_QUEUED_SINCE",
        "SCOUT_MODE",
        run_ids.ENV,
        run_ids.FRESH_ENV,
    ):
        env.pop(name, None)
    env["SCOUT_FORCE_MODE"] = entry.slot or entry.mode
    env["SCOUT_DATA_DIR"] = str(vault)
    env["SCOUT_READER"] = "autonomous"
    env["SCOUT_TRIGGER"] = entry.trigger
    env["SCOUT_QUEUED_SINCE"] = str(entry.requested_at)
    if entry.trigger_id:
        env["SCOUT_TRIGGER_ID"] = entry.trigger_id
    if entry.event_path:
        env["SCOUT_TRIGGER_EVENT_PATH"] = entry.event_path
    if entry.agent_runtime:
        env["SCOUT_AGENT_RUNTIME"] = entry.agent_runtime
    if entry.model:
        env["SCOUT_MODEL"] = entry.model
    return env


def record_row(vault: Path, entry: Entry, outcome: str, why: str, *, finished: int | None = None) -> None:
    """Write the ledger row of a queued run that will not run (``skipped_lock`` when it expired,
    ``skipped_redundant`` when superseded) through the vault's own writer, scripts/run-outcome.sh, as the runner
    would have; and say why in the run's log. Detached: the writer also runs ``scoutctl health notify``, which
    must not hold the tick. Best effort: a vault without the writer gets no row, as a runner without it does.
    ``finished`` (epoch) is the row's finish time when it isn't now: an expired run ended at its expiry."""
    logs = paths.logs_dir(vault)
    log = logs / entry.log if entry.log else None
    if log is not None:
        with contextlib.suppress(OSError), safe_write.open_append(log) as f:
            f.write(f"=== Queued run not started: {why} — recorded as {outcome} ===\n")
    writer = vault / "scripts" / "run-outcome.sh"
    if not os.access(writer, os.X_OK):
        return
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    env.update(
        SCOUT_DATA_DIR=str(vault),
        SCOUT_RUNNER_KIND=entry.runner,
        SCOUT_TRIGGER=entry.trigger,
        SCOUT_QUEUED_SINCE=str(entry.requested_at),
    )
    if entry.slot:
        env["SCOUT_FORCE_MODE"] = entry.slot
    if entry.trigger_id:
        env["SCOUT_TRIGGER_ID"] = entry.trigger_id
    if finished is not None:
        env["SCOUT_FINISHED_AT"] = str(finished)
    if entry.run_id:  # the row joins the queued run's own `queued` row and its run events
        env[run_ids.ENV] = entry.run_id
    with contextlib.suppress(OSError):
        subprocess.Popen(
            [str(writer), "record", entry.mode, "0", str(entry.requested_at), str(log or ""), outcome],
            cwd=str(vault),
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


__all__ = [
    "ADD_DUPLICATE",
    "ADD_NOT_QUEUED",
    "ADD_QUEUED",
    "FOLDED_KINDS",
    "KINDS",
    "MAX_ENTRIES",
    "QUEUED",
    "QUEUE_TTL",
    "RESPOND_TTL",
    "AddResult",
    "DrainResult",
    "Entry",
    "add",
    "drain",
    "entry_key",
    "expiry_for",
    "kind_of",
    "read",
    "record_row",
    "redundant_policy",
    "spawn_env",
]
