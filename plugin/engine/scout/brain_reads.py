"""Which parts of its brain file a run read, taken from its transcript once it has ended (#930).

The runner tells a session to read its brain file (``SKILL.md``, ``DREAMING.md``, ``RESEARCH.md`` or
``RESPOND.md``) in full. Sessions don't always do that, and nothing said which sections they skipped. The
runner's last step, ``scoutctl brain-reads record``, reads the session's transcript and appends one row to
``.scout-logs/brain-reads.jsonl``, keyed by the run's id::

    {"ts": "…", "run_id": "…", "mode": "morning-briefing", "runner": "scout", "status": "ok", "reason": null,
     "attempts": 1, "subagents_unread": 0, "files": [{"file": "SKILL.md", "given": true, "reason": null,
       "lines": 2228, "lines_read": 1160, "lines_read_by_subagents_only": 0,
       "session": {"full_reads": 0, "partial_reads": 3, "unplaced_reads": 0, "shell_reads": 1, "shell_mentions": 0},
       "subagents": {…the same counts…},
       "sections": [["core/run-modes › Weekend Scope", 9, 9, 0], …], "other": {"sections": 2, "lines": 30, "read": 0}}]}

A section is a heading (levels 1 to 3) and the lines up to the next one: its lines, how many of them the run read,
and how many of those only a subagent read. **Its name is always the text of a heading Scout ships** under ``phases/``,
with its ``{{PLACEHOLDER}}`` as shipped. An owner can edit a brain file, so any other heading is counted under
``other`` and never named. No file text, command or path is kept.

**A row says what it doesn't know.** ``status`` is ``unknown``, with a ``reason``, when the transcript is missing,
unreadable or took too long, and a file's ``reason`` says why its lines can't be placed (``changed``: the file is no
longer the one the run was given). What no row can show is :data:`NOT_SEEN`.

**It can't change a run.** It starts after the session has exited and the runner has recorded everything else, reads
within :data:`TIME_LIMIT_S`, never raises, and its command always exits 0.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import signal
import statistics
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from scout import error_log, jsonl_log, paths, safe_write
from scout import run_id as run_ids
from scout.kb.usage.match import expand
from scout.plural import count
from scout.run_start import BRAIN_FILES, BRAIN_MAX_BYTES

FILENAME = "brain-reads.jsonl"
MAX_BYTES = 4 * 1024 * 1024  # a briefing's row is about 15 KB: two files hold months of runs
TIME_LIMIT_S = 10.0
MAX_LINE_BYTES = 64 * 1024 * 1024
DEFAULT_RUNS = 20

OK = "ok"
UNKNOWN = "unknown"
# Why a run's reads aren't known.
REASONS = ("other_runtime", "no_transcript", "unreadable", "too_big", "timed_out", "no_phase_files", "error")
# Why the lines a run read of one file can't be placed in its sections.
FILE_REASONS = ("changed", "unreadable")

# Printed with every summary: a section with no reads may still have been read one of these ways.
NOT_SEEN = (
    "Which lines a shell command or a search returned: those reads are counted, not placed in a section.",
    "A command that reaches the file without naming it (a wildcard, a folder search, a script), or that names it "
    "but can't be shown to read it (counted as a mention).",
    "Reads by an attempt that failed and was retried: only the last attempt counts.",
    "Whether the session used what it read, or still had it in context later.",
)

FILES = tuple(BRAIN_FILES.values())
COUNTS = ("full_reads", "partial_reads", "unplaced_reads", "shell_reads", "shell_mentions")
_NAMES = tuple(n.encode() for n in FILES)
_MODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")


def log_path(vault: Path | None = None) -> Path:
    return paths.logs_dir(vault) / FILENAME


# ----- the headings Scout ships -----------------------------------------------------------------------------------

_HEADING_RE = re.compile(r"^(#{1,3})[ \t]+(.*?)[ \t]*$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_PLACEHOLDER_RE = re.compile(r"\{\{[A-Z0-9_]+\}\}")
_PHASE_DIRS = ("core", "connectors", "modes", "research", "respond", "custom")


@dataclass(frozen=True)
class Shipped:
    """One heading under ``phases/``. ``part`` is the phase section it is in, ``letters`` how much of it is literal."""

    name: str
    part: tuple[str, str]
    level: int
    pattern: re.Pattern[str]
    letters: int


def phases_root() -> Path:
    return Path(__file__).resolve().parents[2] / "phases"


def headings(lines: Sequence[str]) -> Iterator[tuple[int, int, str]]:
    """``(line number, level, text)`` of each heading of level 1 to 3, outside code fences. Lines count from 1."""
    fence = ""
    for n, line in enumerate(lines, 1):
        if m := _FENCE_RE.match(line):
            mark = m.group(1)
            if not fence:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence) and not line.strip().strip(mark[0]):
                fence = ""
            continue
        if not fence and (h := _HEADING_RE.match(line)):
            yield n, len(h.group(1)), h.group(2)


def _shipped(where: str, part: tuple[str, str], level: int, text: str) -> Shipped | None:
    literal = _PLACEHOLDER_RE.split(text)
    letters = sum(c.isalnum() for piece in literal for c in piece)
    if not letters:
        return None  # nothing but a placeholder: it would match any heading
    pattern = re.compile(".{0,200}?".join(re.escape(piece) for piece in literal))
    return Shipped(f"{where} › {text}", part, level, pattern, letters)


def shipped_headings(root: Path | None = None) -> list[Shipped]:
    """Every heading Scout ships, in assembly order; empty when this engine has no ``phases/`` beside it."""
    from scout.scripts.brain_overlay import OVERLAY_DIR
    from scout.scripts.phase_assembly import parse_phase_file

    root = root or phases_root()
    found: list[Shipped | None] = []
    for folder in _PHASE_DIRS:
        for path in sorted((root / folder).glob("*.md")):
            try:
                sections = parse_phase_file(path)
            except (OSError, ValueError, yaml.YAMLError):  # assembly skips such a file too
                continue
            source = f"{folder}/{path.stem}"
            texts = [(s.slot, level, text) for s in sections for _, level, text in headings(s.body.split("\n"))]
            twice = {t for t, n in Counter(text for _, _, text in texts).items() if n > 1}
            for slot, level, text in texts:  # a heading the file uses twice also says which part of it it's in
                where = f"{source} ({slot})" if text in twice else source
                found.append(_shipped(where, (source, slot), level, text))
    if not found:
        return []
    for name in FILES:  # what assembly itself adds: the title, and the heading over the vault's own rules
        kind = name.removesuffix(".md")
        found.append(_shipped("assembly", ("assembly", kind), 1, kind))
        found.append(_shipped("assembly", ("assembly", "local"), 2, f"Local Rules ({OVERLAY_DIR}/{kind}/)"))
    return [h for h in found if h is not None]


def _match(shipped: Sequence[Shipped], level: int, text: str, part: tuple[str, str] | None) -> Shipped | None:
    """The shipped heading ``text`` is. Phases reuse some ("Rules"), so one in the phase section the heading before
    it came from wins, then the one with the most literal text."""
    hits = [h for h in shipped if h.level == level and h.pattern.fullmatch(text)]
    return max(hits, key=lambda h: (h.part == part, h.letters), default=None)


@dataclass(frozen=True)
class Outline:
    """A brain file's sections. ``where`` holds each line's section, by index from line 1; None is ``other``."""

    lines: int
    last_text_line: int
    where: tuple[str | None, ...]
    others: int  # headings Scout doesn't ship


def outline(text: str, shipped: Sequence[Shipped]) -> Outline:
    lines = text.split("\n")
    if lines and not lines[-1]:
        lines.pop()
    where: list[str | None] = [None] * len(lines)
    at = list(headings(lines))
    part: tuple[str, str] | None = None
    others = 0
    for i, (start, level, title) in enumerate(at):
        end = at[i + 1][0] if i + 1 < len(at) else len(lines) + 1
        hit = _match(shipped, level, title, part)
        if hit is None:
            others += 1
            continue
        part = hit.part
        where[start - 1 : end - 1] = [hit.name] * (end - start)
    last = max((n for n, line in enumerate(lines, 1) if line.strip()), default=0)
    return Outline(len(lines), last, tuple(where), others)


# ----- the transcript ---------------------------------------------------------------------------------------------


class _Unknown(Exception):
    """The run's reads can't be known; ``args[0]`` is one of :data:`REASONS`."""


class _TimedOut(BaseException):
    """The time limit passed. Not an ``Exception``, so nothing on the way swallows it."""


@contextmanager
def _time_limit(seconds: float) -> Iterator[None]:
    def stop(_sig: int, _frame: object) -> None:
        raise _TimedOut

    previous = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


# Programs that print the file they are given.
_READERS = frozenset(
    "awk bat cat cut egrep fgrep fold gawk grep head less more nl rg sed strings tac tail tr ugrep".split()
)
_SEPARATOR_RE = re.compile(r"[();|&]+")
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_]\w*=")
_NAMED_RE = re.compile(r"""([^\s'"=<>|;&()]*?)\b(""" + "|".join(map(re.escape, FILES)) + r")(?!\.?[\w-])")
READ, MENTION = "read", "mention"


@dataclass(frozen=True)
class Vault:
    """The vault's spellings, to tell its brain files from other files of the same name."""

    roots: tuple[str, ...]

    @classmethod
    def at(cls, vault: Path) -> Vault:
        return cls(tuple({os.path.normpath(vault), str(vault.resolve())}))

    def brain(self, raw: object, cwd: str) -> str | None:
        """The brain file ``raw`` names, or None."""
        if not isinstance(raw, str) or not raw.endswith(FILES):
            return None
        folder, name = os.path.split(os.path.normpath(os.path.join(cwd, expand(raw))))
        return name if name in FILES and folder in self.roots else None


def shell_files(command: str, cwd: str, vault: Vault) -> dict[str, str]:
    """The brain files a shell command names: ``read`` when a program that prints files is given one, else
    ``mention`` (git, a script, an edit, a path built from a variable)."""
    if not any(name in command for name in FILES):
        return {}
    found: dict[str, str] = {}
    for m in _NAMED_RE.finditer(command):
        if "$" in m.group(1) or vault.brain(m.group(0), cwd):
            found[m.group(2)] = MENTION
    lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars="();<>|&")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:  # an unclosed quote
        return found
    words: list[str] = []
    for token in [*tokens, ";"]:
        if not _SEPARATOR_RE.fullmatch(token):
            words.append(token)
            continue
        while words and _ASSIGNMENT_RE.match(words[0]):
            words.pop(0)
        if words:
            program, args = os.path.basename(words[0]), words[1:]
            if program == "cd" and args:
                cwd = os.path.join(cwd, expand(args[-1]))
            edits = program == "sed" and any(a.startswith(("-i", "--in-place")) for a in args)
            written = {i + 1 for i, a in enumerate(args) if a.startswith(">")}
            for i, arg in enumerate(args):
                if name := vault.brain(arg, cwd):
                    reads = program in _READERS and not edits and i not in written
                    found[name] = READ if reads else found.get(name, MENTION)
        words = []
    return found


@dataclass
class Tally:
    """How one brain file was read by the session itself, or by its subagents."""

    counts: Counter[str] = field(default_factory=Counter)
    lines: set[int] = field(default_factory=set)
    spans: list[tuple[int, int, int | None]] = field(default_factory=list)  # start, end, the total the tool gave


@dataclass
class Scan:
    """What one transcript says: the session's name and its reads by (file, whether a subagent made them)."""

    title: str | None = None
    tallies: dict[tuple[str, bool], Tally] = field(default_factory=dict)

    def tally(self, file: str, sub: bool) -> Tally:
        return self.tallies.setdefault((file, sub), Tally())


_NUMBERED_RE = re.compile(r"^ *(\d{1,9})(?:\t|→)", re.M)


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _span(content: object, detail: object) -> tuple[int, int, int | None] | None:
    """The lines a Read returned: from the numbers on them, else from the tool's own figures. None when neither
    says (a file the session is told hasn't changed since it last read it)."""
    info = detail.get("file") if isinstance(detail, dict) else None
    info = info if isinstance(info, dict) else {}
    total = _int(info.get("totalLines")) or None
    if isinstance(content, list):
        content = "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    start = end = 0
    for m in _NUMBERED_RE.finditer(content if isinstance(content, str) else ""):
        n = int(m.group(1))
        if not start:
            start = end = n
        elif n == end + 1:
            end = n
    if not start and (start := _int(info.get("startLine"))):
        end = start + _int(info.get("numLines")) - 1
    return (start, end, total) if 0 < start <= end else None


def _lines(path: Path) -> Iterator[bytes]:
    with safe_write.open_read(path) as f:
        while line := f.readline(MAX_LINE_BYTES + 1):
            if len(line) > MAX_LINE_BYTES:
                raise _Unknown("too_big")
            yield line


def scan(path: Path, vault: Vault, *, cwd: str, subagent: bool = False, into: Scan | None = None) -> Scan:
    """Read one transcript. Only lines that can matter are decoded: a transcript runs to many megabytes.

    A read counts once its result is there and isn't an error, so a denied, failed or interrupted one doesn't.
    """
    out = into or Scan()
    pending: dict[str, tuple[str, dict[str, str], bool]] = {}  # tool_use id -> (tool, {file: how}, subagent)
    for line in _lines(path):
        named = b'"tool_use"' in line and any(n in line for n in _NAMES)
        answers = bool(pending) and b'"tool_result"' in line and any(i.encode() in line for i in pending)
        if not (named or answers or b'"custom-title"' in line):
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            if line.endswith(b"\n"):
                raise _Unknown("unreadable") from None
            break  # the last line, cut short when the session was killed
        if not isinstance(row, dict):
            continue
        if row.get("type") == "custom-title" and isinstance(row.get("customTitle"), str):
            out.title = row["customTitle"]
            continue
        message = row.get("message")
        blocks = message.get("content") if isinstance(message, dict) else None
        here = row["cwd"] if isinstance(row.get("cwd"), str) and row["cwd"] else cwd
        sub = subagent or row.get("isSidechain") is True
        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                tool, given = block.get("name"), block.get("input")
                if not isinstance(block.get("id"), str) or not isinstance(given, dict):
                    continue
                files: dict[str, str] = {}
                if tool == "Bash" and isinstance(given.get("command"), str):
                    files = shell_files(given["command"], here, vault)
                elif tool in ("Read", "Grep"):
                    name = vault.brain(given.get("file_path" if tool == "Read" else "path"), here)
                    files = {name: READ} if name else {}
                if files:
                    pending[block["id"]] = (str(tool), files, sub)
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in pending:
                tool, files, sub_use = pending.pop(block["tool_use_id"])
                if block.get("is_error") is True:
                    continue
                for file, how in files.items():
                    tally = out.tally(file, sub_use)
                    if tool != "Read":
                        tally.counts["shell_reads" if how == READ else "shell_mentions"] += 1
                    elif span := _span(block.get("content"), row.get("toolUseResult")):
                        tally.spans.append(span)
                    else:
                        tally.counts["unplaced_reads"] += 1
    return out


def _last_attempt(vault: Path, name: str, started: datetime, home: Path | None) -> tuple[Path, Scan, int]:
    """The transcript of the run's last attempt (every attempt carries the run's ``--name``), and how many it had."""
    from scout.scripts.run_cost import projects_dir, transcript_dirs

    floor = started.timestamp() - 60  # the transcript is created as the session starts
    places = Vault.at(vault)
    found: list[tuple[float, Path, Scan]] = []
    for folder in transcript_dirs(vault, projects_dir(home)):
        for path in sorted(folder.glob("*.jsonl")):
            got = Scan()
            try:
                changed = path.lstat().st_mtime
                if changed < floor:
                    continue
                scan(path, places, cwd=str(vault), into=got)
            except (OSError, _Unknown) as e:
                if got.title in (None, name):  # it may be this run's, so the rest can't stand in for it
                    raise e if isinstance(e, _Unknown) else _Unknown("unreadable") from None
                continue
            if got.title == name:
                found.append((changed, path, got))
    if not found:
        raise _Unknown("no_transcript")
    _, path, got = max(found, key=lambda f: f[0])
    return path, got, len(found)


# ----- the row ----------------------------------------------------------------------------------------------------


def _outline_of(
    vault: Path, file: str, shipped: Sequence[Shipped], *, sha256: str | None, started: datetime
) -> Outline | str:
    """The file's sections as the run saw them, or one of :data:`FILE_REASONS`.

    The run's own brain file must still have the hash it was given with. Another one has no hash on record: it
    must not have changed since the run started.
    """
    try:
        with safe_write.open_read(vault / file) as f:
            changed = os.fstat(f.fileno()).st_mtime
            data: bytes = f.read(BRAIN_MAX_BYTES + 1)
    except OSError:
        return "unreadable"
    if len(data) > BRAIN_MAX_BYTES:
        return "unreadable"
    same = hashlib.sha256(data).hexdigest() == sha256 if sha256 else changed <= started.timestamp()
    return outline(data.decode("utf-8", "replace"), shipped) if same else "changed"


def _place(tally: Tally, sections: Outline | None) -> None:
    """Judge each Read full or partial, and mark the lines it returned."""
    for start, end, total in tally.spans:
        last = sections.last_text_line if sections else total
        if last is None:
            tally.counts["unplaced_reads"] += 1
            continue
        tally.counts["full_reads" if start == 1 and end >= last else "partial_reads"] += 1
        if sections:
            tally.lines.update(range(start, min(end, sections.lines) + 1))


def _file_row(file: str, given: bool, own: Tally, sub: Tally, sections: Outline | str) -> dict[str, Any]:
    known = sections if isinstance(sections, Outline) else None
    for tally in (own, sub):
        _place(tally, known)
    row: dict[str, Any] = {
        "file": file,
        "given": given,
        "reason": sections if isinstance(sections, str) else None,
        "lines": None,
        "lines_read": None,
        "lines_read_by_subagents_only": None,
        "session": {k: own.counts[k] for k in COUNTS},
        "subagents": {k: sub.counts[k] for k in COUNTS},
        "sections": None,
        "other": None,
    }
    if known is None:
        return row
    read, sub_only = own.lines | sub.lines, sub.lines - own.lines
    per: dict[str | None, list[int]] = {}
    for n, name in enumerate(known.where, 1):
        got = per.setdefault(name, [0, 0, 0])
        got[0] += 1
        got[1] += n in read
        got[2] += n in sub_only
    other = per.pop(None, [0, 0, 0])
    row.update(
        lines=known.lines,
        lines_read=len(read),
        lines_read_by_subagents_only=len(sub_only),
        sections=[[name, *got] for name, got in per.items()],
        other={"sections": known.others, "lines": other[0], "read": other[1]},
    )
    return row


def measure(
    vault: Path,
    *,
    name: str,
    started: datetime,
    runner: str,
    runtime: str,
    brain_sha256: str | None = None,
    home: Path | None = None,
    phases: Path | None = None,
) -> dict[str, Any]:
    """The row's ``attempts``, ``subagents_unread`` and ``files``. Raises :class:`_Unknown`."""
    from scout.kb.usage.collect import subagent_paths

    if runtime != "claude-code":
        raise _Unknown("other_runtime")
    shipped = shipped_headings(phases)
    if not shipped:
        raise _Unknown("no_phase_files")
    transcript, got, attempts = _last_attempt(vault, name, started, home)
    places = Vault.at(vault)
    unread = 0
    for path in subagent_paths(transcript):
        one = Scan()
        try:
            scan(path, places, cwd=str(vault), subagent=True, into=one)
        except (OSError, _Unknown):
            unread += 1
            continue
        for (file, sub), tally in one.tallies.items():
            mine = got.tally(file, sub)
            mine.counts.update(tally.counts)
            mine.spans += tally.spans
    given = BRAIN_FILES[runner]
    files = []
    for file in FILES:
        if file != given and (file, False) not in got.tallies and (file, True) not in got.tallies:
            continue
        sections = _outline_of(vault, file, shipped, sha256=brain_sha256 if file == given else None, started=started)
        files.append(_file_row(file, file == given, got.tally(file, False), got.tally(file, True), sections))
    return {"attempts": attempts, "subagents_unread": unread, "files": files}


def record(
    vault: Path,
    *,
    name: str,
    started: datetime,
    mode: str,
    runner: str,
    runtime: str = "claude-code",
    brain_sha256: str | None = None,
    limit_s: float = TIME_LIMIT_S,
    home: Path | None = None,
    phases: Path | None = None,
) -> dict[str, Any] | None:
    """Append the run's row and return it; None when there is no run id to key it by, or it couldn't be written.

    Never raises: whatever goes wrong makes the row ``unknown``, or leaves it out.
    """
    try:
        if (run_id := run_ids.current()) is None:
            return None
        row: dict[str, Any] = {
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "run_id": run_id,
            "mode": mode,
            "runner": runner,
            "status": OK,
            "reason": None,
            "attempts": 0,
            "subagents_unread": 0,
            "files": [],
        }
        try:
            with _time_limit(limit_s):
                row.update(
                    measure(
                        vault,
                        name=name,
                        started=started,
                        runner=runner,
                        runtime=runtime,
                        brain_sha256=brain_sha256 or None,
                        home=home,
                        phases=phases,
                    )
                )
        except _TimedOut:
            row.update(status=UNKNOWN, reason="timed_out")
        except _Unknown as e:
            row.update(status=UNKNOWN, reason=e.args[0])
        except Exception:  # noqa: BLE001 - see above
            error_log.record("brain_reads:measure", vault=vault)
            row.update(status=UNKNOWN, reason="error")
        jsonl_log.append(log_path(vault), row, max_bytes=MAX_BYTES)
    except Exception:  # noqa: BLE001 - see above
        error_log.record("brain_reads:record", vault=vault)
        return None
    return row


# ----- reading it back --------------------------------------------------------------------------------------------


def _nonneg(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _clean_file(raw: object, names: Collection[str]) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or raw.get("file") not in FILES:
        return None
    out: dict[str, Any] = {
        "file": raw["file"],
        "given": raw.get("given") is True,
        "reason": raw["reason"] if raw.get("reason") in FILE_REASONS else None,
    }
    placed = isinstance(raw.get("sections"), list) and out["reason"] is None
    for key in ("lines", "lines_read", "lines_read_by_subagents_only"):
        out[key] = _nonneg(raw.get(key)) if placed else None
    for who in ("session", "subagents"):
        counts = raw.get(who)
        counts = counts if isinstance(counts, dict) else {}
        out[who] = {k: _nonneg(counts.get(k)) for k in COUNTS}
    out["sections"] = out["other"] = None
    if placed:
        kept: list[list[Any]] = []
        raw_other = raw.get("other")
        raw_other = raw_other if isinstance(raw_other, dict) else {}
        other = {k: _nonneg(raw_other.get(k)) for k in ("sections", "lines", "read")}
        for item in raw["sections"]:
            if not (isinstance(item, list) and len(item) == 4 and isinstance(item[0], str)):
                continue
            lines, read, sub_only = (_nonneg(v) for v in item[1:])
            if item[0] in names:
                kept.append([item[0], lines, read, sub_only])
            else:  # a heading Scout no longer ships, or a row something else wrote
                other = {
                    "sections": other["sections"] + 1,
                    "lines": other["lines"] + lines,
                    "read": other["read"] + read,
                }
        out["sections"], out["other"] = kept, other
    return out


def clean(row: Mapping[str, Any], names: Collection[str]) -> dict[str, Any] | None:
    """``row`` with every value checked: a run can write ``.scout-logs``, and what's read here reaches the app and
    the terminal. A section name Scout doesn't ship is counted as ``other``."""
    if not run_ids.valid(row.get("run_id")):
        return None
    mode, reason = row.get("mode"), row.get("reason")
    known = row.get("status") == OK
    files = row.get("files") if known else None
    return {
        "run_id": row["run_id"],
        "mode": mode if isinstance(mode, str) and _MODE_RE.fullmatch(mode) else "unknown",
        "status": OK if known else UNKNOWN,
        "reason": None if known else reason if reason in REASONS else "error",
        "attempts": _nonneg(row.get("attempts")),
        "subagents_unread": _nonneg(row.get("subagents_unread")),
        "files": [f for f in (_clean_file(f, names) for f in (files if isinstance(files, list) else [])) if f],
    }


def for_ledger(vault: Path, *, since: datetime) -> dict[str, dict[str, Any]]:
    """Each run's reads by run id, for ``scoutctl runs --json``: counts and line totals, without the sections."""
    out: dict[str, dict[str, Any]] = {}
    for raw in jsonl_log.since(log_path(vault), since):
        if (row := clean(raw, ())) is None:
            continue
        files = [{k: v for k, v in f.items() if k not in ("sections", "other")} for f in row["files"]]
        out[row["run_id"]] = {
            "status": row["status"],
            "reason": row["reason"],
            "attempts": row["attempts"],
            "subagents_unread": row["subagents_unread"],
            "files": files,
        }
    return out


def _median(values: Iterable[float]) -> float | None:
    got = list(values)
    return statistics.median(got) if got else None


def _file_summary(file: str, runs: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """One brain file over a mode's known runs, or None when none was given it or opened it."""
    entries = [f for r in runs for f in r["files"] if f["file"] == file]
    if not entries:
        return None
    placed = [f for f in entries if f["sections"] is not None]
    # A run that never opened a file it wasn't given has no entry: it read none of it.
    unopened = len(runs) - len(entries)
    shares: dict[str, list[tuple[int, int, int]]] = {}
    for f in placed:
        for name, lines, read, sub_only in f["sections"]:
            shares.setdefault(name, []).append((lines, read, sub_only))
    sections = []
    for name, got in shares.items():
        share = _median([read / lines if lines else 0.0 for lines, read, _ in got] + [0.0] * unopened)
        sections.append(
            {
                "name": name,
                "lines": round(_median(lines for lines, _, _ in got) or 0),
                "runs": len(got) + unopened,
                "runs_read": sum(1 for _, read, _ in got if read),
                "runs_read_by_subagents_only": sum(1 for _, read, sub in got if read and read == sub),
                "median_share_read": round(share or 0.0, 3),
            }
        )
    totals = {who: {k: sum(f[who][k] for f in entries) for k in COUNTS} for who in ("session", "subagents")}
    touched = sum(1 for f in entries if any(f[who][k] for who in totals for k in COUNTS if k != "shell_mentions"))
    return {
        "file": file,
        "given": any(f["given"] for f in entries),
        "runs": len(runs),
        "runs_opened": touched,
        "runs_not_placed": len(entries) - len(placed),
        "median_lines": round(_median(f["lines"] for f in placed) or 0),
        "median_lines_read": round(_median([f["lines_read"] for f in placed] + [0] * unopened) or 0),
        **totals,
        "sections": sections,
        "other": {k: round(_median(f["other"][k] for f in placed) or 0) for k in ("sections", "lines", "read")},
    }


def summary(vault: Path, *, runs: int = DEFAULT_RUNS, phases: Path | None = None) -> dict[str, Any]:
    """The newest ``runs`` recorded runs of each mode: which sections they read, and what isn't known."""
    names = {h.name for h in shipped_headings(phases)}
    by_mode: dict[str, list[dict[str, Any]]] = {}
    seen: set[str] = set()
    for raw in jsonl_log.newest_first(log_path(vault)):
        row = clean(raw, names)
        if row is None or row["run_id"] in seen:
            continue
        seen.add(row["run_id"])
        mine = by_mode.setdefault(row["mode"], [])
        if len(mine) < runs:
            mine.append(row)
    modes = []
    for mode in sorted(by_mode):
        rows = by_mode[mode]
        known = [r for r in rows if r["status"] == OK]
        modes.append(
            {
                "mode": mode,
                "runs": len(rows),
                "unknown": dict(sorted(Counter(r["reason"] for r in rows if r["status"] != OK).items())),
                "retried": sum(1 for r in known if r["attempts"] > 1),
                "runs_with_unread_subagents": sum(1 for r in known if r["subagents_unread"]),
                "files": [f for f in (_file_summary(file, known) for file in FILES) if f],
            }
        )
    return {"schema_version": 1, "runs_per_mode": runs, "modes": modes, "not_seen": list(NOT_SEEN)}


def _counts_text(counts: Mapping[str, int]) -> str:
    return (
        f"{counts['full_reads']} full, {counts['partial_reads']} partial, "
        f"{count(counts['shell_reads'], 'shell read')}, {count(counts['shell_mentions'], 'shell mention')}, "
        f"{counts['unplaced_reads']} unplaced"
    )


def describe(doc: Mapping[str, Any]) -> str:
    """:func:`summary` for a terminal: the totals, and the sections fewer than half of a mode's runs opened."""
    if not doc["modes"]:
        return "No run has recorded its reads yet.\n"
    out = [f"What each run read of its instructions, newest {doc['runs_per_mode']} runs of each mode.", ""]
    for mode in doc["modes"]:
        unknown = ", ".join(f"{n} {reason}" for reason, n in mode["unknown"].items())
        out.append(f"{mode['mode']}: {count(mode['runs'], 'run')}" + (f", unknown: {unknown}" if unknown else ""))
        for f in mode["files"]:
            label = "" if f["given"] else " (not this run's own file)"
            out.append(
                f"  {f['file']}{label}: opened in {f['runs_opened']} of {f['runs']}, "
                f"median {f['median_lines_read']} of {f['median_lines']} lines"
            )
            out.append(f"    reads: {_counts_text(f['session'])}")
            if any(f["subagents"].values()):
                out.append(f"    by subagents: {_counts_text(f['subagents'])}")
            if f["runs_not_placed"]:
                out.append(f"    {count(f['runs_not_placed'], 'run')} not placed: the file changed or can't be read")
            if f["given"]:
                rare = [s for s in f["sections"] if s["runs_read"] * 2 < s["runs"]]
                out += [f"    {s['runs_read']}/{s['runs']} runs, {s['lines']} lines: {s['name']}" for s in rare]
        out.append("")
    out.append("Not seen:")
    out += [f"  - {line}" for line in doc["not_seen"]]
    return "\n".join(out) + "\n"


__all__ = [
    "DEFAULT_RUNS",
    "FILENAME",
    "FILE_REASONS",
    "MAX_BYTES",
    "NOT_SEEN",
    "OK",
    "REASONS",
    "TIME_LIMIT_S",
    "UNKNOWN",
    "clean",
    "describe",
    "for_ledger",
    "headings",
    "log_path",
    "measure",
    "outline",
    "record",
    "scan",
    "shell_files",
    "shipped_headings",
    "summary",
]
