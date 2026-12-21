"""Count a scheduled run's reads of the vault's notes outside ``scoutctl kb``, without stopping any.

Spec ``docs/superpowers/specs/2026-12-17-sandbox-vault-read-denial-design.md`` (§8). When the owner turns it on
(``scoutctl sandbox note-reads shadow``), the run's profile reports each such read to the kernel's log under a tag of
the run's own (:func:`scout.sandbox.note_reads.with_reports`). The run broker, outside the sandbox, follows that log for
the run and counts: by program, kind of store, and file or listing. :class:`Recorder` is the broker's side;
:func:`tighten` is ``broker profile``'s.

One JSON row per run, in the brokers' owner folder, which a run can't write. It holds counts, program names and reasons:
never a path, a note's name or a command.

**The counts are a minimum.** The kernel doesn't report every read. Measured on one Mac (macOS 26.5.2): some programs
that Apple doesn't ship go unreported for their first read or first few, a Homebrew tool for 2 of 100 reads and a
standalone Python for 8 of 94; Apple's own programs lost none. ``log stream`` drops more in a burst
(:data:`BURST_PER_S`).
So a row says ``reads_seen``, ``none_seen``, which proves nothing, or ``not_recorded``, with the reasons: no reports,
a burst, or a test read that was missing. ``test_reads`` counts the recorder's own reads, by Apple's ``head`` and by the
engine's Python, to show how often this Mac loses one.

Nothing here can fail a run: without reports it gets the profile it would have had.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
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
# In the run's broker folder, which the run can't write: the tag, the test files, and `broker profile`'s two marks.
TAG_FILE = "note-reads.tag"
SEEN_FILE = "note-reads.seen"
APPLIED_FILE = "note-reads.applied"
CANARY_DIR = "note-reads-test"
START, BEAT, PYTHON_BEAT = "start", "beat", "beat-python"

LOG = "/usr/bin/log"
READY_TIMEOUT_S = 15.0
SEEN_TIMEOUT_S = 10.0
END_TIMEOUT_S = 5.0
PYTHON_BEAT_TIMEOUT_S = 1.0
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

    @staticmethod
    def _leader(pid: int) -> bool:
        try:
            return os.getsid(pid) == pid
        except OSError:
            return False

    @staticmethod
    def _parents() -> dict[int, int]:
        res = subprocess.run(
            ["/bin/ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10, check=False
        )  # fmt: skip
        pairs = (line.split() for line in res.stdout.splitlines())
        return {int(p[0]): int(p[1]) for p in pairs if len(p) == 2}

    def is_main(self, pid: int, name: str) -> bool:
        if pid not in self.main:
            if self.wrapper is None or not self._leader(pid):
                return False
            with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
                parents = self._parents()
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


def _canary_read(folder: Path, name: str, tag: str, env: Mapping[str, str]) -> None:
    """Read a test file from a process whose own small profile reports it as the run's does."""
    file = str(folder / name)
    reader = [sys.executable, "-S", "-E", "-c", "import sys; open(sys.argv[1]).read()", file]
    argv = reader if name == PYTHON_BEAT else ["/usr/bin/head", "-c", "1", file]
    rule = note_reads.report_rule(note_reads.canary(folder, env), tag)
    argv = backend.current().wrap(f"(version 1)\n(allow default)\n{rule}", argv)
    subprocess.run(argv, capture_output=True, timeout=10, check=False, stdin=subprocess.DEVNULL)


