"""Count a scheduled run's reads of the vault's notes outside ``scoutctl kb``, without stopping any.

When the owner turns it on (``scoutctl sandbox note-reads shadow``), the run's profile reports each such read to the
kernel's log under a tag of the run's own (:func:`scout.sandbox.note_reads.with_reports`). The run broker, outside the
sandbox, follows that log for the run and counts: by program, kind of store, and file or listing. :class:`Recorder` is
the broker's side; :func:`tighten` is ``broker profile``'s.

One JSON row per run, in the brokers' owner folder, which a run can't write. For each run it saves how many reads there
were, by kind of store and by file or listing, along with the run's id and times, a status and fixed reasons, and the
names of programs installed in the Mac's usual program folders (anything else is ``other``, and any Python is
``python``). A reason can include an error's type, such as ``OSError``, never its text. The row also counts the
recorder's own test reads. It never saves a path, a note's name or a command.

**The counts are a minimum.** The kernel doesn't report every read. Measured on one Mac (macOS 26.5.2): some programs
that Apple doesn't ship go unreported for their first read or first few, a Homebrew tool for 2 of 100 reads and a
standalone Python for 8 of 94; Apple's own programs lost none. ``log stream`` drops more in a burst
(:data:`BURST_PER_S`).
So a row says ``reads_seen``, ``none_seen``, which proves nothing, or ``not_recorded``, with the reasons: no reports,
a burst, or a test read that was missing. ``test_reads`` counts the recorder's own reads, by Apple's ``head`` and by the
engine's Python, to show how often this Mac loses one.

Nothing here can fail a run, or hold one up for long: :data:`START_LIMIT_S` at its start and :data:`END_LIMIT_S` at its
end cover every step together. Without reports, or when that time runs out, the run gets the profile it would have had
and its row says why.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from scout import safe_write
from scout.sandbox import backend, note_reads
from scout.sandbox import profile as sbx

READS_SEEN, NONE_SEEN, NOT_RECORDED = "reads_seen", "none_seen", "not_recorded"
ROWS_DIR = "note-reads"  # in broker.owner_dir
KEEP = timedelta(days=60)
# In the run's broker folder, which the run can't write: the tag, the test files, and `broker profile`'s marks. SKIPPED
# holds why the run got its profile without the reports.
TAG_FILE = "note-reads.tag"
SEEN_FILE = "note-reads.seen"
APPLIED_FILE = "note-reads.applied"
SKIPPED_FILE = "note-reads.skipped"
CANARY_DIR = "note-reads-test"
START, BEAT, PYTHON_BEAT = "start", "beat", "beat-python"
READERS = ("apple", "python")  # whose test reads: Apple's `head`, the engine's Python

LOG = "/usr/bin/log"
# What a run may wait for this in all: `broker profile` at its start, and the broker's end after it. The limits of the
# single steps below only share that time out.
START_LIMIT_S = 10.0
END_LIMIT_S = 10.0
READY_TIMEOUT_S = 5.0  # a healthy log takes about half a second
SEEN_TIMEOUT_S = 5.0
END_TIMEOUT_S = 5.0
PYTHON_BEAT_TIMEOUT_S = 1.0
READER_TIMEOUT_S = 3.0  # one test read's own process
JOIN_TIMEOUT_S = 4.0
CLOSE_S = 2.0  # of END_LIMIT_S, kept for ending the log
START_RAN_OUT = f"counting wasn't ready within {START_LIMIT_S:.0f} seconds, so the run started without it"
END_RAN_OUT = f"counting was stopped {END_LIMIT_S:.0f} seconds after the run ended, before it was done"
ENDED_EARLY = "the run ended before counting was ready"
BEAT_EVERY_S = 300.0
# Measured on one busy Mac (macOS 26.5.2): one program reading 5,000 files in 0.3-0.4 s. Of six such bursts `log
# stream` kept every line of two, and lost 0.2% to 30% of the others, with no word of it. Slower reading wasn't seen to
# lose any, but wasn't measured closely either, so this limit is a guess on the careful side. It counts the lines that
# arrived, so a burst that lost most of them could pass under it: the test reads are the other check.
BURST_PER_S = 1000
BURST = "reads came faster than the log can be trusted to keep"
STREAM_MAX = "24h"

_REPORT = re.compile(
    r"^(?:(?P<n>\d+) duplicate reports? for )?Sandbox: (?P<prog>.+?)\((?P<pid>\d+)\) "
    r"allow file-read-data (?P<path>/.*)$",
    re.DOTALL,
)
_PROGRAM_DIRS = ("/bin", "/usr/bin", "/usr/sbin", "/sbin", "/opt/homebrew/bin", "/usr/local/bin")
_CLAUDE_CHILD = "claude (started by the run)"
_CLAUDE_NAME = re.compile(r"claude|\d+\.\d+\.\d+")  # the binary, or an installed version of it


class Limit:
    """Time several steps share. ``stop`` ends it early."""

    def __init__(self, seconds: float, stop: threading.Event | None = None) -> None:
        self.at = time.monotonic() + seconds
        self.stop = stop

    def left(self, most: float = float("inf")) -> float:
        if self.stop is not None and self.stop.is_set():
            return 0.0
        return max(0.0, min(most, self.at - time.monotonic()))


@dataclass(frozen=True)
class Report:
    program: str
    pid: int
    path: str
    count: int


def parse(line: str, tag: str) -> Report | None:
    """One ``log stream --style ndjson`` line, or None when it isn't a report under ``tag``."""
    try:
        message = json.loads(line).get("eventMessage")
    except (ValueError, AttributeError):
        return None
    if not isinstance(message, str):
        return None
    body, _, last = message.rpartition("\n")
    m = _REPORT.match(body) if last == tag else None
    if m is None:
        return None
    return Report(m["prog"], int(m["pid"]), m["path"], int(m["n"] or 1))


