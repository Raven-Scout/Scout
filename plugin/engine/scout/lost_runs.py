"""Runs that died partway: a power cut, a crash or a restart ended the runner before it wrote its ledger row (#1181).

A runner writes its row (``run-outcome.sh``) after its session. One that dies before that leaves none, so its slot
stayed "fired", its work half done, until the next day. The schedule tick calls :func:`settle` first thing: it finds
such runs, writes the row each could not write (``failure_class: interrupted``), and the rest follows from the row as
for any other run: run health and the app show it, and ``schedule_tick._clears_at`` offers its slot again, from its
commits when it made any (:func:`resume_target`, then ``claude-with-retry.sh``) and from the top when it made none.

**What counts as dead.** A completed run whose last events were lost (a full disk) must not look dead, so a missing
row is never enough. The run's own events (``run-events.jsonl``) must show that its session never ended, and one of:

- the session lock was left behind. A runner removes it on every exit but a kill or a power cut. It is read where the
  runner left it, or at :data:`DIED_SUFFIX`, where whoever took the lock over put it. It names the runner's PID and
  its mtime is when the runner took it. The runner's process group must be gone too, and so must the session's own
  (``agent-runtime exec`` starts it in one and records it): a session can outlive its runner;
- the runner's EXIT trap ended the run in the middle of its session (a signal), and the computer started again after
  that. With no restart since, a person stopped it: it is left as it was, and stays so if the computer restarts later.

**Its commits** are the broker's exact record of the one broker the run had, else what landed in the vault while it
ran (:mod:`scout.run_resume`), as for a run the retry wrapper resumes.

**Its spend** never reached the usage tracker, which the runner writes last. It is written here, before the slot is
offered again, so the budget check counts it (``run_cost.record_lost``); a spend nobody can read counts as the run's
whole cap.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scout import jsonl_log, paths, run_resume, run_state, run_steps, safe_write
from scout import run_id as run_ids

if TYPE_CHECKING:
    from scout.health import OutcomeRow

FAILURE_CLASS = "interrupted"
STEP = "interrupted"  # the run-events.jsonl step the finding is recorded as, under the lost run's id
DIED_SUFFIX = ".died"  # scout-lock.sh and bootstrap_lock move a dead holder's session lock here
RESUME_ENV = "SCOUT_RESUME_RUN"  # the run id a runner's session continues; claude-with-retry.sh reads and drops it
STATE_FILENAME = "lost-runs.json"
LOOKBACK = timedelta(days=1)  # before the last look (before now on the first): how old a run can still be found
# The lock's mtime against the run's own events: it is written between the run's start and its next step.
_LOCK_SLACK = timedelta(seconds=120)
# How long before a power cut the progress watcher last wrote (run_progress samples every 60 to 200 s), at most: a
# commit made in between must still count as the run's.
_WATCHER_LAG = timedelta(minutes=4)
_LOG_HEAD_BYTES = 256 * 1024
_RUNTIME_LINE = re.compile(r"^=== agent runtime: ([a-z0-9][a-z0-9-]{0,40}) ===$", re.MULTILINE)
_MODEL_LINE = re.compile(r"^=== model: ([a-z0-9][a-z0-9.-]{0,80}) ===$", re.MULTILINE)
_CAP_ARG = re.compile(r'--max-budget-usd ("?)(\d+(?:\.\d+)?)\1(?=\s)')
_RUNNERS = frozenset({"scout", "dreaming", "research", "respond"})


@dataclass(frozen=True)
class DeadLock:
    """A session lock whose holder is gone: its PID, when it was taken, and when it died at the latest."""

    pid: int
    taken: datetime
    died_by: datetime


@dataclass(frozen=True)
class Run:
    """A run whose session never ended, from the events its runner wrote."""

    run_id: str
    pid: int
    mode: str
    runner: str | None
    began: datetime
    session: datetime | None  # when its session started; None when it never did
    last: datetime  # its last event before any EXIT trap's
    trapped: datetime | None  # when its EXIT trap ended it
    resumed: bool
    groups: tuple[int, ...] = ()  # the process groups its sessions led (run_steps.SESSION_GROUP)


@dataclass(frozen=True)
class Lost:
    run: Run
    ended: datetime


def boot_time() -> datetime | None:
    """When this computer last started, or None when it can't be told."""
    try:
        if sys.platform == "darwin":
            # Every tick asks, so no process is started: kern.boottime is a struct timeval, its first 8 bytes seconds.
            import ctypes

            value = (ctypes.c_int64 * 2)()
            size = ctypes.c_size_t(ctypes.sizeof(value))
            failed = ctypes.CDLL(None).sysctlbyname(b"kern.boottime", value, ctypes.byref(size), None, 0)
            seconds = 0 if failed else value[0]
        else:
            found = re.search(r"^btime (\d+)$", Path("/proc/stat").read_text(encoding="ascii"), re.MULTILINE)
            seconds = int(found.group(1)) if found else 0
        return datetime.fromtimestamp(seconds, UTC) if seconds > 0 else None
    except (OSError, ValueError, AttributeError, OverflowError):
        return None