class Recorder:
    """The broker's side: follow the log for one run, and write its row."""

    def __init__(self, vault: Path, broker_dir: Path, env: Mapping[str, str], wrapper: int | None) -> None:
        self.dir = broker_dir
        self.env = env
        self.run = broker_dir.name
        self.tag = f"scout-{secrets.token_hex(8)}"
        self.tree = Tree(wrapper)
        self.counts = Counts()
        self.where, self.policy_problem = note_reads.stores(vault, env)
        self.where += note_reads.canary(broker_dir / CANARY_DIR, env)
        self.problems: list[str] = []
        self.test_reads: dict[str, Counter[str]] = {"apple": Counter(), "python": Counter()}
        self.started = datetime.now(UTC)
        self.stop = threading.Event()
        self.ended = threading.Event()  # the log stopped being followed
        self.seen: set[str] = set()
        self.changed = threading.Condition()
        self.second, self.in_second = 0, 0
        self.stream: subprocess.Popen[str] | None = None
        self.threads: list[threading.Thread] = []

    # -- the log

    def start(self) -> None:
        folder = self.dir / CANARY_DIR
        folder.mkdir(mode=0o700)
        for name in (START, BEAT, PYTHON_BEAT):
            safe_write.atomic_write_text(folder / name, "x")
        self._write(NOT_RECORDED, ["the run's broker stopped before it finished the row"])
        _prune(rows_dir(self.env))
        # The shell ends `log` when its own stdin closes, which happens however this process ends. `log` alone would
        # outlive a killed broker until it next had a line to write. The shell lets go of the output, so the output
        # ends when `log` does.
        script = '"$@" & p=$!; exec >&-; read _; kill "$p" 2>/dev/null; wait "$p"'
        predicate = f'eventMessage CONTAINS "{self.tag}" AND senderImagePath ENDSWITH "/Sandbox"'
        self.stream = subprocess.Popen(
            ["/bin/sh", "-c", script, "sh", LOG, "stream", "--style", "ndjson", "--timeout", STREAM_MAX,
             "--predicate", predicate],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, errors="replace",
            start_new_session=True,  # a signal to the wrapper's group doesn't end it before the last test read
        )  # fmt: skip
        for work in (self._follow, self._beats):
            t = threading.Thread(target=work, name=f"note-reads{work.__name__}", daemon=True)
            t.start()
            self.threads.append(t)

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
            self.counts.claude[key] += report.count
            return
        program = _CLAUDE_CHILD if report.program in self.tree.names else _program_label(report.program)
        self.counts.others.setdefault(program, Counter())[key] += report.count

    def _read_and_see(self, name: str, timeout: float) -> bool:
        with self.changed:
            self.seen.discard(name)
        with contextlib.suppress(OSError, subprocess.SubprocessError, backend.SandboxUnavailable, sbx.ProfileError):
            _canary_read(self.dir / CANARY_DIR, name, self.tag, self.env)
        with self.changed:
            return self.changed.wait_for(lambda: name in self.seen, timeout)

    def _beat(self) -> bool:
        """One test read by each reader. Whether Apple's was seen: the other's can go missing on a healthy log."""
        python = self._read_and_see(PYTHON_BEAT, PYTHON_BEAT_TIMEOUT_S)
        apple = self._read_and_see(BEAT, END_TIMEOUT_S)
        for reader, seen in (("apple", apple), ("python", python)):
            self.test_reads[reader].update(made=1, seen=int(seen))
        return apple

    def _beats(self) -> None:
        deadline = time.monotonic() + READY_TIMEOUT_S
        while not self._read_and_see(BEAT, 0.5):  # `log stream` takes a moment to start
            if self.stop.is_set() or time.monotonic() > deadline or self.ended.is_set():
                self._problem("the system log couldn't be followed")
                _no_tag(self.dir)
                return
        safe_write.atomic_write_text(self.dir / TAG_FILE, self.tag + "\n")
        while not self.stop.wait(BEAT_EVERY_S):
            if not self._beat():
                self._problem("a test read during the run was missing from the log")

    # -- the row

    def finish(self) -> None:
        self.stop.set()
        if len(self.threads) == 2:
            self.threads[1].join(READY_TIMEOUT_S)
        applied = (self.dir / APPLIED_FILE).is_file()
        if applied:
            if self.ended.is_set():
                self._problem("the system log stopped being followed before the run ended")
            elif not self._beat():
                self._problem("the test read at the end of the run was missing from the log")
        self._close()
        if self.counts.others and not self.tree.main:
            self._problem("Claude's own reads couldn't be told apart from its commands'")
        if self.policy_problem:
            self._problem(self.policy_problem)
        if self.counts.others:
            status = READS_SEEN
        elif self.problems or not applied:
            status = NOT_RECORDED
        else:
            status = NONE_SEEN
        why = self.problems if applied else self.problems or ["the run's profile didn't report its reads"]
        self._write(status, why)

    def _close(self) -> None:
        if self.stream is None:
            return
        with contextlib.suppress(OSError):
            if self.stream.stdin is not None:
                self.stream.stdin.close()
        try:
            self.stream.wait(5)
        except subprocess.TimeoutExpired:
            self.stream.kill()
            self.stream.wait()
        self.threads[0].join(5)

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
    log. On any trouble ``run_text`` as it came: the run is what it would have been, and its row says not recorded."""
    from scout.sandbox import broker, launch

    if launch.note_reads(env) != "shadow":
        return run_text
    try:
        if not _wait_for(broker_dir / TAG_FILE, READY_TIMEOUT_S + 2):
            return run_text
        tag = (broker_dir / TAG_FILE).read_text(encoding="utf-8").strip()
        folder = broker_dir / CANARY_DIR
        where, _problem = note_reads.stores(vault, env)
        text = note_reads.with_reports(run_text, [*where, *note_reads.canary(folder, env)], tag)
        if sbx.self_test(text) is not None or broker.python_starts(text, vault, env) is not None:
            return run_text
        argv = backend.current().wrap(text, ["/usr/bin/head", "-c", "1", str(folder / START)])
        subprocess.run(argv, capture_output=True, timeout=10, check=False, stdin=subprocess.DEVNULL)
        if not _wait_for(broker_dir / SEEN_FILE, SEEN_TIMEOUT_S):
            return run_text
        safe_write.atomic_write_text(broker_dir / APPLIED_FILE, "applied\n")
        return text
    except Exception:  # noqa: BLE001 - never the run's problem
        return run_text


# -- what the owner reads -------------------------------------------------------------------------------------------


def rows(env: Mapping[str, str], *, since: datetime | None = None) -> list[dict[str, Any]]:
    out = []
    try:
        names = sorted(p for p in rows_dir(env).iterdir() if p.suffix == ".json")
    except OSError:
        return []
    for path in names:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            started = datetime.fromisoformat(row["started"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if since is None or started >= since:
            out.append(row)
    return sorted(out, key=lambda r: str(r["started"]))


def _reads(others: Mapping[str, Mapping[str, Mapping[str, int]]]) -> dict[str, Counter[tuple[str, str]]]:
    return {
        program: Counter({(store, how): n for store, hows in stores.items() for how, n in hows.items()})
        for program, stores in others.items()
    }


def summary(found: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Runs by status, and the reads a deny would have refused, which are a minimum.

    ``bursts`` lists the runs that read faster than the log can be trusted to keep, each with its own counts: a deny
    would affect those the most."""
    status: Counter[str] = Counter()
    others: dict[str, Counter[tuple[str, str]]] = {}
    reasons: Counter[str] = Counter()
    tests: dict[str, Counter[str]] = {"apple": Counter(), "python": Counter()}
    bursts = []
    for row in found:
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
        "others": Counts(others=others).to_json()["others"],
        "bursts": bursts,
        "reasons": dict(sorted(reasons.items())),
        "test_reads": {k: {"made": c["made"], "seen": c["seen"]} for k, c in tests.items()},
    }