def _program_label(name: str) -> str:
    """``name`` when it is a program installed on this Mac, else ``other``: a run can name its own program anything."""
    if name.casefold().startswith("python"):
        return "python"
    if re.fullmatch(r"[\w.+-]{1,32}", name) and any(os.path.exists(f"{d}/{name}") for d in _PROGRAM_DIRS):
        return name
    return "other"


class Tree:
    """Tells the run's own Claude process from the ones it starts, some of which run the same program: a run's ``grep``
    can be the claude binary under another name.

    The launcher (:mod:`scout.agent_runtimes.exec`) starts Claude as a session leader. So it is the first session
    leader below the wrapper; anything below that is its child, a session leader of its own or not."""

    def __init__(self, wrapper: int | None) -> None:
        self.wrapper = wrapper
        self.main: set[int] = set()
        self.names: set[str] = set()
        self.unsure = False  # a read that may have been Claude's own was counted as a command's

    @staticmethod
    def _leader(pid: int) -> bool | None:
        """Whether ``pid`` leads its session; None when it is gone."""
        try:
            return os.getsid(pid) == pid
        except OSError:
            return None

    @staticmethod
    def _parents() -> dict[int, int]:
        res = subprocess.run(
            ["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10, check=False
        )  # fmt: skip
        pairs = (line.split() for line in res.stdout.splitlines())
        return {int(p[0]): int(p[1]) for p in pairs if len(p) == 2}

    def is_main(self, pid: int, name: str) -> bool:
        if pid not in self.main:
            leader = self._leader(pid)
            if self.wrapper is None or not leader:
                self.unsure |= self.wrapper is None or (leader is None and _CLAUDE_NAME.match(name) is not None)
                return False
            try:
                parents = self._parents()
            except (OSError, subprocess.SubprocessError, ValueError):
                self.unsure = True
                return False
            above = parents.get(pid)
            while above and above != self.wrapper and above > 1 and not self._leader(above):
                above = parents.get(above)
            if above == self.wrapper:
                self.main.add(pid)
        if pid in self.main:
            self.names.add(name)
            return True
        return False


@dataclass
class Counts:
    claude: Counter[tuple[str, str]] = field(default_factory=Counter)  # (store, "read" | "list")
    others: dict[str, Counter[tuple[str, str]]] = field(default_factory=dict)

    @staticmethod
    def _json(counter: Counter[tuple[str, str]]) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for (store, how), n in sorted(counter.items()):
            out.setdefault(store, {})[how] = n
        return out

    def to_json(self) -> dict[str, Any]:
        return {"claude": self._json(self.claude), "others": {p: self._json(c) for p, c in sorted(self.others.items())}}


def _how(path: str) -> str:
    try:
        return "list" if stat.S_ISDIR(os.stat(path).st_mode) else "read"
    except OSError:
        return "read"


def rows_dir(env: Mapping[str, str]) -> Path:
    from scout.sandbox import broker

    return broker.owner_dir(env) / ROWS_DIR


def _canary_read(folder: Path, name: str, tag: str, env: Mapping[str, str], timeout: float) -> None:
    """Read a test file from a process whose own small profile reports it as the run's does."""
    file = str(folder / name)
    reader = [sys.executable, "-S", "-E", "-c", "import sys; open(sys.argv[1]).read()", file]
    argv = reader if name == PYTHON_BEAT else ["/usr/bin/head", "-c", "1", file]
    rule = note_reads.report_rule(note_reads.canary(folder, env), tag)
    argv = backend.current().wrap(f"(version 1)\n(allow default)\n{rule}", argv)
    subprocess.run(argv, capture_output=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)


class Recorder:
    """The broker's side: follow the log for one run, and write its row. All but the row's first draft happens on
    threads of its own, so the broker answers the run while this gets ready."""

    def __init__(self, vault: Path, broker_dir: Path, env: Mapping[str, str], wrapper: int | None) -> None:
        self.dir = broker_dir
        self.env = env
        self.run = broker_dir.name
        self.tag = f"scout-{secrets.token_hex(8)}"
        self.tree = Tree(wrapper)
        self.counts = Counts()
        self.vault = vault
        self.where: list[note_reads.Store] = []
        self.policy_problem: str | None = None
        self.problems: list[str] = []
        self.test_reads: dict[str, Counter[str]] = {reader: Counter() for reader in READERS}
        self.started = datetime.now(UTC)
        self.stop = threading.Event()
        self.ready = False  # `broker profile` has the tag
        self.ended = threading.Event()  # the log stopped being followed
        self.seen: set[str] = set()
        self.changed = threading.Condition()
        self.counting = threading.Lock()
        self.closed = False  # the row is being written: a late report isn't counted
        self.second, self.in_second = 0, 0
        self.opening = threading.Lock()  # held to start `log`, and to say the run is over: never one after the other
        self.stream: subprocess.Popen[str] | None = None
        self.worker: threading.Thread | None = None
        self.follower: threading.Thread | None = None

    # -- the log

    def start(self) -> None:
        self._write(NOT_RECORDED, ["the run's broker stopped before it finished the row"])
        self.worker = threading.Thread(target=self._work, name="note-reads-work", daemon=True)
        self.worker.start()

    def _work(self) -> None:
        try:
            self.prepare()
            self._open_log()
        except Exception as e:  # noqa: BLE001 - counting reads never stops the run's broker
            self._problem(f"counting couldn't be started ({type(e).__name__})")
            _no_tag(self.dir)
            return
        try:
            self._beats()
        except Exception as e:  # noqa: BLE001 - as above
            self._problem(f"the test reads stopped ({type(e).__name__})")
            if not self.ready:
                _no_tag(self.dir)

    def prepare(self) -> None:
        self.where, self.policy_problem = note_reads.stores(self.vault, self.env)
        self.where += note_reads.canary(self.dir / CANARY_DIR, self.env)

    def _open_log(self) -> None:
        folder = self.dir / CANARY_DIR
        folder.mkdir(mode=0o700)
        for name in (START, BEAT, PYTHON_BEAT):
            safe_write.atomic_write_text(folder / name, "x")
        _prune(rows_dir(self.env))
        # The shell ends `log` when its own stdin closes, which happens however this process ends. `log` alone would
        # outlive a killed broker until it next had a line to write. The shell lets go of the output, so the output
        # ends when `log` does.
        script = '"$@" & p=$!; exec >&-; read _; kill "$p" 2>/dev/null; wait "$p"'
        # Only the sandbox's own lines count, not another program's that quotes the tag. The recorder relies on a run
        # having no access to the system log service: with_reports refuses a profile that leaves it open.
        predicate = f'eventMessage CONTAINS "{self.tag}" AND senderImagePath ENDSWITH "/Sandbox"'
        with self.opening:
            if self.stop.is_set():
                return  # `finish` may be done waiting for this thread, and would never end a `log` started now
            self.stream = subprocess.Popen(
                ["/bin/sh", "-c", script, "sh", LOG, "stream", "--style", "ndjson", "--timeout", STREAM_MAX,
                 "--predicate", predicate],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace",
                start_new_session=True,  # a signal to the wrapper's group doesn't end it before the last test read
            )  # fmt: skip
            self.follower = threading.Thread(target=self._follow, name="note-reads-follow", daemon=True)
            self.follower.start()

    def _follow(self) -> None:
        assert self.stream is not None and self.stream.stdout is not None
        for line in self.stream.stdout:
            try:
                report = parse(line, self.tag)
                if report is not None:
                    self.count(report)
            except Exception as e:  # noqa: BLE001 - one odd line never ends the count
                self._problem(f"a report couldn't be counted ({type(e).__name__})")
        self.ended.set()

    def _problem(self, why: str) -> None:
        if why not in self.problems:
            self.problems.append(why)

    def count(self, report: Report, *, now: float | None = None) -> None:
        second = int(time.monotonic() if now is None else now)
        self.in_second = self.in_second + 1 if second == self.second else 1
        self.second = second
        if self.in_second >= BURST_PER_S:
            self._problem(BURST)
        store = note_reads.store_of(report.path, self.where)
        if store == note_reads.CANARY:
            with self.changed:
                self.seen.add(os.path.basename(report.path))
                self.changed.notify_all()
            if os.path.basename(report.path) == START:
                safe_write.atomic_write_text(self.dir / SEEN_FILE, "seen\n")
            return
        key = (store or "other", _how(report.path))
        if self.tree.is_main(report.pid, report.program):
            counter = self.counts.claude
        else:
            program = _CLAUDE_CHILD if report.program in self.tree.names else _program_label(report.program)
            counter = self.counts.others.get(program, Counter())
        with self.counting:
            if self.closed:
                return
            counter[key] += report.count
            if counter is not self.counts.claude:
                self.counts.others[program] = counter

    def _read_and_see(self, name: str, timeout: float, limit: Limit) -> bool:
        with self.changed:
            self.seen.discard(name)
        with contextlib.suppress(OSError, subprocess.SubprocessError, backend.SandboxUnavailable, sbx.ProfileError):
            _canary_read(self.dir / CANARY_DIR, name, self.tag, self.env, limit.left(READER_TIMEOUT_S))
        with self.changed:
            self.changed.wait_for(lambda: name in self.seen or not limit.left(), limit.left(timeout))
            return name in self.seen

    def _beat(self, limit: Limit) -> bool | None:
        """One test read by each reader. Whether Apple's was seen: the other's can go missing on a healthy log. None
        when the run ended meanwhile: the reads then say nothing."""
        python = self._read_and_see(PYTHON_BEAT, PYTHON_BEAT_TIMEOUT_S, limit)
        apple = self._read_and_see(BEAT, END_TIMEOUT_S, limit)
        if limit.stop is not None and limit.stop.is_set():
            return None
        for reader, seen in (("apple", apple), ("python", python)):
            self.test_reads[reader].update(made=1, seen=int(seen))
        return apple

    def _beats(self) -> None:
        limit = Limit(READY_TIMEOUT_S, self.stop)
        while not self._read_and_see(BEAT, 0.5, limit):  # `log stream` takes a moment to start
            early = self.stop.is_set() and not self.ended.is_set()
            if early or not limit.left() or self.ended.is_set():
                self._problem(ENDED_EARLY if early else "the system log couldn't be followed")
                _no_tag(self.dir)
                return
        safe_write.atomic_write_text(self.dir / TAG_FILE, self.tag + "\n")
        self.ready = True
        while not self.stop.wait(BEAT_EVERY_S):
            if self._beat(Limit(END_LIMIT_S, self.stop)) is False:
                self._problem("a test read during the run was missing from the log")

    # -- the row

    def finish(self) -> None:
        limit = Limit(END_LIMIT_S)
        with self.opening:
            self.stop.set()
        with self.changed:
            self.changed.notify_all()
        if self.worker is not None:
            self.worker.join(limit.left(JOIN_TIMEOUT_S))
        applied = (self.dir / APPLIED_FILE).is_file()
        if applied:
            if self.ended.is_set():
                self._problem("the system log stopped being followed before the run ended")
            elif not self._beat(Limit(limit.left() - CLOSE_S)):
                self._problem("the test read at the end of the run was missing from the log")
        self._close(limit)
        if not limit.left():
            self._problem(END_RAN_OUT)
        with self.counting:
            self.closed = True
        if self.counts.others and self.tree.unsure and not self.tree.main:
            self._problem("Claude's own reads couldn't be told apart from its commands'")
        if self.policy_problem:
            self._problem(self.policy_problem)
        if self.counts.others:
            status = READS_SEEN
        elif self.problems or not applied:
            status = NOT_RECORDED
        else:
            status = NONE_SEEN
        why = list(self.problems)
        if not applied:
            why += [w for w in [_skipped(self.dir)] if w and w not in why]
            why = why or ["the run's profile didn't report its reads"]
        self._write(status, why)

    def _close(self, limit: Limit) -> None:
        if self.stream is None:
            return
        with contextlib.suppress(OSError):
            if self.stream.stdin is not None:
                self.stream.stdin.close()
        if self.follower is not None:
            self.follower.join(limit.left(CLOSE_S / 2))  # its lines end when `log` does
        # The shell and `log` have a session of their own, and either can be left without the other. Killed before the
        # shell is waited for, so its number can't be another program's yet.
        with contextlib.suppress(OSError):
            os.killpg(self.stream.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.stream.wait(max(1.0, limit.left()))
        if self.follower is not None:
            self.follower.join(limit.left())

    def _write(self, status: str, reasons: Sequence[str]) -> None:
        row = {
            "schema_version": 1,
            "run": self.run,
            "started": self.started.isoformat(timespec="seconds"),
            "ended": datetime.now(UTC).isoformat(timespec="seconds"),
            "status": status,
            "reasons": list(reasons),
            "test_reads": {k: {"made": c["made"], "seen": c["seen"]} for k, c in self.test_reads.items()},
            **self.counts.to_json(),
        }
        folder = rows_dir(self.env)
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        safe_write.atomic_write_text(folder / f"{self.run}.json", json.dumps(row) + "\n", mode=0o600)


def _prune(folder: Path) -> None:
    cutoff = time.time() - KEEP.total_seconds()
    with contextlib.suppress(OSError):
        for entry in list(os.scandir(folder)):
            if entry.name.endswith(".json") and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                os.unlink(entry.path)


def _no_tag(broker_dir: Path) -> None:
    """Tell :func:`tighten` at once that there is nothing to wait for: an empty tag is refused."""
    with contextlib.suppress(OSError):
        safe_write.atomic_write_text(broker_dir / TAG_FILE, "")


def _skipped(broker_dir: Path) -> str | None:
    try:
        return (broker_dir / SKIPPED_FILE).read_text(encoding="utf-8").strip() or None
    except (OSError, UnicodeDecodeError):
        return None


def start(vault: Path, broker_dir: Path, env: Mapping[str, str], wrapper: int | None) -> Recorder | None:
    """The run's recorder when the owner turned it on, else None. A failure is printed to the run's log."""
    from scout.sandbox import launch

    try:
        if launch.note_reads(env) != "shadow":
            return None
        recorder = Recorder(vault, broker_dir, env, wrapper)
        recorder.start()
        return recorder
    except Exception as e:  # noqa: BLE001 - counting reads never stops the run's broker
        print(f"broker: note reads aren't recorded ({type(e).__name__})", flush=True)
        _no_tag(broker_dir)
        return None


def finish(recorder: Recorder | None) -> None:
    if recorder is None:
        return
    try:
        recorder.finish()
    except Exception as e:  # noqa: BLE001 - the row stays as start() left it: not recorded
        print(f"broker: the note-read row wasn't finished ({type(e).__name__})", flush=True)


# -- `broker profile`'s side ----------------------------------------------------------------------------------------


def _wait_for(path: Path, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while not path.is_file():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def tighten(vault: Path, broker_dir: Path, run_text: str, env: Mapping[str, str]) -> str:
    """``run_text`` (the run's finished profile) with its note reads reported, once a test read under it shows up in the
    log. On any trouble, or after :data:`START_LIMIT_S`, ``run_text`` as it came: the run is what it would have been,
    and its row says not recorded and why."""
    from scout.sandbox import launch

    why: str | None = None
    try:
        if launch.note_reads(env) != "shadow":
            return run_text
        limit = Limit(START_LIMIT_S)
        done: list[tuple[str | None, str | None]] = []
        # On a thread, so a step that has no limit of its own (the vault's policy) can't hold the run up either.
        work = threading.Thread(
            target=lambda: done.append(_reported(vault, broker_dir, run_text, env, limit)), daemon=True
        )
        work.start()
        work.join(limit.left())
        text, why = done[0] if done else (None, None)
        if text is not None:
            safe_write.atomic_write_text(broker_dir / APPLIED_FILE, "applied\n")
            return text
        why = why if limit.left() else START_RAN_OUT
    except Exception as e:  # noqa: BLE001 - never the run's problem
        why = f"counting couldn't be started ({type(e).__name__})"
    if why:
        with contextlib.suppress(OSError):
            safe_write.atomic_write_text(broker_dir / SKIPPED_FILE, why + "\n")
    return run_text


def _reported(
    vault: Path, broker_dir: Path, run_text: str, env: Mapping[str, str], limit: Limit
) -> tuple[str | None, str | None]:
    """The profile with its reports, or None and why not (None when the recorder says it).

    ``tighten`` stops waiting when ``limit`` runs out, but this thread goes on: so it looks at the limit before each
    step that starts a process, and starts none after it."""
    from scout.sandbox import broker

    try:
        if not _wait_for(broker_dir / TAG_FILE, limit.left()) or not limit.left():
            return None, START_RAN_OUT
        tag = (broker_dir / TAG_FILE).read_text(encoding="utf-8").strip()
        if not tag:
            return None, None
        folder = broker_dir / CANARY_DIR
        where, _problem = note_reads.stores(vault, env)
        text = note_reads.with_reports(run_text, [*where, *note_reads.canary(folder, env)], tag)
        if not limit.left():
            return None, START_RAN_OUT
        if sbx.self_test(text, timeout_s=limit.left(sbx.SELF_TEST_TIMEOUT_S)) is not None:
            return None, "the profile that reports reads failed its self-test"
        if not limit.left():
            return None, START_RAN_OUT
        if broker.python_starts(text, vault, env, timeout_s=limit.left(broker.PYTHON_START_TIMEOUT_S)) is not None:
            return None, "the engine's Python didn't start under the profile that reports reads"
        if not limit.left():
            return None, START_RAN_OUT
        argv = backend.current().wrap(text, ["/usr/bin/head", "-c", "1", str(folder / START)])
        timeout = limit.left(READER_TIMEOUT_S)
        subprocess.run(argv, capture_output=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
        if not _wait_for(broker_dir / SEEN_FILE, limit.left(SEEN_TIMEOUT_S)):
            return None, "a test read under the run's profile was missing from the log"
        return text, None
    except Exception as e:  # noqa: BLE001 - never the run's problem
        return None, f"counting couldn't be started ({type(e).__name__})"


# -- what the owner reads -------------------------------------------------------------------------------------------


DAMAGED = "the run's row can't be read"


def _tally(stores: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    return {str(store): {str(how): int(n) for how, n in hows.items()} for store, hows in stores.items()}


def _checked(row: Any) -> dict[str, Any]:
    """The parts of a row the summary uses. Raises on one that isn't as :meth:`Recorder._write` left it."""
    if datetime.fromisoformat(row["started"]).tzinfo is None or row["status"] not in (
        READS_SEEN,
        NONE_SEEN,
        NOT_RECORDED,
    ):
        raise ValueError("not a row")
    tests = row.get("test_reads") or {}
    return {
        "started": row["started"],
        "status": row["status"],
        "reasons": [str(r) for r in row.get("reasons") or []],
        "claude": _tally(row.get("claude") or {}),
        "others": {str(program): _tally(stores) for program, stores in (row.get("others") or {}).items()},
        "test_reads": {k: {n: int((tests.get(k) or {}).get(n, 0)) for n in ("made", "seen")} for k in READERS},
    }


def rows(env: Mapping[str, str], *, since: datetime | None = None) -> list[dict[str, Any]]:
    """Every run's row, oldest first. A damaged one counts as not recorded, at the time its file was written."""
    out = []
    try:
        names = sorted(p for p in rows_dir(env).iterdir() if p.suffix == ".json")
    except OSError:
        return []
    for path in names:
        try:
            written = datetime.fromtimestamp(path.stat().st_mtime, UTC)
            row = _checked(json.loads(path.read_text(encoding="utf-8")))
        except OSError:
            continue
        except Exception:  # noqa: BLE001 - whatever is wrong with it, it is one row
            row = {"started": written.isoformat(), "status": NOT_RECORDED, "reasons": [DAMAGED]}
        if since is None or datetime.fromisoformat(row["started"]) >= since:
            out.append(row)
    return sorted(out, key=lambda r: datetime.fromisoformat(r["started"]))


def _reads(others: Mapping[str, Mapping[str, Mapping[str, int]]]) -> dict[str, Counter[tuple[str, str]]]:
    return {
        program: Counter({(store, how): n for store, hows in stores.items() for how, n in hows.items()})
        for program, stores in others.items()
    }


def summary(found: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Runs by status, the reads a deny would have refused (``others``) and Claude's own (``claude``), which it would
    not. Both are a minimum, and a run that left no row is in neither.

    ``bursts`` lists the runs that read faster than the log can be trusted to keep, each with its own counts: a deny
    would affect those the most."""
    status: Counter[str] = Counter()
    others: dict[str, Counter[tuple[str, str]]] = {}
    reasons: Counter[str] = Counter()
    tests: dict[str, Counter[str]] = {reader: Counter() for reader in READERS}
    claude: Counter[tuple[str, str]] = Counter()
    bursts = []
    for row in found:
        for counts in _reads({"claude": row.get("claude") or {}}).values():
            claude.update(counts)
        status[str(row.get("status"))] += 1
        by_program = row.get("others") or {}
        why = [str(r) for r in row.get("reasons") or []]
        reasons.update(why)
        for reader, total in tests.items():
            total.update((row.get("test_reads") or {}).get(reader) or {})
        if BURST in why:
            bursts.append({"started": row.get("started"), "others": by_program})
        for program, counts in _reads(by_program).items():
            others.setdefault(program, Counter()).update(counts)
    return {
        "runs": {k: status.get(k, 0) for k in (READS_SEEN, NONE_SEEN, NOT_RECORDED)},
        **Counts(claude=claude, others=others).to_json(),
        "bursts": bursts,
        "reasons": dict(sorted(reasons.items())),
        "test_reads": {k: {"made": c["made"], "seen": c["seen"]} for k, c in tests.items()},
    }
