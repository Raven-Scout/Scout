"""Which parts of its brain file a run read, taken from its transcript once it has ended (#930).

The runner tells a session to read its brain file (``SKILL.md``, ``DREAMING.md``, ``RESEARCH.md`` or
``RESPOND.md``) in full. Sessions don't always do that, and nothing said which sections they skipped. The
runner's last step, ``scoutctl brain-reads record``, reads the session's transcript and appends one row to
``.scout-logs/brain-reads.jsonl``, keyed by the run's id::

    {"ts": "…", "run_id": "…", "mode": "morning-briefing", "runner": "scout", "status": "ok", "reason": null,
     "attempts": 1, "subagents_unread": 0, "files": [{"file": "SKILL.md", "given": true, "reason": null,
       "lines": 2228, "lines_read": 1160, "lines_read_by_subagents_only": 0, "lines_read_at_least": null,
       "session": {"full_reads": 0, "partial_reads": 3, "unplaced_reads": 0, "shell_reads": 0, "shell_mentions": 1},
       "subagents": {…the same counts…},
       "sections": [["core/run-modes › Weekend Scope", 9, 9, 0], …], "other": {"sections": 2, "lines": 30, "read": 0},
       "sections_at_least": null}]}

A section is a heading (levels 1 to 3) and the lines up to the next one: its lines, how many of them the run read,
and how many of those only a subagent read. **Its name is always the text of a heading Scout ships** under ``phases/``,
with its ``{{PLACEHOLDER}}`` as shipped. An owner can edit a brain file, so any other heading is counted under
``other`` and never named. No file text, command or path is kept.

**A row says what it doesn't know.** ``status`` is ``unknown``, with a ``reason``, when the transcript is missing,
unreadable or took too long, and a file's ``reason`` says why the lines the run read of it aren't known
(:data:`FILE_REASONS`): its ``lines_read`` and ``sections`` are then null, never 0. When the reason is ``unplaced`` the
row still keeps what is known, apart and under names that say it is a lower bound: ``lines_read_at_least`` and
``sections_at_least`` (null otherwise, and absent from older rows). A section not in full there may have been read all
the same. What no row can show is :data:`NOT_SEEN`.

**Shell commands.** ``shell_reads`` counts the commands that returned text of the file, or may have, and
``shell_mentions`` those that only name it (``wc``, ``grep -c``). :mod:`scout.brain_shell` finds the lines a command
returned; one whose lines it can't all name makes the file ``unplaced``, unless the run is known to have read all of it.

**It can't change a run.** It starts after the session has exited and the runner has recorded everything else, reads
within :data:`TIME_LIMIT_S`, and the runner ignores its exit code.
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

from scout import brain_shell, error_log, jsonl_log, paths, safe_write
from scout import run_id as run_ids
from scout.kb.usage.match import expand
from scout.plural import count
from scout.run_start import BRAIN_FILES, BRAIN_MAX_BYTES

FILENAME = "brain-reads.jsonl"
MAX_BYTES = 4 * 1024 * 1024  # a briefing's row is about 15 KB: two files hold months of runs
TIME_LIMIT_S = 10.0
MAX_LINE_BYTES = 64 * 1024 * 1024
MAX_ROW_BYTES = 256 * 1024  # a longer line in the log is no row of ours: the readers skip it
MAX_COUNT = BRAIN_MAX_BYTES  # no brain file has more lines, and no run makes more reads
DEFAULT_RUNS = 20

OK = "ok"
UNKNOWN = "unknown"
# Why a run's reads aren't known.
REASONS = ("other_runtime", "no_transcript", "unreadable", "too_big", "timed_out", "no_phase_files", "error")
# Why the lines a run read of one file aren't known: the file changed since, can't be read now, or the run read it
# in a way that doesn't say which lines it got (some shell commands, a search, a Read that names no lines).
UNPLACED = "unplaced"
FILE_REASONS = ("changed", "unreadable", UNPLACED)

# Printed with every summary: a section with no reads may still have been read one of these ways.
NOT_SEEN = (
    "Which lines some shell commands returned (a loop, a pipe that reshapes the text, a search without line numbers). "
    "A run with one is left out of the section figures, unless it read the whole file as well. What it is known to "
    "have read is given apart, as 'known in part'.",
    "A command that reaches the file without naming it (a wildcard, a folder search, a script), or that names it "
    "but has no program known to print files (counted as a mention).",
    "Reads by an attempt that failed and was retried: only the last attempt counts.",
    "Whether the session used what it read, or still had it in context later.",
)

FILES = tuple(BRAIN_FILES.values())
COUNTS = ("full_reads", "partial_reads", "unplaced_reads", "shell_reads", "shell_mentions")
_NAMES = tuple(n.encode() for n in FILES)
OTHER_MODE = "other"
_MODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")


def log_path(vault: Path | None = None) -> Path:
    return paths.logs_dir(vault) / FILENAME


# ----- the headings Scout ships -----------------------------------------------------------------------------------

_HEADING_RE = re.compile(r"^(#{1,3})[ \t]+(.*?)[ \t]*$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_PLACEHOLDER_RE = re.compile(r"\{\{[A-Z0-9_]+\}\}")
_LOCAL_RULES = ("assembly", "local")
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
    """Every heading Scout ships in a brain file of this computer's runs, in assembly order; empty when this engine
    has no ``phases/`` beside it."""
    from scout.scripts.brain_overlay import OVERLAY_DIR
    from scout.scripts.phase_assembly import parse_phase_file

    root = root or phases_root()
    found: list[Shipped | None] = []
    for folder in _PHASE_DIRS:
        for path in sorted((root / folder).glob("*.md")):
            try:
                sections = [s for s in parse_phase_file(path) if "laptop" in s.runs_in]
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
        found.append(_shipped("assembly", _LOCAL_RULES, 2, f"Local Rules ({OVERLAY_DIR}/{kind}/)"))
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
    text: tuple[str, ...] = field(default=(), repr=False)  # the lines themselves, to check a command's output against


def outline(text: str, shipped: Sequence[Shipped]) -> Outline:
    """Each line's section. An owner's own heading takes the deeper ones under it along ("Rules" there is not a
    shipped "Rules"), but one of level 1 only up to the next shipped heading of level 2: nearly every section Scout
    ships has that level, so a "# My notes" near the top would take the whole file. The heading over the vault's own
    rules, which assembly puts last, takes everything after it."""
    lines = text.split("\n")
    if lines and not lines[-1]:
        lines.pop()
    where: list[str | None] = [None] * len(lines)
    at = list(headings(lines))
    part: tuple[str, str] | None = None
    others = 0
    own_level: int | None = None  # the owner's heading we are under; 0 once in the vault's own rules
    for i, (start, level, title) in enumerate(at):
        end = at[i + 1][0] if i + 1 < len(at) else len(lines) + 1
        under = own_level is not None and level > own_level and (own_level, level) != (1, 2)
        hit = None if under else _match(shipped, level, title, part)
        if hit is None:
            others += 1
            if (own_level is None or level <= own_level) and not (i == 0 and level == 1):  # not a renamed title
                own_level = level
            continue
        own_level = 0 if hit.part == _LOCAL_RULES else None
        part = hit.part
        where[start - 1 : end - 1] = [hit.name] * (end - start)
    last = max((n for n, line in enumerate(lines, 1) if line.strip()), default=0)
    return Outline(len(lines), last, tuple(where), others, tuple(lines))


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
_READER_RE = re.compile(r"(?<![\w.-])(?:" + "|".join(sorted(_READERS)) + r")(?![\w.-])")
# Of those, the ones whose first operand is a pattern or a script, unless an option gave it: the letters of the
# options that give it, of the others that take a value, and the long options that take one. An option left out
# here can only make a search look like a read, never a read like a search.
_GREP = ("ef", "ABCDdgmt", ("after-context", "before-context", "max-count", "include", "exclude", "exclude-dir"))
_AWK = ("Eef", "Fvi", ("field-separator", "assign", "include"))
_SEARCHERS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    **dict.fromkeys(("grep", "egrep", "fgrep", "ugrep"), _GREP),
    "rg": ("ef", "ABCEMTdgjmrt", ("after-context", "before-context", "max-count", "glob", "iglob", "type", "type-not")),
    "sed": ("ef", "", ()),
    **dict.fromkeys(("awk", "gawk"), _AWK),
}
_PATTERN_OPTIONS = ("regexp", "file", "expression", "source", "exec")
_READS_FROM_SCRIPT_RE = re.compile(r"getline|\br\s")  # an awk or a sed script that prints a file it names
_SEPARATOR_RE = re.compile(r"[();|&]+")
_CD_RE = re.compile(r"(?<![\w.-])cd\s")
_RELATIVE_RE = re.compile(r"(?:[^/~].*/)?")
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


def _patterns(program: str, args: Sequence[str]) -> list[str]:
    """Those of a search program's ``args`` that are its pattern or script, not a file it prints."""
    gives, takes, long = _SEARCHERS[program]
    found: list[str] = []
    waiting = True  # for the first operand, which is the pattern unless an option gave one
    options = True
    left = iter(args)
    for arg in left:
        if options and arg == "--":
            options = False
        elif options and arg.startswith("--"):
            name, eq, _ = arg[2:].partition("=")
            if any(o.startswith(name) for o in _PATTERN_OPTIONS):  # grep and sed take one cut short
                waiting = False
                found.append(arg if eq else next(left, ""))
            elif not eq and name in long:
                next(left, "")
        elif options and arg.startswith("-") and len(arg) > 1:
            at = next((i for i, letter in enumerate(arg) if i and letter in gives + takes), 0)
            if at:
                value = arg if arg[at + 1 :] else next(left, "")
                if arg[at] in gives:
                    waiting = False
                    found.append(value)
        elif waiting:
            waiting = False
            found.append(arg)
    return found


