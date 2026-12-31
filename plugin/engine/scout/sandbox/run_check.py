"""The integrity check of a run that never got to its own: one killed, or ended by a power cut or a restart.

The runner keeps the start snapshot in its memory and hands it to ``scoutctl sandbox verify`` after the session
(:mod:`scout.sandbox.integrity`). A run cut off mid-session never gets that far, and the next run's snapshot would
take whatever it left in git as the way things should be. So a runner's snapshot is also saved here, and removed by
its verify. One still there with no run alive belongs to a run that was cut off:

- the next runner's snapshot (:func:`open_run`) checks it first, and only then takes its own;
- the schedule tick (:func:`settle`) checks it within minutes, so little else can have changed git in between, and
  tries again on every tick for as long as git fails.

**Where it is saved.** In the owner store (``scout.changes.store.owner_dir``), beside the commit broker's record,
which both layers of the run sandbox keep a run from writing. Never in the vault: ``.scout-logs`` is writable from
inside a run. With the sandbox off or unavailable a run could write it, as it could any protected file.

**What is found** goes to the run log or the tick's event, and is kept with the next run's snapshot until that run's
verify reports it (:func:`close_run`): the cut-off run wrote no ledger row, so the next row's ``integrity`` says it
and run health turns red. If that run is cut off too, the one after it reports it.

**When the check can't run** (git fails), the saved snapshot stays and no new one is taken: that run's row says
``error``, and the run after it is held to the older start. After :data:`MAX_TRIES` runs the check is given up, which
is reported as a change that is still there (red), and checking starts again from what is there.

**When the check itself is cut off**, or its result can't be saved (a full disk), what it put back would never be
said. So the record says ``checking`` before anything is put back, and nothing is when that can't be written; a later
check that finds nothing left to do then reports that there may have been something.

Between a run's death and its check, a commit nobody can vouch for counts as the run's, as during a run
(:mod:`scout.sandbox.integrity`): it is put back in a new commit, never lost, and reported.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import subprocess
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from scout import safe_write
from scout.changes import run_commits, store
from scout.kb import live_run
from scout.plural import agree, count
from scout.sandbox import integrity

SCHEMA = 1
NAME = "run-check-{key}.json"
MAX_TRIES = 3  # how many runs' snapshots try a check that can't run before it is given up
# From fine to worst: the status a run's row gets when it also reports a cut-off run's.
_WORST = ("clean", "error", "restored", "unrestored")


def path(vault: Path) -> Path:
    return store.owner_dir(os.environ) / NAME.format(key=store.vault_key(vault))


def _read(vault: Path) -> dict[str, Any] | None:
    """The saved record, None when there is none. One that can't be read is a record of nothing: an error."""
    try:
        text = path(vault).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        return {}
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) and data.get("schema") == SCHEMA else {}


def _write(vault: Path, record: Mapping[str, Any]) -> None:
    """Save it so that it is there after a power cut, which is what it is for. Raises :class:`OSError`."""
    target = path(vault)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    text = json.dumps({"schema": SCHEMA, **record}, separators=(",", ":"), sort_keys=True)
    safe_write.atomic_write_text(target, text + "\n", mode=0o600)


def _finish(vault: Path, owed: Mapping[str, Any]) -> None:
    """The saved start was checked: only what no run's row has said yet is kept."""
    if owed["status"] == "clean":
        path(vault).unlink(missing_ok=True)
    else:
        _write(vault, {"start": None, "owed": owed})


@contextlib.contextmanager
def _locked(vault: Path) -> Iterator[None]:
    """One check of a vault at a time: a runner that starts while the tick checks waits here for it."""
    target = path(vault)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with safe_write.open_lock(target.with_suffix(".lock"), mode=0o600) as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)  # dropped when the file is closed, however this ends
        yield


def _owed(record: Mapping[str, Any]) -> dict[str, Any]:
    """What earlier cut-off runs' checks found and no run's row has said yet."""
    owed = record.get("owed")
    if not isinstance(owed, dict) or owed.get("status") not in _WORST or not isinstance(owed.get("lines"), list):
        return {"status": "clean", "lines": []}
    return {"status": owed["status"], "lines": [str(line) for line in owed["lines"]]}


def worse(a: str, b: str) -> str:
    return max(a, b, key=_WORST.index)


def _retry(result: integrity.Result, start: Mapping[str, Any]) -> bool:
    # A start of another version, or of a vault that was no repository then, can never be compared.
    same = start.get("version") == integrity.SNAPSHOT_VERSION
    return result.status == "error" and same and bool(start.get("repo"))


class Checked(NamedTuple):
    result: integrity.Result
    said: list[str]  # about the run's commits
    again: bool  # it couldn't run, and trying again could still do it
    recorded: bool  # the run's commits are in the changes map's record