def _group_alive(pid: int) -> bool:
    """Whether anything is left in the process group ``pid`` led: a runner's session can outlive it."""
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.lstat().st_mtime, UTC)
    except OSError:
        return None


def dead_locks(vault: Path, *, now: datetime) -> list[DeadLock]:
    """The locks dead runs left: the session lock itself when its holder is gone, and the last one taken over."""
    from scout.scripts import bootstrap_lock

    lock = run_state.session_lock(vault)
    found: list[DeadLock] = []
    pid, taken = bootstrap_lock._read_lock_pid(lock), _mtime(lock)
    if pid is not None and pid > 1 and taken is not None and not bootstrap_lock._holds(lock, pid):
        # The progress watcher's line is still there when what ended the runner ended the watcher too (a power cut).
        alive = lock.with_name(lock.name + ".alive")
        try:
            named = alive.read_text(encoding="utf-8").split()[1:2] == [str(pid)]
        except (OSError, UnicodeDecodeError):
            named = False
        seen = _mtime(alive) if named else None
        found.append(DeadLock(pid, taken, min(seen + _WATCHER_LAG, now) if seen is not None and seen >= taken else now))
    died = lock.with_name(lock.name + DIED_SUFFIX)
    pid, taken = bootstrap_lock._read_lock_pid(died), _mtime(died)
    if pid is not None and pid > 1 and taken is not None:
        try:
            moved = datetime.fromtimestamp(died.lstat().st_ctime, UTC)  # a rename sets it: when it was taken over
        except OSError:
            moved = now
        found.append(DeadLock(pid, taken, min(max(moved, taken), now)))
    return found


def unended(events: Iterable[Mapping[str, Any]], *, since: datetime) -> list[Run]:
    """The runs that began at or after ``since`` and whose events stop before or inside their session. Only the
    runner's own events say how far it got (its PID); a run with any step after its session is not one."""
    by_run: dict[str, list[tuple[datetime, Mapping[str, Any]]]] = {}
    for row in events:
        rid, at = row.get("run_id"), jsonl_log.parse_ts(row.get("ts"))
        if isinstance(rid, str) and run_ids.valid(rid) and at is not None and row.get("step") != "spawn":
            by_run.setdefault(rid, []).append((at, row))
    found = []
    for rid, rows in by_run.items():
        run = _unended(rid, rows)
        if run is not None and run.began >= since:
            found.append(run)
    return found