def shell_files(command: str, cwd: str, vault: Vault) -> dict[str, str]:
    """The brain files a shell command names, each as ``read`` or ``mention``.

    It is a ``read`` when the command also has a program that prints files, or can't be split into words, unless the
    name is only what a search looks for (``grep -rn SKILL.md notes/``). That takes some commands for reads that
    aren't, like ``git diff SKILL.md | head``: better a run left out of the figures than one said to have read
    nothing. For the same reason a path that starts with a variable is taken for the vault's."""
    if not any(name in command for name in FILES):
        return {}

    def named(text: str) -> Counter[str]:
        hits = _NAMED_RE.finditer(text)
        return Counter(m.group(2) for m in hits if "$" in m.group(1) or vault.brain(m.group(0), cwd))

    found = named(command)
    lexer = shlex.shlex(command.replace("\n", " ; "), posix=True, punctuation_chars="();<>|&")
    lexer.whitespace_split = True
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:  # an unclosed quote, or an apostrophe in a comment
        if _CD_RE.search(command):  # then any relative path may be the vault's
            found.update(m.group(2) for m in _NAMED_RE.finditer(command) if _RELATIVE_RE.fullmatch(m.group(1)))
        return dict.fromkeys(found, READ)
    searched: Counter[str] = Counter()
    here = cwd
    words: list[str] = []
    for token in [*tokens, ";"]:
        if not _SEPARATOR_RE.fullmatch(token):
            words.append(token)
            continue
        if len(words) > 1 and words[0] == "cd" and "$" not in words[-1]:  # else: where, isn't known
            here = os.path.join(here, expand(words[-1]))
        for word in words:  # a name that is the vault's only from the folder the command went to
            if (name := vault.brain(word, here)) and not vault.brain(word, cwd):
                found[name] += 1
        programs = [os.path.basename(word) for word in words]
        first = next((i for i, program in enumerate(programs) if program in _READERS), None)
        if first is not None and programs[first] in _SEARCHERS:
            for pattern in _patterns(programs[first], words[first + 1 :]):
                if not _READS_FROM_SCRIPT_RE.search(pattern):
                    searched += named(pattern)
        words = []
    reader = _READER_RE.search(command)
    return {name: READ if reader and n > searched[name] else MENTION for name, n in found.items()}