def check(
    vault: Path, start: dict, *, label: str, env: Mapping[str, str] | None = None, record: bool = True
) -> Checked:
    """Record the commits of the run that began at ``start``, then compare the vault with it and put back what the
    run changed. ``record``: False when an earlier try recorded the commits; a restore commit it made would count too.

    A brokered run's commits were recorded by its broker, exactly; a broker-less run's are worked out from git (best
    effort, not sound: :mod:`scout.changes.run_commits`), before the check makes its restore commits, so those are
    never counted as the run's.
    """
    env = os.environ if env is None else env
    said: list[str] = []
    if not record:
        result = integrity.verify(vault, start, env, label=label)
        return Checked(result, said, _retry(result, start), True)
    state = run_commits.broker_state(vault, start)
    if state == "on":
        recorded: run_commits.Recorded | None = run_commits.Recorded(0, 0, brokered=True)
    else:
        why = "broker-gap" if state == "gap" else "no-broker"
        recorded = run_commits.record(vault, start, env, label=label, why=why)
    result = integrity.verify(vault, start, env, label=label)
    again = _retry(result, start)
    if recorded is None:
        # The changes map would judge this run's commits by their subjects, which the run chose. Run health shows
        # it as a check that couldn't run, unless the integrity check found worse.
        missed = "this run's commits couldn't be recorded for the changes map"
        if result.status == "clean":
            result = integrity.Result("error", reason=f"protected files unchanged, but {missed}")
        else:
            said.append(f"integrity check: {missed}")
    elif recorded.brokered:
        said.append("changes map: this run's commits were recorded by its commit broker")
    else:
        made = count(recorded.commits, "commit")
        extra = f", and {count(recorded.windows, 'window')} too big to list" if recorded.windows else ""
        if state == "gap":
            cause = (
                "the commit broker was on but couldn't name every commit it made (usually an old "
                "scripts/git-safe-commit.sh: run /scout-update)"
            )
        else:
            cause = "no commit broker"
        said.append(
            f"changes map: {cause}, so {made} this run made {agree(recorded.commits, 'was', 'were')} "
            f"worked out from git (best effort){extra}"
        )
    return Checked(result, said, again, recorded is not None)


def _check_saved(
    vault: Path, record: Mapping[str, Any], *, last_try: bool
) -> tuple[dict[str, Any], list[str], dict[str, Any] | None]:
    """Check the cut-off run ``record`` was saved for: everything owed now, what this check found, and, when it has to
    be tried again, the record to try it with."""
    owed, start = _owed(record), record.get("start")
    if "start" in record and start is None:
        return owed, [], None  # checked already; only its report is owed
    name = record.get("run")
    who = f"run {name}" if isinstance(name, str) and name else "an earlier run"
    lines = [f"integrity check: {who} was cut off before its own check; checked now"]
    left: dict[str, Any] | None = None
    if not isinstance(start, dict):
        status = "error"
        lines.append("integrity check: couldn't run: its start snapshot can't be read")
    else:
        # The status it was started with, as its runner said it then: this process has its own, or none.
        sandbox = record.get("sandbox")
        env = {**os.environ, "SCOUT_SANDBOX_STATUS": sandbox if isinstance(sandbox, str) else ""}
        label = record.get("label")
        left = {**record, "checking": True}
        _write(vault, left)  # raises, before anything is put back, when it can't be saved
        label = label if isinstance(label, str) else "cut-off"
        result, said, again, recorded = check(vault, start, label=label, env=env, record=not record.get("recorded"))
        # It may have put some of it back before it failed, so the next try keeps ``checking``.
        left = {**left, "recorded": recorded} if again else None
        status = result.status
        lines += [*said, *result.lines()]
        if record.get("checking") and status == "clean":
            status = "error"
            lines.append(
                f"integrity check: an earlier check of {who} didn't finish; it may have put protected files back "
                "(look for commits named `Scout: restore protected files` in the vault)"
            )
        if again and last_try:
            status, left = "unrestored", None
            lines.append(
                f"integrity check: given up after {MAX_TRIES} runs; a protected file {who} changed in git would still "
                "be changed (review the vault's recent commits by hand)"
            )
    if left is not None or status == "clean":
        return owed, lines, left
    return {"status": worse(owed["status"], status), "lines": [*owed["lines"], *lines]}, lines, None


def _take(vault: Path) -> dict:
    snap = integrity.snapshot(vault)
    # What the changes map's run-commit ledger needs (scout.changes.run_commits): when, and every ref.
    snap["changes"] = run_commits.snapshot_extra(vault)
    return snap