def _unended(rid: str, rows: list[tuple[datetime, Mapping[str, Any]]]) -> Run | None:
    began, first = rows[0]
    pid, mode = first.get("pid"), first.get("mode")
    if (first.get("step"), first.get("event")) != ("run", run_steps.EVENT_START):
        return None  # its start was rotated away, or it isn't a runner's
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1 or not isinstance(mode, str) or not mode:
        return None
    mine = [(at, r) for at, r in rows if r.get("pid") == pid]
    session: datetime | None = None
    trapped: datetime | None = None
    last = began
    for at, row in mine:
        step, event = row.get("step"), row.get("event")
        if trapped is not None or step in ("outcome", "queue"):
            return None  # it wrote on after its end, or it got as far as its own row
        if (step, event) == ("run", run_steps.EVENT_END):
            trapped = at
            continue
        if session is not None:
            return None  # its session ended, or a step after it began
        if (step, event) == ("session", run_steps.EVENT_START):
            session = at
        last = at
    runner = first.get("runner")
    return Run(
        run_id=rid,
        pid=pid,
        mode=mode,
        runner=runner if runner in _RUNNERS else None,
        began=began,
        session=session,
        last=last,
        trapped=trapped,
        resumed=any(r.get("step") == run_resume.RESUME_STEP and r.get("action") == "resume" for _, r in rows),
        groups=tuple({g for _, r in rows if (g := _group_of(r)) is not None}),
    )


def _group_of(row: Mapping[str, Any]) -> int | None:
    pgid = row.get("pgid") if row.get("step") == run_steps.SESSION_GROUP else None
    return pgid if isinstance(pgid, int) and not isinstance(pgid, bool) and pgid > 1 else None


def judge(
    runs: Iterable[Run],
    *,
    locks: Iterable[DeadLock],
    boot: datetime | None,
    stopped: Iterable[str] = (),
) -> tuple[list[Lost], set[str], bool]:
    """Which of ``runs`` died, which a person stopped, and whether one can't be judged yet (its session lives on).

    ``stopped``: the runs an earlier look found stopped, which a later restart doesn't change.
    """
    lost: list[Lost] = []
    people: set[str] = set()
    known, held, waiting = frozenset(stopped), list(locks), False
    for run in runs:
        if run.trapped is not None:
            if run.session is None:
                continue  # stopped or failed before its session: the tick's own rules (_killed_before_session)
            if run.run_id in known or boot is None or boot <= run.trapped:
                people.add(run.run_id)
            else:
                lost.append(Lost(run, run.trapped))
            continue
        lock = next(
            (k for k in held if k.pid == run.pid and run.began - _LOCK_SLACK <= k.taken <= run.last + _LOCK_SLACK), None
        )
        if lock is None:
            continue
        restarted = boot is not None and boot > run.last
        if not restarted and any(_group_alive(g) for g in (run.pid, *run.groups)):
            waiting = True
            continue
        ended = max(lock.died_by, run.last)
        if restarted and boot is not None:
            ended = max(min(ended, boot), run.last)
        lost.append(Lost(run, ended))
    return lost, people, waiting


def commits_of(vault: Path, started: datetime, ended: datetime) -> run_resume.Commits | None:
    """The commits of the run whose session started at ``started`` and died by ``ended``: its broker's exact record,
    else what landed in that time. None when neither can say."""
    from scout.changes import run_commits

    try:
        # The session lock keeps a vault's runs apart, so a broker started in that time was this run's.
        brokers = {b.run for b in run_commits.broker_runs(vault, started) if b.ts <= ended}
        exact = run_commits.broker_commits(vault, brokers.pop()) if len(brokers) == 1 else None
    except Exception:  # noqa: BLE001 - an unreadable ledger is no record: the window, worded as such
        exact = None
    if exact is not None:
        return run_resume.Commits(exact, True)
    window = run_resume.commits_since(vault, int(started.timestamp()), until=int(ended.timestamp()))
    return None if window is None else run_resume.Commits(window, False)


def _run_log(logs: Path, run: Run) -> tuple[str | None, str]:
    """The run's log by name, and what it held before its session: the log whose head names the run's id."""
    from scout.health import _RUN_LOG_GLOBS

    floor = run.began.timestamp() - 120
    for glob in _RUN_LOG_GLOBS:
        for path in logs.glob(glob):
            try:
                if path.is_symlink() or path.stat().st_mtime < floor:
                    continue
                with path.open("rb") as f:
                    head = f.read(_LOG_HEAD_BYTES).decode("utf-8", "replace")
            except OSError:
                continue
            if f"=== run id: {run.run_id} ===" in head:
                return path.name, head
    return None, ""


