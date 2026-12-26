"""Collect the open questions of a vault: ``[needs:...]`` markers in notes and today's "Your Input Needed" rows.

Read-only except for the ask cache (``.scout-cache/questions-asked.json``). Which commit added a marker, and so when
and by which run it was asked, comes from one ``git log -S`` per marker, cached by question id.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from scout import config as scout_config
from scout import layout
from scout.questions import markers
from scout.safe_write import atomic_write_text

PASSAGE_MAX = 600
CACHE_REL = ".scout-cache/questions-asked.json"
DIGEST_HEADING = "### Your Input Needed"
GIT_TIMEOUT_S = 30

_HEADING_RE = re.compile(r"^ {0,3}#{1,6}\s+(.*?)\s*#*\s*$")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_TAG_RE = re.compile(r"\[#([A-Za-z0-9]{2,12})\]")
_ASKER_RE = re.compile(r"^(\S+) \[\d{1,2}:\d{2}")
_MARKER_ANY_RE = re.compile(markers._MARKER_RE.pattern)
# A pipe inside a ``[[wikilink|alias]]`` (escaped or not) does not end a digest cell.
_WIKILINK_RE = re.compile(r"\[\[[^\[\]\n]*\]\]")
# "+3 more in Questions": the line under a capped digest table, which some runs write as a row.
_MORE_RE = re.compile(r"^\+\d+ more\b")


@dataclass(frozen=True)
class Found:
    id: str
    source: str  # "marker" | "digest"
    kind: str
    reason: str
    question: str
    file: str  # vault-relative
    line: int  # 1-based
    heading: str | None
    passage: str
    space: str | None
    about: str | None
    due: date | None
    asked_at: str | None  # ISO-8601
    asked_by: str | None


@dataclass(frozen=True)
class MalformedFound:
    file: str
    line: int
    text: str


def collect(vault: Path, today: date | None = None) -> list[Found]:
    """Every marker question and unmatched digest row, sorted by file then line."""
    return scan(vault, today)[0]


def malformed(vault: Path) -> list[MalformedFound]:
    """Every ``[needs:`` in a counted file that does not parse, sorted by file then line."""
    return scan(vault, None)[1]


def scan(
    vault: Path, today: date | None = None, *, settled: Iterable[str] = ()
) -> tuple[list[Found], list[MalformedFound]]:
    """Both lists from one pass over the notes: the questions (:func:`collect`) and the malformed markers.

    ``settled`` holds the wording of questions already dismissed or waiting in the answers inbox: a digest row
    that repeats one is not a new question (its marker is gone, and today's digest was not rewritten).
    """
    lay = layout.for_vault(vault)
    spaces = [s.key for s in scout_config.load_spaces(vault)] if lay.version >= 2 else []
    found: list[Found] = []
    bad: list[MalformedFound] = []
    asked = _AskedCache(vault)
    seen_ids: set[str] = set()
    for rel in _files(vault, lay):
        try:
            data = (vault / rel).read_bytes()
        except OSError:
            continue
        if b"[needs:" not in data:
            continue
        text = data.decode("utf-8", errors="replace")
        ms, mal = markers.find(text)
        bad.extend(MalformedFound(rel, m.line, m.text) for m in mal)
        if not ms:
            continue
        lines = text.split("\n")
        is_context = rel.startswith(lay["context_notes_dir"] + "/")
        space = _space_of(rel, lay, spaces) if not is_context else _frontmatter_space(text)
        about_note = Path(rel).stem if is_context else None
        for m in ms:
            qid = markers.question_id(rel, m.question)
            if qid in seen_ids:
                continue
            seen_ids.add(qid)
            passage = _passage(lines, m.line - 1)
            at, by = asked.lookup(qid, rel, text[m.start : m.end])
            found.append(
                Found(
                    id=qid,
                    source="marker",
                    kind=markers.kind_of(m.reason),
                    reason=m.reason,
                    question=m.question,
                    file=rel,
                    line=m.line,
                    heading=_heading_above(lines, m.line - 1),
                    passage=passage,
                    space=space,
                    about=about_note or tag_in(m.question) or tag_in(passage),
                    due=m.due,
                    asked_at=at,
                    asked_by=by,
                )
            )
    asked.save(seen_ids)
    open_questions = {markers.normalize(f.question) for f in found} | {markers.normalize(s) for s in settled}
    found.extend(_digest_rows(vault, lay, today or scout_config.today(vault), open_questions))
    found.sort(key=lambda f: (f.file, f.line))
    bad.sort(key=lambda b: (b.file, b.line))
    return found, bad


def _files(vault: Path, lay: layout.Layout) -> Iterator[str]:
    """Vault-relative notes that count: knowledge base, context notes, records. Never daily files, brain, archives."""
    seen: set[str] = set()
    roots = [(lay["knowledge_base"], True), (lay["context_notes_dir"], False), (lay["records_dir"], True)]
    for root, recurse in roots:
        base = vault / root
        if base.is_symlink() or not base.is_dir():
            continue
        for path in sorted(base.rglob("*.md") if recurse else base.glob("*.md")):
            if path.is_symlink() or not path.is_file():
                continue
            rel = path.relative_to(vault).as_posix()
            if rel in seen or rel.startswith(lay["brain_dir"] + "/") or "archive" in path.relative_to(vault).parts[:-1]:
                continue
            seen.add(rel)
            yield rel


def _space_of(rel: str, lay: layout.Layout, spaces: list[str]) -> str | None:
    for key in spaces:
        root = lay.space_dir(key)
        if rel.startswith(root + "/"):
            return key
    return None


def _frontmatter_space(text: str) -> str | None:
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---", 4)
    if end == -1:
        return None
    m = re.search(r"^space:[ \t]*['\"]?([^'\"\n#]+?)['\"]?[ \t]*(?:#.*)?$", text[4:end], re.M)
    return m.group(1) if m else None


def space_of_file(vault: Path, rel: str) -> str | None:
    """The space of the note ``rel`` as a collected marker in it would carry; works when the note is gone."""
    from scout.questions.files import in_vault

    if not in_vault(rel):
        return None
    lay = layout.for_vault(vault)
    if rel.startswith(lay["context_notes_dir"] + "/"):
        try:
            return _frontmatter_space((vault / rel).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            return None
    spaces = [s.key for s in scout_config.load_spaces(vault)] if lay.version >= 2 else []
    return _space_of(rel, lay, spaces)


def _heading_above(lines: list[str], idx: int) -> str | None:
    fenced = False
    heading: str | None = None
    for i, raw in enumerate(lines[: idx + 1]):
        if re.match(r"^ {0,3}(```|~~~)", raw):
            fenced = not fenced
            continue
        if not fenced and (m := _HEADING_RE.match(raw)) and i <= idx:
            heading = m.group(1)
    return heading or None


def _is_boundary(raw: str) -> bool:
    s = raw.strip()
    return not s or bool(_HEADING_RE.match(raw)) or bool(_BULLET_RE.match(raw)) or s.startswith("|")


def _is_hard_boundary(raw: str) -> bool:
    s = raw.strip()
    return not s or bool(_HEADING_RE.match(raw)) or s.startswith("|")


def _passage(lines: list[str], idx: int) -> str:
    """The table row, bullet or paragraph holding line ``idx`` with every marker cut out, capped."""
    raw = lines[idx]
    if raw.strip().startswith("|"):
        cells = [c.strip() for c in _MARKER_ANY_RE.sub("", raw).strip().strip("|").split("|")]
        body = " | ".join(c for c in cells if c)
    elif _BULLET_RE.match(raw):
        block = [_BULLET_RE.sub("", raw, count=1)]
        for nxt in lines[idx + 1 :]:
            if _is_boundary(nxt):
                break
            block.append(nxt)
        body = " ".join(block)
    else:
        start = idx
        # An indented continuation of a bullet takes the bullet's own line too.
        while start > 0 and not _BULLET_RE.match(lines[start]) and not _is_hard_boundary(lines[start - 1]):
            start -= 1
        end = idx + 1
        while end < len(lines) and not _is_boundary(lines[end]):
            end += 1
        body = " ".join([_BULLET_RE.sub("", lines[start], count=1), *lines[start + 1 : end]])
    return _cap(" ".join(_MARKER_ANY_RE.sub("", body).split()))


def _cap(text: str) -> str:
    if len(text) <= PASSAGE_MAX:
        return text
    cut = text[: PASSAGE_MAX - 1]
    if " " in cut and text[PASSAGE_MAX - 1] != " ":
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip() + "…"


def tag_in(text: str) -> str | None:
    m = _TAG_RE.search(text)
    return m.group(1) if m else None


def _cells(row: str) -> list[str]:
    """The cells of a table row: split at bare pipes only. ``\\|`` is a pipe in the cell, and a pipe inside a
    ``[[wikilink|alias]]`` belongs to the link (a question copied from its marker may hold one)."""
    body = row.strip().removeprefix("|")
    cells: list[str] = []
    cur: list[str] = []
    i = 0
    while i < len(body):
        if body.startswith("\\|", i):
            cur.append("|")
            i += 2
        elif m := _WIKILINK_RE.match(body, i):
            cur.append(m.group(0).replace("\\|", "|"))
            i = m.end()
        elif body[i] == "|":
            cells.append("".join(cur).strip())
            cur = []
            i += 1
        else:
            cur.append(body[i])
            i += 1
    if "".join(cur).strip():
        cells.append("".join(cur).strip())  # a row with no closing pipe
    return cells


def _digest_rows(vault: Path, lay: layout.Layout, today: date, open_questions: set[str]) -> list[Found]:
    rel = f"{lay['action_items_dir']}/action-items-{today.isoformat()}.md"
    try:
        lines = (vault / rel).read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError:
        return []
    rows: list[Found] = []
    seen = set(open_questions)
    in_section = False
    header_seen = False
    for i, raw in enumerate(lines):
        stripped = raw.strip()
        if stripped.startswith("#"):
            in_section = stripped.strip("# ").lower() == DIGEST_HEADING[4:].lower()
            header_seen = False
            continue
        if not in_section or not stripped.startswith("|"):
            continue
        cells = _cells(stripped)
        if not header_seen:
            header_seen = True  # the column names
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue
        if len(cells) < 2 or not cells[1]:
            continue
        question = cells[1]
        if _MORE_RE.match(question.lstrip("*_ ")):
            continue  # the cap line, not a question
        norm = markers.normalize(question)
        if norm in seen:
            continue
        seen.add(norm)
        item = cells[0]
        rows.append(
            Found(
                id=markers.digest_id(question),
                source="digest",
                kind="unsorted",
                reason="digest",
                question=question,
                file=rel,
                line=i + 1,
                heading=DIGEST_HEADING[4:],
                passage=_cap(item),
                space=None,
                about=tag_in(question) or tag_in(item),
                due=None,
                asked_at=None,
                asked_by=None,
            )
        )
    return rows


def _git_log_search(vault: Path, file: str, text: str) -> list[tuple[str, str]]:
    """``(author date ISO, subject)`` of each commit that changed how often ``text`` occurs in ``file``, newest first.

    The seam tests count and replace. ``[]`` when git is missing, fails or finds nothing.
    """
    try:
        done = subprocess.run(
            ["git", "-C", str(vault), "-c", "core.quotepath=off", "log", "-S" + text, "--format=%aI%x09%s", "--", file],
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode != 0:
        return []
    out: list[tuple[str, str]] = []
    for row in done.stdout.splitlines():
        when, _, subject = row.partition("\t")
        if when:
            out.append((when, subject))
    return out


class _AskedCache:
    """Who asked and when, by question id. The oldest commit that added a marker never changes, so a hit is trusted
    whatever the file holds now; a miss (not committed yet) is searched again on the next collect."""

    def __init__(self, vault: Path) -> None:
        self.vault = vault
        self.has_git = (vault / ".git").exists()
        self.entries: dict[str, dict[str, str | None]] = {}
        self.dirty = False
        try:
            raw = json.loads((vault / CACHE_REL).read_text(encoding="utf-8"))
            entries = raw.get("entries") if isinstance(raw, dict) else None
            if isinstance(entries, dict):
                # Only str or null values: anything else would reach fromisoformat as a TypeError.
                self.entries = {
                    k: v
                    for k, v in entries.items()
                    if isinstance(v, dict) and all(x is None or isinstance(x, str) for x in v.values())
                }
        except (OSError, ValueError):
            pass

    def lookup(self, qid: str, rel: str, marker_text: str) -> tuple[str | None, str | None]:
        if not self.has_git:
            return None, None
        hit = self.entries.get(qid)
        if hit:
            return hit.get("asked_at"), hit.get("asked_by")
        hits = _git_log_search(self.vault, rel, marker_text)
        if not hits:
            return None, None
        when, subject = hits[-1]  # the oldest commit that touched the marker
        m = _ASKER_RE.match(subject)
        by = m.group(1) if m else None
        self.entries[qid] = {"asked_at": when, "asked_by": by}
        self.dirty = True
        return when, by

    def save(self, keep: set[str]) -> None:
        if not self.has_git:
            return
        pruned = {k: v for k, v in self.entries.items() if k in keep}
        if not self.dirty and len(pruned) == len(self.entries):
            return
        doc = {"schema_version": 1, "entries": pruned}
        try:
            (self.vault / CACHE_REL).parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(self.vault / CACHE_REL, json.dumps(doc, indent=2, sort_keys=True) + "\n")
        except OSError:
            pass