@dataclass
class Shell:
    """A shell command that returned text of a brain file, or may have: what it can print, and what came back."""

    parts: brain_shell.Parts
    output: brain_shell.Output


@dataclass
class Tally:
    """How one brain file was read by the session itself, or by its subagents."""

    counts: Counter[str] = field(default_factory=Counter)
    lines: set[int] = field(default_factory=set)
    spans: list[tuple[int, int, int | None]] = field(default_factory=list)  # start, end, the total the tool gave
    shell: list[Shell | None] = field(default_factory=list)  # one for each shell read
    blind: bool = False  # it read lines that can't be named


@dataclass(frozen=True)
class Use:
    """One finished tool call that names brain files."""

    tool: str
    files: Mapping[str, str]  # file -> READ or MENTION
    subagent: bool
    span: tuple[int, int, int | None] | None  # the lines a Read returned: start, end, the total the tool gave
    shell: Shell | None = None  # None too for a command whose output went elsewhere


@dataclass
class Scan:
    """What a session's transcripts say: its name and its tool calls by id. A subagent's transcript can repeat its
    parent's rows, so an id counts once, as the session's own."""

    title: str | None = None
    uses: dict[str, Use] = field(default_factory=dict)

    def add(self, use_id: str, use: Use) -> None:
        if (have := self.uses.get(use_id)) is None or (have.subagent and not use.subagent):
            self.uses[use_id] = use

    def tally(self, file: str, subagent: bool) -> Tally:
        """How the session itself, or its subagents, read ``file``."""
        out = Tally()
        for use in self.uses.values():
            if use.subagent is not subagent or (how := use.files.get(file)) is None:
                continue
            if use.tool != "Read":
                out.counts["shell_reads" if how == READ else "shell_mentions"] += 1
                if how == READ:
                    out.shell.append(use.shell)
            elif use.span:
                out.spans.append(use.span)
            else:
                out.counts["unplaced_reads"] += 1
        return out