def _trigger(logs: Path, run: Run) -> str:
    """What started the run, from the event that named it when it was spawned; ``manual`` when none did."""
    for day in (run.began - timedelta(days=1), run.began):
        path = logs / f"{run_state.EVENT_LOG_PREFIX}{day.astimezone(UTC):%Y-%m-%d}.jsonl"
        for row in jsonl_log.read(path):
            payload = row.get("payload")
            if not isinstance(payload, dict) or payload.get("run_id") != run.run_id:
                continue
            kind = row.get("kind")
            if kind == "slot.fired":
                return "manual" if payload.get("manual") else "schedule"
            if kind == "trigger.fired":
                return "event"
            if kind == "queue.fired" and payload.get("trigger") in ("schedule", "heartbeat", "manual", "event"):
                return str(payload["trigger"])
    return "manual"


def _row(vault: Path, lost: Lost, *, log: str | None, head: str) -> dict[str, Any]:
    """The ledger row the run could not write, as run-outcome.sh shapes it. ``lost_commits``: its commits, or None
    when they couldn't be counted."""
    run = lost.run
    started = run.session or run.began
    commits = run_resume.Commits((), True) if run.session is None else commits_of(vault, run.session, lost.ended)
    landed = run_resume.commits_since(vault, int(started.timestamp()), until=int(lost.ended.timestamp()))
    row: dict[str, Any] = {
        "slot": run.mode,
        "mode": run.mode,
        "started_at": int(started.timestamp()),
        "finished_at": int(lost.ended.timestamp()),
        "duration_s": max(0, int(lost.ended.timestamp()) - int(started.timestamp())),
        "exit_code": 1,  # it never gave one
        "failure_class": FAILURE_CLASS,
        "outcome": "failed",
        "log": log,
        "trigger": _trigger(paths.logs_dir(vault), run),
        "commits_in_window": None if landed is None else len(landed),
        "newest_commit": landed[-1][:9] if landed else None,
        "run_id": run.run_id,
        "lost_commits": None if commits is None else min(len(commits.shas), run_resume.MAX_COMMIT_COUNT),
    }
    if run.runner:
        row["runner"] = run.runner
    if run.resumed:
        row["resumed"] = True
    for key, line in (("agent_runtime", _RUNTIME_LINE), ("model", _MODEL_LINE)):
        # The first such line: the runner's own, written before the session could write to its log.
        if found := line.search(head):
            row[key] = found.group(1)
    return row


def _append_row(vault: Path, row: dict[str, Any]) -> bool:
    from scout.health import LEDGER_NAME

    try:
        # Never rotated here: nothing rotates the ledger.
        jsonl_log.append(paths.logs_dir(vault) / LEDGER_NAME, row, max_bytes=sys.maxsize)
    except (OSError, ValueError) as exc:
        print(f"scout: lost runs: ledger row not written: {type(exc).__name__}", file=sys.stderr)
        return False
    return True


