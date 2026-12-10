"""Study notes under ``knowledge-base/projects/*/research/*.md``.

A study note is a markdown file whose frontmatter ``type`` is ``lab-experiment``
(a result) or ``lab-prereg`` (a pre-registration, running only). Everything
else in those folders is ignored, and costs only its frontmatter: a note's body
is read only once its ``type`` says it is a study. Linked project or research
folders and linked files are skipped, so a scan never leaves the vault. Reading
never raises and never writes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, TextIO

import yaml

from scout.kb.frontmatter import FENCE, frontmatter_block

STUDY_TYPE = "lab-experiment"
PREREG_TYPE = "lab-prereg"
VERDICTS = ("PASS", "FAIL", "KILL", "MIXED", "INCONCLUSIVE")
HEADLINE_MAX = 200
DATE_KEYS = ("completed", "date", "as_of")
FRONTMATTER_MAX_LINES = 400

_VERDICT_PREFIX = "Pre-registered verdict:"
_MOMENT = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?")
_VERDICT_WORD = re.compile(r"\b(" + "|".join(VERDICTS) + r")\b", re.IGNORECASE)
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
_PLAIN_RULES = (
    (re.compile(r"\[\[[^\]|]*\|([^\]]*)\]\]"), r"\1"),
    (re.compile(r"\[\[([^\]]*)\]\]"), r"\1"),
    (re.compile(r"\[([^\]]*)\]\([^)]*\)"), r"\1"),
    (re.compile(r"\*\*(.+?)\*\*"), r"\1"),
    (re.compile(r"\*(.+?)\*"), r"\1"),
    (re.compile(r"(?<![\w])_(.+?)_(?![\w])"), r"\1"),
    (re.compile(r"`([^`]*)`"), r"\1"),
)


class _NoTimestampLoader(yaml.SafeLoader):
    """SafeLoader that leaves timestamps as strings, so ``2026-13-45`` cannot raise."""


_NoTimestampLoader.yaml_implicit_resolvers = {
    ch: [(tag, rx) for tag, rx in rules if tag != "tag:yaml.org,2002:timestamp"]
    for ch, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


@dataclass(frozen=True)
class StudyNote:
    rel: str
    type: str
    thread: str
    sid: str
    status: str
    title: str
    date: str | None
    since: str | None
    headline: str
    verdict: str | None
    # The first of DATE_KEYS that is present but not a real date, as ``key: value``; None when ``date`` is set or
    # no date key is present.
    bad_date: str | None = None


def iso_moment(value: object) -> str | None:
    """``YYYY-MM-DD`` or ``YYYY-MM-DDTHH:MM`` from a YAML value; offset and seconds dropped."""
    if isinstance(value, datetime):  # before date: datetime subclasses date
        return value.strftime("%Y-%m-%dT%H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        return None
    for m in _MOMENT.finditer(value):
        try:
            day = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        clock = m.group(2)
        if clock is not None:
            try:
                datetime.strptime(clock, "%H:%M")
            except ValueError:
                clock = None
        return f"{day.isoformat()}T{clock}" if clock else day.isoformat()
    return None


def plain(markdown: str) -> str:
    """Emphasis, code ticks and links reduced to their text."""
    out = markdown
    for pattern, repl in _PLAIN_RULES:
        out = pattern.sub(repl, out)
    return out


def first_sentence(text: str, limit: int = HEADLINE_MAX) -> str:
    """Text up to the first sentence end, cut to ``limit`` characters with an ellipsis."""
    text = text.strip()
    m = _SENTENCE_END.search(text)
    if m:
        text = text[: m.end()]
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _sid(value: object) -> str:
    """The frontmatter ``id``: a string, or a bare integer YAML read as one (``id: 7``); never a bool."""
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return _text(value)


def _head(handle: TextIO) -> list[str] | None:
    """The frontmatter's lines, read up to its closing fence and no further; None without one."""
    lines: list[str] = []
    for raw in handle:
        line = raw.rstrip("\r\n")
        if not lines and line.rstrip() != FENCE:
            return None
        lines.append(line)
        if len(lines) > 1 and line.rstrip() == FENCE:
            return frontmatter_block(lines)
        if len(lines) > FRONTMATTER_MAX_LINES:
            return None
    return None