_NUMBERED_RE = re.compile(r"^ *(\d{1,9})(?:\t|→)", re.M)
_NUMBERED_LINE_RE = re.compile(r"^ *\d{1,9}(?:\t|→)(.*)$", re.M)


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _text(content: object) -> str:
    if isinstance(content, list):
        content = "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict))
    return content if isinstance(content, str) else ""


def _span(content: object, detail: object) -> tuple[int, int, int | None] | None:
    """The lines a Read returned: from the numbers on them, else from the tool's own figures. None when neither
    says (a file the session is told hasn't changed since it last read it)."""
    info = detail.get("file") if isinstance(detail, dict) else None
    info = info if isinstance(info, dict) else {}
    total = _int(info.get("totalLines")) or None
    start = end = 0
    for m in _NUMBERED_RE.finditer(_text(content)):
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

    A read counts once its result is there and isn't an error, so a denied, failed or interrupted one doesn't. A shell
    command that ran and then failed still returned what it printed.

    An output too long to show is saved to a file, and the session gets the start of it. When it then reads all of that
    file, it got the rest too.
    """
    out = into or Scan()
    # tool_use id -> (tool, {file: how}, subagent, what the command can print)
    pending: dict[str, tuple[str, dict[str, str], bool, brain_shell.Parts | None]] = {}
    saved: dict[str, brain_shell.Output] = {}  # the file an output was saved to -> the output
    opened: dict[str, str] = {}  # tool_use id of a Read of one -> the file
    for line in _lines(path):
        named = b'"tool_use"' in line and any(n in line for n in (*_NAMES, *(s.encode() for s in saved)))
        answers = b'"tool_result"' in line and any(i.encode() in line for i in (*pending, *opened))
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
                parts = None
                if tool == "Bash" and isinstance(given.get("command"), str):
                    files = shell_files(given["command"], here, vault)
                    if READ in files.values():
                        parts = brain_shell.parts(given["command"], here, vault.brain)
                        files = {f: MENTION if parts.silent(f) else how for f, how in files.items()}
                        if given.get("run_in_background") is True:
                            parts = None
                elif tool == "Read" and given.get("file_path") in saved:
                    opened[block["id"]] = given["file_path"]
                elif tool in ("Read", "Grep"):
                    name = vault.brain(given.get("file_path" if tool == "Read" else "path"), here)
                    files = {name: READ} if name else {}
                if files:
                    pending[block["id"]] = (str(tool), files, sub, parts)
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in pending:
                tool, files, sub_use, parts = pending.pop(block["tool_use_id"])
                result = _text(block.get("content"))
                if block.get("is_error") is True and not (tool == "Bash" and brain_shell.ran(result)):
                    continue
                detail = row.get("toolUseResult")
                span = _span(block.get("content"), detail) if tool == "Read" else None
                shell = None
                if parts and not (isinstance(detail, dict) and detail.get("backgroundTaskId")):
                    shell = Shell(parts, brain_shell.Output.of(result))
                    if shell.output.saved:
                        saved[shell.output.saved] = shell.output
                out.add(block["tool_use_id"], Use(tool, files, sub_use, span, shell))
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in opened:
                output = saved[opened.pop(block["tool_use_id"])]
                span = _span(block.get("content"), row.get("toolUseResult"))
                if block.get("is_error") is not True and span and span[0] == 1 and span[2] and span[1] >= span[2]:
                    output.read_back("\n".join(_NUMBERED_LINE_RE.findall(_text(block.get("content")))))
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


def _place(tally: Tally, file: str, sections: Outline | None, texts: Mapping[str, Sequence[str]]) -> None:
    """Judge each Read full or partial, and mark the lines it and each shell command returned."""
    for start, end, total in tally.spans:
        last = sections.last_text_line if sections else total
        if last is None:
            tally.counts["unplaced_reads"] += 1
            continue
        tally.counts["full_reads" if start == 1 and end >= last else "partial_reads"] += 1
        if sections:
            tally.lines.update(range(start, min(end, sections.lines) + 1))
    tally.blind = tally.counts["unplaced_reads"] > 0
    for shell in tally.shell if sections else ():
        seen, whole = brain_shell.returned(shell.parts, file, texts, shell.output) if shell else (set[int](), False)
        tally.lines |= seen
        tally.blind |= not whole


def _file_row(file: str, given: bool, own: Tally, sub: Tally, outlines: Mapping[str, Outline | str]) -> dict[str, Any]:
    """One file's entry. ``outlines`` has every brain file the run named: a command can read two."""
    sections = outlines[file]
    known = sections if isinstance(sections, Outline) else None
    texts = {name: o.text for name, o in outlines.items() if isinstance(o, Outline)}
    for tally in (own, sub):
        _place(tally, file, known, texts)
    read, sub_only = own.lines | sub.lines, sub.lines - own.lines
    # it saw lines we can't name, so the rest can't be called unread
    part = known is not None and (own.blind or sub.blind) and not read.issuperset(range(1, known.last_text_line + 1))
    row: dict[str, Any] = {
        "file": file,
        "given": given,
        "reason": UNPLACED if part else sections if isinstance(sections, str) else None,
        "lines": None,
        "lines_read": None,
        "lines_read_by_subagents_only": None,
        "lines_read_at_least": None,
        "session": {k: own.counts[k] for k in COUNTS},
        "subagents": {k: sub.counts[k] for k in COUNTS},
        "sections": None,
        "other": None,
        "sections_at_least": None,
    }
    if known is None:
        return row
    per: dict[str | None, list[int]] = {}
    for n, name in enumerate(known.where, 1):
        got = per.setdefault(name, [0, 0, 0])
        got[0] += 1
        got[1] += n in read
        got[2] += n in sub_only
    other = per.pop(None, [0, 0, 0])
    if part:
        found = [[name, *got] for name, got in per.items() if got[1]]
        row.update(lines=known.lines, lines_read_at_least=len(read), sections_at_least=found)
        return row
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
        for use_id, use in one.uses.items():
            got.add(use_id, use)
    given = BRAIN_FILES[runner]
    named = {file for use in got.uses.values() for file in use.files}
    outlines = {
        file: _outline_of(vault, file, shipped, sha256=brain_sha256 if file == given else None, started=started)
        for file in FILES
        if file == given or file in named
    }
    files = [
        _file_row(file, file == given, got.tally(file, False), got.tally(file, True), outlines) for file in outlines
    ]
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

    An error of any kind makes the row ``unknown``, or leaves it out.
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


