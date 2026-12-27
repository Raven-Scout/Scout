"""The answers inbox, ``inbox/answers.md`` (design D4): what the owner told Scout about its questions.

Written only through :func:`put` and :func:`drop` (one lock, atomic writes); a run removes an entry once it has
acted on it. An answer's text is block-quoted line by line, so nothing in it can pass for a heading or a field.
A section a hand edit made unreadable is kept byte for byte by every write.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from scout import layout
from scout.errors import QuestionError
from scout.questions.files import in_vault, read_regular
from scout.questions.lock import questions_lock
from scout.safe_write import atomic_write_text

VERBS = ("answer", "decide", "dismiss")
HEADER = (
    "# Answers\n\n"
    "<!-- scout:answers v1 - written by `scoutctl questions`; a run removes an entry once it has acted on it -->\n\n"
)
_HEADING = re.compile(r"^## (q-[0-9a-f]+) · (answer|decide|dismiss) · (\S.*?)\s*$")
_ID = re.compile(r"^q-[0-9a-f]{12}$")
_AT = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d$")
_FIELD = re.compile(r"^- (file|reason|question): ?(.*)$")


@dataclass(frozen=True)
class Entry:
    id: str
    verb: str  # "answer" | "decide" | "dismiss"
    at: str  # "YYYY-MM-DD HH:MM", the engine clock, set by the caller
    file: str
    reason: str
    question: str
    text: str  # the owner's words (verb "answer"), else ""


def _one_line(value: str) -> str:
    return " ".join(value.split())


def _block(entry: Entry) -> str:
    lines = [
        f"## {entry.id} · {entry.verb} · {entry.at}",
        f"- file: {_one_line(entry.file)}",
        f"- reason: {_one_line(entry.reason)}",
        f"- question: {_one_line(entry.question)}",
    ]
    if entry.text:
        lines.append("")
        lines.extend(f"> {line}" if line else ">" for line in entry.text.split("\n"))
    return "\n".join(lines) + "\n"


def render_entry(entry: Entry) -> str:
    """One entry's section, as the file holds it."""
    return _block(entry)


def render(entries: list[Entry]) -> str:
    """The whole file for ``entries``: the header, then one section each."""
    return _join(HEADER, [_block(e) for e in entries])


def _chunks(text: str) -> tuple[str, list[str]]:
    """Split into the preamble and the sections (each from its ``## `` line to the next); bytes kept."""
    lines = text.split("\n")
    starts = [i for i, line in enumerate(lines) if line.startswith("## ")]
    if not starts:
        return text, []
    offsets = [0]
    for line in lines[:-1]:
        offsets.append(offsets[-1] + len(line) + 1)
    cuts = [offsets[i] for i in starts] + [len(text)]
    return text[: cuts[0]], [text[cuts[i] : cuts[i + 1]] for i in range(len(starts))]


def _parse_chunk(chunk: str) -> Entry | None:
    lines = chunk.split("\n")
    m = _HEADING.match(lines[0])
    if not m:
        return None
    fields: dict[str, str] = {}
    quoted: list[str] = []
    body = False
    for line in lines[1:]:
        if line.startswith(">"):
            body = True
            quoted.append(line[2:] if line.startswith("> ") else line[1:])
            continue
        if not line.strip():
            continue
        f = _FIELD.match(line)
        if body or not f:
            return None
        fields[f.group(1)] = f.group(2)
    if "file" not in fields or "question" not in fields or not in_vault(fields["file"]):
        return None  # an entry that names a place outside the vault is a hand edit, never the app's
    return Entry(
        m.group(1),
        m.group(2),
        m.group(3),
        fields["file"],
        fields.get("reason", ""),
        fields["question"],
        "\n".join(quoted),
    )


def parse(text: str) -> list[Entry]:
    """The entries in ``text``; a section that does not parse is skipped."""
    return [e for e in (_parse_chunk(c) for c in _chunks(text)[1]) if e is not None]


def _path(vault: Path) -> Path:
    return vault / layout.for_vault(vault).paths["answers_inbox"]


def _read_text(path: Path) -> str | None:
    try:
        raw = read_regular(path)
        return None if raw is None else raw.decode("utf-8")
    except UnicodeDecodeError:
        raise QuestionError(f"{path} is not UTF-8 text; fix or remove it") from None


def read(vault: Path) -> list[Entry]:
    """Every readable entry, in file order (works on a layout v1 vault too)."""
    text = _read_text(_path(vault))
    return [] if text is None else parse(text)


def _require_v2(vault: Path) -> Path:
    if layout.layout_version(vault) != 2:
        raise QuestionError("this vault has the old layout, so answers cannot be saved: upgrade the vault first")
    return _path(vault)


def _join(preamble: str, chunks: list[str]) -> str:
    """Preamble and sections as one file: a blank line between sections, a final newline; bytes are only added."""
    out = preamble
    for chunk in chunks:
        if out and not out.endswith("\n\n"):
            out += "\n" if out.endswith("\n") else "\n\n"
        out += chunk
    return out if out.endswith("\n") else out + "\n"


def put(vault: Path, entry: Entry) -> Path:
    """Add ``entry``, or replace the entry with the same id in place; every other section keeps its bytes."""
    if entry.verb not in VERBS:
        raise QuestionError(f"unknown verb {entry.verb!r}; use one of {', '.join(VERBS)}")
    if not _ID.fullmatch(entry.id):
        raise QuestionError(f"bad question id {entry.id!r}; it looks like q-0123456789ab")
    if not _AT.fullmatch(entry.at):
        raise QuestionError(f"bad time {entry.at!r}; use YYYY-MM-DD HH:MM")
    path = _require_v2(vault)
    with questions_lock(vault):
        text = _read_text(path)
        preamble, chunks = (HEADER, []) if text is None else _chunks(text)
        if text is not None and not chunks and not preamble.strip():
            preamble = HEADER
        block = _block(entry)
        for i, chunk in enumerate(chunks):
            found = _parse_chunk(chunk)
            if found is not None and found.id == entry.id:
                chunks[i] = block
                break
        else:
            chunks.append(block)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, _join(preamble, chunks))
    return path


def drop(vault: Path, id: str) -> bool:
    """Remove the entry ``id``; False when there is none. The header stays when the last one goes."""
    path = _require_v2(vault)
    with questions_lock(vault):
        text = _read_text(path)
        if text is None:
            return False
        preamble, chunks = _chunks(text)
        keep = [c for c in chunks if (e := _parse_chunk(c)) is None or e.id != id]
        if len(keep) == len(chunks):
            return False
        atomic_write_text(path, _join(preamble, keep))
    return True