def _parse(block: list[str]) -> dict[str, Any] | None:
    text = "\n".join(block)
    try:
        try:
            data = yaml.safe_load(text) or {}
        except ValueError:  # a timestamp that is not a real date, e.g. 2026-13-45
            data = yaml.load(text, Loader=_NoTimestampLoader) or {}  # noqa: S506 - SafeLoader subclass
    except (yaml.YAMLError, ValueError, TypeError, OverflowError):
        return None
    return data if isinstance(data, dict) else None


def _read_body(handle: TextIO) -> list[str]:
    return handle.read().splitlines()


def _read(path: Path) -> tuple[dict[str, Any], list[str]] | None:
    """A study note's frontmatter and body. Any other note costs its frontmatter only (spec §1, scan cost)."""
    try:
        with path.open(encoding="utf-8") as handle:
            block = _head(handle)
            if block is None:
                return None
            data = _parse(block)
            if data is None or data.get("type") not in (STUDY_TYPE, PREREG_TYPE):
                return None
            return data, _read_body(handle)
    except (OSError, UnicodeError):
        return None


def _first_moment(fm: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    for key in keys:
        found = iso_moment(fm.get(key))
        if found:
            return found
    return None


def _bad_date(fm: dict[str, Any]) -> str | None:
    for key in DATE_KEYS:
        value = fm.get(key)
        if value is not None and value != "" and iso_moment(value) is None:
            return f"{key}: {value}"
    return None


def _verdict(fm: dict[str, Any], headline: str) -> str | None:
    declared = fm.get("verdict")
    if isinstance(declared, str):
        source = declared
    elif headline.startswith(_VERDICT_PREFIX):
        source = headline[len(_VERDICT_PREFIX) :]
    else:
        return None
    m = _VERDICT_WORD.search(source)
    return m.group(1).upper() if m else None


def _note(vault: Path, path: Path) -> StudyNote | None:
    read = _read(path)
    if read is None:
        return None
    fm, body = read
    kind = fm.get("type")
    if kind not in (STUDY_TYPE, PREREG_TYPE):
        return None
    h1 = next((i for i, ln in enumerate(body) if ln.startswith("# ")), None)
    title = body[h1][2:].strip() if h1 is not None else ""
    title = title or _text(fm.get("title")) or path.stem
    declared = fm.get("headline")
    if isinstance(declared, str) and declared.strip():
        headline = first_sentence(declared)
    else:
        after = body[(h1 + 1 if h1 is not None else 0) :]
        line = next((ln.strip() for ln in after if ln.strip() and not ln.lstrip().startswith("#")), "")
        headline = first_sentence(plain(line))
    since_key = "registered" if kind == PREREG_TYPE else "planned"
    return StudyNote(
        rel=path.relative_to(vault).as_posix(),
        type=kind,
        thread=_text(fm.get("thread")),
        sid=_sid(fm.get("id")),
        status=_text(fm.get("status")),
        title=title,
        date=_first_moment(fm, DATE_KEYS),
        since=iso_moment(fm.get(since_key)),
        headline=headline,
        verdict=_verdict(fm, headline),
        bad_date=None if _first_moment(fm, DATE_KEYS) else _bad_date(fm),
    )


def scan(vault: Path) -> list[StudyNote]:
    """Every study note under a projects folder's ``*/research/`` (each space's ``knowledge-base/<space>/projects``
    on layout v2, ``knowledge-base/projects`` on layout v1), sorted by path. A linked project folder, research
    folder or note is skipped: ``glob`` follows linked folders, and a link can point outside the vault."""
    from scout.kb.structure import _space_defaults

    try:
        default, every, _linked = _space_defaults(vault)
        paths = sorted(
            path for projects in (every or (default,)) for path in (vault / projects).glob("*/research/*.md")
        )
    except OSError:
        return []
    notes: list[StudyNote] = []
    for path in paths:
        try:
            research, project = path.parent, path.parent.parent
            if path.is_symlink() or research.is_symlink() or project.is_symlink() or not path.is_file():
                continue
            note = _note(vault, path)
        except (OSError, ValueError):
            continue
        if note is not None:
            notes.append(note)
    return notes