def _count(value: object, most: int = MAX_COUNT) -> int:
    """``value`` as a count from 0 to ``most``; 0 for anything else."""
    return min(value, most) if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _clean_sections(raw: list[Any], names: Collection[str]) -> tuple[dict[str, list[Any]], list[tuple[int, int]]]:
    """A row's sections by name, and the lines and lines read of each under a heading Scout no longer ships (or in a
    row something else wrote)."""
    kept: dict[str, list[Any]] = {}
    unnamed = []
    for item in raw:
        if not (isinstance(item, list) and len(item) == 4 and isinstance(item[0], str)):
            continue
        lines = _count(item[1])
        read = _count(item[2], lines)
        if item[0] in names:
            kept.setdefault(item[0], [item[0], lines, read, _count(item[3], read)])
        else:
            unnamed.append((lines, read))
    return kept, unnamed


def _clean_file(raw: Mapping[str, Any], names: Collection[str]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "file": raw["file"],
        "given": raw.get("given") is True,
        "reason": raw["reason"] if raw.get("reason") in FILE_REASONS else None,
    }
    placed = isinstance(raw.get("sections"), list) and out["reason"] is None
    most = MAX_COUNT
    for key in ("lines", "lines_read", "lines_read_by_subagents_only"):  # each at most the one before
        most = _count(raw.get(key), most)
        out[key] = most if placed else None
    # Known in part: rows from before shell commands were placed have neither figure.
    part = out["reason"] == UNPLACED and isinstance(raw.get("sections_at_least"), list)
    lines = _count(raw.get("lines"))
    if part:
        out["lines"] = lines
    out["lines_read_at_least"] = _count(raw.get("lines_read_at_least"), lines) if part else None
    for who in ("session", "subagents"):
        counts = raw.get(who)
        counts = counts if isinstance(counts, dict) else {}
        out[who] = {k: _count(counts.get(k)) for k in COUNTS}
    out["sections"] = out["other"] = out["sections_at_least"] = None
    if part:
        out["sections_at_least"] = list(_clean_sections(raw["sections_at_least"], names)[0].values())
    if placed:
        raw_other = raw.get("other")
        raw_other = raw_other if isinstance(raw_other, dict) else {}
        other = {k: _count(raw_other.get(k)) for k in ("sections", "lines", "read")}
        kept, unnamed = _clean_sections(raw["sections"], names)
        for lines, read in unnamed:
            other = {"sections": other["sections"] + 1, "lines": other["lines"] + lines, "read": other["read"] + read}
        lines = _count(other["lines"])
        out["sections"] = list(kept.values())
        out["other"] = {"sections": _count(other["sections"]), "lines": lines, "read": _count(other["read"], lines)}
    return out