def _notify(vault: Path) -> None:
    """``scoutctl health notify``, detached, as run-outcome.sh runs it after every row."""
    from scout._spawn import python_module_argv

    env = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER", run_ids.ENV)}
    env["SCOUT_DATA_DIR"] = str(vault)
    try:
        subprocess.Popen(
            python_module_argv("scout", "health", "notify", "--quiet"),
            cwd=str(Path.home()),
            env=env,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        print(f"scout: lost runs: health not notified: {type(exc).__name__}", file=sys.stderr)


def _read_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _signature(vault: Path, locks: list[DeadLock], boot: datetime | None) -> list[Any]:
    """What a look depends on. The same as at the last look: nothing new can have died, so the events aren't read."""
    try:
        st = run_steps.events_path(vault).stat()
        events = [st.st_mtime_ns, st.st_size]
    except OSError:
        events = []
    # The start time can move by a second or two when the clock is set: that costs one look, nothing more.
    return [events, [[k.pid, int(k.taken.timestamp())] for k in locks], int(boot.timestamp()) if boot else None]


def settle(vault: Path, *, now: datetime | None = None, notify: Callable[[Path], None] = _notify) -> list[str]:
    """Write the ledger row of every run that died partway since the last look, and return their run ids.

    The tick calls it under its own lock, before anything can start a runner. A run is settled by its row: once that
    is written it is never looked at again, and when it can't be written nothing else is done, so the next tick tries
    again.
    """
    now = (now or datetime.now(UTC)).astimezone(UTC)
    state_path = paths.state_dir(vault) / STATE_FILENAME
    state = _read_state(state_path)
    locks, boot = dead_locks(vault, now=now), boot_time()
    signature = _signature(vault, locks, boot)
    if state.get("signature") == signature:
        return []
    looked = jsonl_log.parse_ts(state.get("looked"))
    since = (min(looked, now) if looked is not None else now) - LOOKBACK
    runs = unended(run_steps.read(vault), since=since)
    done: list[str] = []
    stopped = {s for s in state.get("stopped") or [] if isinstance(s, str)} if runs else set()
    settled = True
    if runs:
        from scout.health import read_outcomes

        rowed = {r.run_id for r in read_outcomes(vault)}
        runs = [r for r in runs if r.run_id not in rowed]
        lost, stopped, waiting = judge(runs, locks=locks, boot=boot, stopped=stopped)
        settled = not waiting
        for item in sorted(lost, key=lambda x: x.ended):
            if _settle_one(vault, item):
                done.append(item.run.run_id)
            else:
                settled = False
    if settled:
        # The events just written are this look's own: the next tick reads the file once more, and finds them done.
        _write_state(state_path, {"looked": _iso(now), "signature": signature, "stopped": sorted(stopped)})
    if done:
        notify(vault)
    return done


def set_aside(vault: Path, *, now: datetime | None = None) -> None:
    """Take every run of ``vault`` that never ended as stopped by a person: the folder was just restored from a backup,
    maybe on another computer, whose start says nothing about when the old one's runs ended."""
    now = (now or datetime.now(UTC)).astimezone(UTC)
    path = paths.state_dir(vault) / STATE_FILENAME
    before = {s for s in _read_state(path).get("stopped") or [] if isinstance(s, str)}
    runs = {r.run_id for r in unended(run_steps.read(vault), since=now - 2 * LOOKBACK)}
    if runs or before:
        _write_state(path, {"looked": _iso(now), "stopped": sorted(before | runs)})


def _settle_one(vault: Path, lost: Lost) -> bool:
    log, head = _run_log(paths.logs_dir(vault), lost.run)
    row = _row(vault, lost, log=log, head=head)
    if not _append_row(vault, row):
        return False
    tags = {"mode": lost.run.mode, "commits": row["lost_commits"], "resumed": lost.run.resumed or None}
    at = run_steps.now_ms()
    ids = {"run_id": lost.run.run_id}
    run_steps.emit(vault, run_steps.EVENT_START, STEP, at, **ids, **tags)
    run_steps.emit(vault, run_steps.EVENT_END, STEP, at, status="ok", duration_ms=0, **ids, **tags)
    if lost.run.session is not None:
        _record_spend(vault, lost, runtime=row.get("agent_runtime"), model=row.get("model"))
    return True


def _record_spend(vault: Path, lost: Lost, *, runtime: str | None, model: str | None) -> None:
    from scout.agent_runtimes import registry
    from scout.scripts import run_cost

    assert lost.run.session is not None
    try:
        adapter = None if runtime in (None, registry.BUILTIN_DEFAULT) else registry.get(runtime)
        if adapter is not None and not getattr(adapter, "keeps_events", False):
            return  # a local model: billed to nobody
        run_cost.record_lost(
            lost.run.mode,
            started=lost.run.session,
            ended=lost.ended,
            run_id=lost.run.run_id,
            vault=vault,
            model=model,
            cap=_cap(vault, lost.run.runner),
            runtime=adapter,
        )
    except Exception as exc:  # noqa: BLE001 - a spend that can't be read must not keep the run from being settled
        print(f"scout: lost runs: spend not recorded: {type(exc).__name__}", file=sys.stderr)


def _cap(vault: Path, runner: str | None) -> float:
    """The runs' cap, from the runner script that passes it to every session. 0 when it can't be read."""
    if runner is None:
        return 0.0
    try:
        text = (vault / f"run-{runner}.sh").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0.0
    return max((float(c) for _, c in _CAP_ARG.findall(text)), default=0.0)


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_state(path: Path, data: dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(path, json.dumps(data, sort_keys=True) + "\n", fsync=False)
    except OSError as exc:
        print(f"scout: lost runs: {path.name} not written: {type(exc).__name__}", file=sys.stderr)


# --- what follows: resumed once, from its commits -------------------------------------------------------------------


def resume_target(rows: Iterable[OutcomeRow]) -> OutcomeRow | None:
    """The run the next one for this slot continues, from the slot's rows since its target: the newest that died with
    commits. None when none did, or one was resumed already (a run is resumed once, and never started from the top
    after that)."""
    rows = list(rows)
    if any(r.resumed for r in rows):
        return None
    dead = [r for r in rows if r.failure_class == FAILURE_CLASS and r.lost_commits and r.run_id]
    return max(dead, key=lambda r: r.finished_at, default=None)


def can_resume(vault: Path, env: Mapping[str, str] | None = None) -> bool:
    """Whether a runner started now would continue a lost run rather than start it from the top: the vault's retry
    wrapper knows how, and the owner hasn't turned resuming or retries off."""
    env = os.environ if env is None else env
    if env.get("SCOUT_RETRY_RESUME", "1") == "0" or env.get("SCOUT_RETRY_DISABLE", "0") == "1":
        return False
    if env.get("SCOUT_RETRY_MAX", "2") in ("0", "1"):
        return False
    try:
        wrapper = (vault / "scripts" / "claude-with-retry.sh").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return RESUME_ENV in wrapper


@dataclass(frozen=True)
class Resume:
    """What claude-with-retry.sh needs to continue a lost run. ``cap``: what is left of the run's own budget."""

    decision: run_resume.Decision
    commits: run_resume.Commits | None
    started: int
    cap: float | None


def resume(vault: Path, run_id: str, *, cap: float = 0.0, now: float | None = None) -> Resume:
    """Whether, and from what, a new session continues the lost run ``run_id``. Asked by the retry wrapper as the
    session is about to start, so everything is read again."""
    from scout.health import read_outcomes
    from scout.run_failure import Verdict
    from scout.scripts import run_cost

    rows = read_outcomes(vault)
    row = next((r for r in rows if r.run_id == run_id and r.failure_class == FAILURE_CLASS), None)
    if row is None:
        none = run_resume.Decision(run_resume.Action.NONE, "unknown_run", "the run ledger has no such run")
        return Resume(none, None, int(now if now is not None else time.time()), None)
    commits = commits_of(vault, row.started_at, row.finished_at)
    decision = run_resume.decide(
        Verdict(FAILURE_CLASS, True, FAILURE_CLASS),
        exit_code=1,
        commits=None if commits is None else len(commits.shas),
        resumed=int(row.resumed),
        max_attempts=2,
        exact=commits is not None and commits.exact,
    )
    left = run_cost.lost_run_cap(vault, run_id, cap=cap) if cap > 0 else None
    return Resume(decision, commits, int(row.started_at.timestamp()), left)


__all__ = [
    "DIED_SUFFIX",
    "FAILURE_CLASS",
    "LOOKBACK",
    "RESUME_ENV",
    "STATE_FILENAME",
    "STEP",
    "DeadLock",
    "Lost",
    "Resume",
    "Run",
    "boot_time",
    "can_resume",
    "commits_of",
    "dead_locks",
    "judge",
    "resume",
    "resume_target",
    "set_aside",
    "settle",
    "unended",
]