def _in_runner(vault: Path) -> bool:
    """Whether the runner that holds the vault's session lock started this process. A snapshot taken by hand is
    only printed: it must not end a live run's check, or stand in for one."""
    held = live_run.lock_holder(vault)
    if held is None:
        return False
    try:
        return held in live_run._ancestry(live_run.process_table(), os.getpid())
    except (OSError, subprocess.SubprocessError, ValueError):
        with contextlib.suppress(OSError):
            return os.getpgid(held) == os.getpgid(0)
        return False


def open_run(vault: Path) -> tuple[dict, list[str]]:
    """A run is about to start: its start snapshot, saved here too, and what to say in its log. First a run that was
    cut off is checked. Raises :class:`scout.sandbox.integrity.IntegrityError` when either can't be done."""
    if not _in_runner(vault):
        return _take(vault), []
    try:
        with _locked(vault):
            return _open(vault)
    except OSError as e:  # the owner store can't be written: this run is checked, as long as it isn't cut off
        return _take(vault), [f"integrity check: the start snapshot couldn't be saved: {type(e).__name__}"]


def _open(vault: Path) -> tuple[dict, list[str]]:
    record, owed = _read(vault), _owed({})
    lines: list[str] = []
    status = os.environ.get("SCOUT_SANDBOX_STATUS", "")
    if record is not None:
        tries = record.get("tries")
        tries = (tries if isinstance(tries, int) else 0) + 1
        owed, lines, left = _check_saved(vault, record, last_try=tries >= MAX_TRIES)
        if left is not None:
            # This run goes unchecked now and is held to the older start next time: as trusted as the least of both.
            both = status if record.get("sandbox") == "enforced" else record.get("sandbox")
            _write(vault, {**left, "sandbox": both, "tries": tries, "recorded": False})  # its commits are still to come
            raise integrity.IntegrityError("; ".join(lines))
        _finish(vault, owed)
    snap = _take(vault)
    _write(
        vault,
        {
            "start": snap,
            "sandbox": status,
            "label": run_commits.mode_label(os.environ.get("SCOUT_MODE")),
            "run": os.environ.get("SCOUT_RUN_ID", ""),
            "runner": live_run.lock_holder(vault),
            "owed": owed,
        },
    )
    return snap, lines


def close_run(vault: Path, start: Mapping[str, Any], *, again: bool, recorded: bool = False) -> tuple[str, list[str]]:
    """The run that began at ``start`` had its check, which ``again`` says couldn't run (``recorded``: its
    commits were): what earlier cut-off runs' checks found, for this run to report. Never raises."""
    try:
        with _locked(vault):
            record = _read(vault)
            if not record or record.get("start") != start:
                return "clean", []
            owed = _owed(record)
            if again:
                _write(vault, {**record, "owed": _owed({}), "checking": True, "recorded": recorded})
            else:
                path(vault).unlink(missing_ok=True)
    except OSError as e:
        return "clean", [f"integrity check: the saved start snapshot couldn't be removed: {type(e).__name__}"]
    return owed["status"], owed["lines"]


def _group_alive(pid: object) -> bool:
    """Whether anything is left of the process group the runner ``pid`` led."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return False
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _restarted_since(saved: Path, table: Mapping[int, live_run.Proc]) -> bool:
    """Whether the computer started after ``saved`` was written: nothing of that run is left, whatever has its PID."""
    init = table.get(1)
    return init is not None and time.time() - saved.stat().st_mtime > init.elapsed


def settle(vault: Path) -> dict[str, Any] | None:
    """Check a run that was cut off, when there is one and nothing of it is left running. What was found, or None
    when there was nothing to do. The schedule tick calls it, before it starts anything."""
    from scout.scripts import bootstrap_lock

    if not path(vault).exists():
        return None
    with _locked(vault):
        record = _read(vault)
        # Only its report is owed, or it can't be read: the next run's snapshot has it.
        if not record or not isinstance(record.get("start"), dict):
            return None
        if bootstrap_lock.is_lock_held_by_live_pid(vault / ".scout-logs" / live_run.LOCK_NAME):
            return None
        try:
            table = live_run.process_table()
            if live_run.run_processes(vault, table, holder=live_run.lock_holder(vault)):
                return None  # its session outlived its runner
        except (OSError, subprocess.SubprocessError, ValueError):
            return None
        if not _restarted_since(path(vault), table) and _group_alive(record.get("runner")):
            return None  # still ending, or its PID is another program's by now: the next run's snapshot checks it
        owed, lines, left = _check_saved(vault, record, last_try=False)
        if left is not None:
            # Nothing of the run is left, so its PID says no more. The next tick tries again, and says so only once.
            _write(vault, {**left, "runner": None, "ticked": True})
            if record.get("ticked"):
                return None
        else:
            _finish(vault, owed)
    return {
        "run": str(record.get("run") or ""),
        "status": "error" if left is not None else owed["status"],
        "lines": lines,
    }