def known_modes(vault: Path) -> frozenset[str]:
    """The modes a run can have: the slots Scout ships or has shipped, those in the vault's schedule, the one-off
    runs, and the runners' own names for a run started by hand."""
    from scout.errors import ConfigError
    from scout.schedule import ONE_OFF_RUNS, RETIRED_DEFAULT_SLOTS, load_default_schedule, load_schedule

    modes = {
        "manual",
        "dreaming-manual",
        "research-manual",
        "respond",
        *load_default_schedule(),
        *RETIRED_DEFAULT_SLOTS,
    }
    modes |= {run.mode for run in ONE_OFF_RUNS.values()}
    try:
        slots = load_schedule(paths.state_dir(vault) / "schedule.yaml")
        modes |= {k for k in slots if isinstance(k, str) and _MODE_RE.fullmatch(k)}
    except (ConfigError, OSError, ValueError):
        pass  # none, or one the schedule tick refuses too
    return frozenset(modes)


def clean(row: Mapping[str, Any], names: Collection[str], modes: Collection[str]) -> dict[str, Any] | None:
    """``row`` with every value checked: a run can write ``.scout-logs``, and what's read here reaches the app and
    the terminal. A section name Scout doesn't ship is counted as ``other``, and so is a mode no run has."""
    if not run_ids.valid(row.get("run_id")):
        return None
    mode, reason = row.get("mode"), row.get("reason")
    known = row.get("status") == OK
    raw_files = row.get("files") if known else None
    files: dict[str, dict[str, Any]] = {}
    for raw in raw_files if isinstance(raw_files, list) else []:
        if isinstance(raw, dict) and raw.get("file") in FILES and raw["file"] not in files:
            files[raw["file"]] = _clean_file(raw, names)
    return {
        "run_id": row["run_id"],
        "mode": mode if isinstance(mode, str) and mode in modes else OTHER_MODE,
        "status": OK if known else UNKNOWN,
        "reason": None if known else reason if reason in REASONS else "error",
        "attempts": _count(row.get("attempts")),
        "subagents_unread": _count(row.get("subagents_unread")),
        "files": list(files.values()),
    }


