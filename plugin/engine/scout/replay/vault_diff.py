"""What a run wrote, read from the vault's git: claims, review-queue entries, item changes, commits.

A claim is an added bullet in a knowledge-base note that carries a verification marker or cites a
source (design §Decisions 1). The replay says only what the line itself shows: the run's marker if it
wrote one (``[contradicted]``, ``[single-source]`` …), otherwise how many distinct sources the line
cites. It never infers "verified" from a missing marker: a run can write a conflict without one.
Anything else the run added is not a claim, and neither is a line the same range removed elsewhere
(a move, a split, a reflow): the run didn't learn it.

``personal/`` notes are never replayed: a replay is made to be shared.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from scout.action_items.parser import parse_lines

MARKERS = ("contradicted", "single-source", "unverified", "stale", "speculative")
_MARKER = re.compile(r"\[(" + "|".join(MARKERS) + r")\]")
_CLAIM_DIRS = ("projects", "people", "topics")
_URL = re.compile(r"https?://[^\s)\]>]+")
_REPO_REF = re.compile(r"\b[\w.-]+/[\w.-]+#\d+\b")
_TICKET = re.compile(r"\b([A-Z][A-Z0-9]+)-\d+\b")
_NOTE_LINK = re.compile(r"\[\[([^\]|#]+)")
_WIKILINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")
_MDLINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_TRAILING_PARENS = re.compile(r"\s*\([^()]*\)\.?\s*$")
TEXT_MAX = 70
_CHECKBOX = re.compile(r"^\s*[-*]\s*\[[ xX]\]")


@dataclass(frozen=True)
class Claim:
    tag: str  # the run's marker, or "cited"
    text: str
    note: str
    sources: int = 0  # distinct sources the line cites: URLs, repo#N, tracker keys, links to source notes


@dataclass(frozen=True)
class QueueEntry:
    text: str
    tag: str | None  # the marker the run wrote in the entry, if any


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    files: int
    insertions: int
    ts: float


@dataclass(frozen=True)
class ItemChange:
    change: str  # new, done, moved
    priority: str
    title: str


def _git(vault: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-c", "core.quotePath=false", "-C", str(vault), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return out.stdout if out.returncode == 0 else ""


def _diff_path(header: str) -> str:
    """The file of a ``+++ b/path`` line; git quotes some names and ends names with spaces in a tab."""
    path = header[4:].rstrip("\t")
    if path.startswith('"') and path.endswith('"'):
        path = path[1:-1]
    return path[2:] if path.startswith("b/") else ""


def _added_lines(vault: Path, base: str, head: str, *paths: str) -> list[tuple[str, int, str]]:
    """(vault-relative file, hunk number, line) for every line the range adds under ``paths``.

    A line the range also removes, in any file, was moved rather than written, and is left out.
    """
    diff = _git(vault, "diff", "--no-color", "--unified=0", "--no-renames", f"{base}..{head}", "--", *paths)
    added: list[tuple[str, int, str]] = []
    removed: set[str] = set()
    current, hunk = "", 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = _diff_path(line)
        elif line.startswith("--- "):
            continue
        elif line.startswith("@@"):
            hunk += 1
        elif line.startswith("+") and current:
            added.append((current, hunk, line[1:]))
        elif line.startswith("-"):
            removed.add(line[1:].strip())
    return [(f, h, text) for f, h, text in added if not text.strip() or text.strip() not in removed]


def _is_claim_note(path: str) -> bool:
    parts = path.split("/")
    if len(parts) < 3 or parts[0] != "knowledge-base" or parts[1] not in _CLAIM_DIRS:
        return False
    if "sources" in parts or "session-log" in parts or "log" in parts[-1].lower():
        return False
    return path.endswith(".md")


def _clean(text: str) -> str:
    text = _MARKER.sub("", text)
    text = _WIKILINK.sub(r"\1", text)
    text = _MDLINK.sub(r"\1", text)
    text = text.replace("**", "").replace("`", "")
    text = re.sub(r"\s+", " ", text).strip(" -—·")
    stripped = _TRAILING_PARENS.sub("", text)
    text = stripped if len(stripped) >= 12 else text
    return _shorten(text)


def _shorten(text: str) -> str:
    """At most TEXT_MAX characters, cut at a word boundary so no name is left half-written."""
    if len(text) <= TEXT_MAX:
        return text
    cut = text[: TEXT_MAX - 1]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,;:—-") + "…"


def _source_notes(vault: Path, head: str) -> set[str]:
    """Names of the vault's source notes: a link to one of these is a citation; to a topic, it isn't."""
    files = _git(vault, "ls-tree", "-r", "--name-only", head, "knowledge-base/sources").splitlines()
    return {f.rsplit("/", 1)[-1].removesuffix(".md") for f in files if f.endswith(".md")}


def claims_added(vault: Path, base: str, head: str = "HEAD", *, trackers: frozenset[str] = frozenset()) -> list[Claim]:
    """Claims the range adds. ``trackers`` are ticket prefixes (``PROJ``) the run is known to have read."""
    lines = [(p, line) for p, _, line in _added_lines(vault, base, head, "knowledge-base") if _is_claim_note(p)]
    # A prefix also counts once the run links one of its keys somewhere: then it is a tracker, not "UTF-8".
    known = set(trackers) | {m for _, line in lines for url in _URL.findall(line) for m in _TICKET.findall(url)}
    sources_at = _source_notes(vault, head)
    claims: list[Claim] = []
    for path, line in lines:
        stripped = line.strip()
        if not re.match(r"^(?:[-*+]|\d+\.)\s+\S", stripped):
            continue
        body = re.sub(r"^(?:[-*+]|\d+\.)\s+", "", stripped)
        if not _WIKILINK.sub("", body).strip(" ,·|-"):
            continue  # a bare link list on a front page
        marker = _MARKER.search(body)
        sources = count_sources(body, trackers=known, source_notes=sources_at)
        if marker is None and sources == 0:
            continue
        claims.append(Claim(marker.group(1) if marker else "cited", _clean(body), path[: -len(".md")], sources))
    return claims


def _same(key: str, url: str) -> bool:
    """Is ``key`` (``PROJ-1`` or ``org/repo#57``) the thing ``url`` points at?"""
    if "#" in key:
        repo, number = key.split("#", 1)
        return repo in url and re.search(rf"/{number}(?:\D|$)", url) is not None
    return key in url


def count_sources(
    text: str, *, trackers: Collection[str] = frozenset(), source_notes: Collection[str] = frozenset()
) -> int:
    """Distinct sources a line cites: URLs; ``org/repo#N``; tracker keys whose prefix is a known tracker
    (so ``UTF-8`` and ``SHA-256`` are not tickets); links to source notes. A key inside a URL counts once."""
    urls = set(_URL.findall(text))
    rest = _URL.sub(" ", text)
    keys = {k for k in _REPO_REF.findall(rest) if not any(_same(k, u) for u in urls)}
    keys |= {
        m.group(0)
        for m in _TICKET.finditer(rest)
        if m.group(1) in trackers and not any(_same(m.group(0), u) for u in urls)
    }
    notes = {
        n.strip()
        for n in _NOTE_LINK.findall(rest)
        if n.strip().startswith("sources/") or n.strip().rsplit("/", 1)[-1] in source_notes
    }
    return len(urls) + len(keys) + len(notes)


def queue_added(vault: Path, base: str, head: str = "HEAD") -> list[QueueEntry]:
    """Review-queue entries the range adds, each with the marker written in its own lines, if any."""
    entries: list[tuple[str, int, str | None]] = []
    for _, hunk, line in _added_lines(vault, base, head, "knowledge-base/review-queue.md"):
        if line.startswith("### "):
            title = re.sub(r"^###\s+(?:\[?\d{4}-\d{2}-\d{2}\]?\s*[—–:-]?\s*)?", "", line).strip()
            entries.append((_shorten(title), hunk, None))
        elif entries and entries[-1][1] == hunk and entries[-1][2] is None and (marker := _MARKER.search(line)):
            entries[-1] = (entries[-1][0], hunk, marker.group(1))
    return [QueueEntry(text, tag) for text, _, tag in entries]


def _items_at(vault: Path, rev: str, day: str) -> list | None:
    path = f"action-items/action-items-{day}.md"
    if not _git(vault, "ls-tree", "--name-only", rev, path).strip():
        return None
    # Only checkbox lines are items; Today's Focus, meetings and run notes are bullets too.
    return [i for i in parse_lines(_git(vault, "show", f"{rev}:{path}").splitlines()) if _CHECKBOX.match(i.raw_line)]


def _key(item) -> str:  # noqa: ANN001 — ActionItem
    return item.short_prefix or item.title


def _title(item) -> str:  # noqa: ANN001 — ActionItem
    """The item's bold title, without the ``— why`` tail the list line carries."""
    return _shorten(item.title.split(" — ")[0].strip(" *"))


def item_changes(vault: Path, day: str, base: str, head: str = "HEAD") -> tuple[list[ItemChange], int]:
    """Today's list after the run against the list as the run found it: (changes, carried).

    The baseline is today's file at ``base`` (an earlier run today made it), else yesterday's, so a
    later run never replays an earlier run's items as its own. With neither, nothing is reported.
    """
    today = _items_at(vault, head, day)
    if today is None:
        return [], 0
    found = _items_at(vault, base, day)
    if found is None:
        found = _items_at(vault, base, (date.fromisoformat(day) - timedelta(days=1)).isoformat())
    if found is None:
        return [], 0
    before = {_key(i): i for i in found}
    changes: list[ItemChange] = []
    carried = 0
    for item in today:
        prev = before.get(_key(item))
        if prev is None:
            if item.status != "done":
                changes.append(ItemChange("new", item.priority, _title(item)))
        elif item.status == "done" and prev.status != "done":
            changes.append(ItemChange("done", prev.priority or item.priority, _title(item)))
        elif item.status != "done" and item.priority and prev.priority and item.priority != prev.priority:
            changes.append(ItemChange("moved", item.priority, _title(item)))
            carried += 1
        elif item.status != "done":
            carried += 1
    return changes, carried


def commits_between(vault: Path, base: str, head: str = "HEAD") -> list[Commit]:
    log = _git(vault, "log", "--reverse", "--numstat", "--format=%x1e%h%x00%ct%x00%s", f"{base}..{head}")
    commits: list[Commit] = []
    for chunk in log.split("\x1e")[1:]:
        header, *rows = chunk.strip("\n").split("\n")
        parts = header.split("\x00", 2)
        if len(parts) != 3 or not parts[1].isdigit():
            continue
        sha, ct, subject = parts
        stats = [r.split("\t") for r in rows if r.count("\t") >= 2]
        insertions = sum(int(row[0]) for row in stats if row[0].isdigit())
        commits.append(Commit(sha, subject, len(stats), insertions, float(ct)))
    return commits


def commit_before(vault: Path, ts: float) -> str | None:
    """The newest commit older than ``ts``: the vault as it stood when the run began (None: no commits)."""
    sha = _git(vault, "rev-list", "-1", f"--before={int(ts)}", "HEAD").strip()
    if sha:
        return sha
    roots = _git(vault, "rev-list", "--max-parents=0", "HEAD").split()
    return roots[0] if roots else None