_SECTION_KEYS = ("sections", "other", "sections_at_least")


def for_ledger(vault: Path, *, since: datetime) -> dict[str, dict[str, Any]]:
    """Each run's reads by run id, for ``scoutctl runs --json``: counts and line totals, without the sections."""
    out: dict[str, dict[str, Any]] = {}
    for raw in jsonl_log.since(log_path(vault), since, max_row_bytes=MAX_ROW_BYTES):
        if (row := clean(raw, (), ())) is None:
            continue
        files = [{k: v for k, v in f.items() if k not in _SECTION_KEYS} for f in row["files"]]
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
    # Left out of every figure below that is about lines or sections, and counted by why.
    left_out = Counter(f["reason"] or UNPLACED for f in entries if f["sections"] is None)
    # A run that never opened a file it wasn't given has no entry: it read none of it.
    unopened = len(runs) - len(entries)
    shares: dict[str, list[tuple[int, int, int]]] = {}
    for f in placed:
        for name, lines, read, sub_only in f["sections"]:
            shares.setdefault(name, []).append((lines, read, sub_only))
    # Runs known in part are among those left out. What they are known to have read is counted apart: that they read
    # a section is a fact, that they didn't is not.
    in_part = [f for f in entries if f["sections_at_least"] is not None]
    more: dict[str, list[int]] = {}
    for f in in_part:
        for name, lines, read, _ in f["sections_at_least"]:
            if read:
                more.setdefault(name, []).append(lines)
    sections = []
    for name in dict.fromkeys((*shares, *more)):
        got = shares.get(name, [])
        share = _median([read / lines if lines else 0.0 for lines, read, _ in got] + [0.0] * unopened)
        sections.append(
            {
                "name": name,
                "lines": round(_median([lines for lines, _, _ in got] or more[name]) or 0),
                "runs": len(got) + unopened,
                "runs_read": sum(1 for _, read, _ in got if read),
                "runs_read_by_subagents_only": sum(1 for _, read, sub in got if read and read == sub),
                "median_share_read": None if share is None else round(share, 3),
                "more_runs_read": len(more.get(name, ())),
            }
        )
    totals = {who: {k: sum(f[who][k] for f in entries) for k in COUNTS} for who in ("session", "subagents")}
    touched = sum(1 for f in entries if any(f[who][k] for who in totals for k in COUNTS if k != "shell_mentions"))
    return {
        "file": file,
        "given": any(f["given"] for f in entries),
        "runs": len(runs),
        "runs_opened": touched,
        "runs_left_out": dict(sorted(left_out.items())),
        "runs_known_in_part": len(in_part),
        "median_lines": round(_median(f["lines"] for f in placed) or 0) if placed else None,
        "median_lines_read": round(_median([f["lines_read"] for f in placed] + [0] * unopened) or 0)
        if placed
        else None,
        "median_lines_read_at_least": round(_median(f["lines_read_at_least"] for f in in_part) or 0)
        if in_part
        else None,
        **totals,
        "sections": sections,
        # Under headings Scout doesn't ship, or above the first one. The most lines too: a median can hide a run's.
        "other": {k: round(_median(f["other"][k] for f in placed) or 0) for k in ("sections", "lines", "read")}
        | {"most_lines": max((f["other"]["lines"] for f in placed), default=0)},
    }


def summary(vault: Path, *, runs: int = DEFAULT_RUNS, phases: Path | None = None) -> dict[str, Any]:
    """The newest ``runs`` recorded runs of each mode: which sections they read, and what isn't known."""
    names = {h.name for h in shipped_headings(phases)}
    known_mode = known_modes(vault)
    by_mode: dict[str, list[dict[str, Any]]] = {}
    seen: set[str] = set()
    for raw in jsonl_log.newest_first(log_path(vault), max_row_bytes=MAX_ROW_BYTES):
        row = clean(raw, names, known_mode)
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


_LEFT_OUT = {
    UNPLACED: "read it, or may have, through a shell command, a search or a read that names no lines",
    "changed": "the file changed since",
    "unreadable": "the file can't be read now",
}


def describe(doc: Mapping[str, Any]) -> str:
    """:func:`summary` for a terminal: the totals, and the sections fewer than half of a mode's runs opened."""
    if not doc["modes"]:
        return "No run has recorded its reads yet.\n"
    out = [f"What each run read of its instructions, newest {doc['runs_per_mode']} runs of each mode.", ""]
    for mode in doc["modes"]:
        unknown = ", ".join(f"{n} {reason}" for reason, n in mode["unknown"].items())
        out.append(f"{mode['mode']}: {count(mode['runs'], 'run')}" + (f", unknown: {unknown}" if unknown else ""))
        if mode["retried"]:
            out.append(f"  {count(mode['retried'], 'run')} retried: only the last attempt counts")
        if n := mode["runs_with_unread_subagents"]:
            out.append(f"  {count(n, 'run')} with a subagent whose reads aren't known")
        for f in mode["files"]:
            label = "" if f["given"] else " (not this run's own file)"
            median = f"median {f['median_lines_read']} of {f['median_lines']} lines"
            out.append(
                f"  {f['file']}{label}: opened in {f['runs_opened']} of {f['runs']}, "
                + ("lines read not known" if f["median_lines"] is None else median)
            )
            out.append(f"    reads: {_counts_text(f['session'])}")
            if any(f["subagents"].values()):
                out.append(f"    by subagents: {_counts_text(f['subagents'])}")
            for reason, n in f["runs_left_out"].items():
                out.append(f"    {count(n, 'run')} left out of the line and section figures: {_LEFT_OUT[reason]}")
            if part := f["runs_known_in_part"]:
                least = count(f["median_lines_read_at_least"], "line")
                out.append(f"    known in part in {part} of them: median at least {least} read")
            if (other := f["other"])["most_lines"]:
                out.append(
                    f"    in no section Scout ships: median {other['read']} of {other['lines']} lines read, "
                    f"at most {count(other['most_lines'], 'line')} in a run"
                )
            if f["given"]:
                rare = [s for s in f["sections"] if s["runs_read"] * 2 < s["runs"]]
                for s in rare:
                    also = f"and {s['more_runs_read']} of {part} known in part, " if part else ""
                    out.append(f"    {s['runs_read']}/{s['runs']} runs, {also}{s['lines']} lines: {s['name']}")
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
    "known_modes",
    "log_path",
    "measure",
    "outline",
    "record",
    "scan",
    "shell_files",
    "shipped_headings",
    "summary",
]
