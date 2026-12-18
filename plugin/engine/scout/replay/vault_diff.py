"""What a run wrote, read from the vault's git: claims, review-queue entries, item changes, commits.

A claim is an added bullet in a knowledge-base note that carries a verification marker or cites a
source (design §Decisions 1). The replay says only what the line itself shows: the run's marker if it
wrote one (``[contradicted]``, ``[single-source]`` …), otherwise how many distinct sources the line
cites. It never infers "verified" from a missing marker: a run can write a conflict without one.
Anything else the run added is not a claim.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from scout.action_items.parser import parse_lines

MARKERS = ("contradicted", "single-source", "unverified", "stale", "speculative")
_MARKER = re.compile(r"\[(" + "|".join(MARKERS) + r")\]")
_CLAIM_DIRS = ("projects", "people", "topics", "personal")
_URL = re.compile(r"https?://[^\s)\]>]+")
_KEY = re.compile(r"\b(?:[\w.-]+/[\w.-]+#\d+|[A-Z][A-Z0-9]+-\d+)\b")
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
    sources: int = 0  # distinct sources the line cites: URLs, ticket/PR keys, links to notes (not people)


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
    out = subprocess.run(["git", "-C", str(vault), *args], capture_output=True, text=True, check=False)
    return out.stdout if out.returncode == 0 else ""


def _added_lines(vault: Path, base: str, head: str, *paths: str) -> list[tuple[str, str]]:
    """(vault-relative file, added line) for every line the range adds under ``paths``."""
    diff = _git(vault, "diff", "--no-color", "--unified=0", "--no-renames", f"{base}..{head}", "--", *paths)
    out: list[tuple[str, str]] = []
    current = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("+") and not line.startswith("+++") and current:
            out.append((current, line[1:]))
    return out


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


def claims_added(vault: Path, base: str, head: str = "HEAD") -> list[Claim]:
    claims: list[Claim] = []
    for path, line in _added_lines(vault, base, head, "knowledge-base"):
        stripped = line.strip()
        if not _is_claim_note(path) or not re.match(r"^(?:[-*+]|\d+\.)\s+\S", stripped):
            continue
        body = re.sub(r"^(?:[-*+]|\d+\.)\s+", "", stripped)
        if not _WIKILINK.sub("", body).strip(" ,·|-"):
            continue  # a bare link list on a front page
        marker = _MARKER.search(body)
        sources = count_sources(body)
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


def count_sources(text: str) -> int:
    """Distinct sources a line cites. A link to a person is not a source; a ticket inside a URL counts once."""
    urls = set(_URL.findall(text))
    rest = _URL.sub(" ", text)
    keys = {k for k in _KEY.findall(rest) if not any(_same(k, u) for u in urls)}
    notes = {n.strip() for n in _NOTE_LINK.findall(rest) if not n.strip().startswith("people/")}
    return len(urls) + len(keys) + len(notes)


def queue_added(vault: Path, base: str, head: str = "HEAD") -> list[QueueEntry]:
    entries: list[tuple[str, str | None]] = []
    for _, line in _added_lines(vault, base, head, "knowledge-base/review-queue.md"):
        if line.startswith("### "):
            title = re.sub(r"^###\s+(?:\[?\d{4}-\d{2}-\d{2}\]?\s*[—–:-]?\s*)?", "", line).strip()
            entries.append((_shorten(title), None))
        elif entries and entries[-1][1] is None and (marker := _MARKER.search(line)):
            entries[-1] = (entries[-1][0], marker.group(1))
    return [QueueEntry(text, tag) for text, tag in entries]


def _items_at(vault: Path, head: str, day: str) -> list | None:
    text = subprocess.run(
        ["git", "-C", str(vault), "show", f"{head}:action-items/action-items-{day}.md"],
        capture_output=True,
        text=True,
        check=False,
    )
    if text.returncode != 0:
        return None
    # Only checkbox lines are items; Today's Focus, meetings and run notes are bullets too.
    return [i for i in parse_lines(text.stdout.splitlines()) if _CHECKBOX.match(i.raw_line)]


def _key(item) -> str:  # noqa: ANN001 — ActionItem
    return item.short_prefix or item.title


def _title(item) -> str:  # noqa: ANN001 — ActionItem
    """The item's bold title, without the ``— why`` tail the list line carries."""
    return _shorten(item.title.split(" — ")[0].strip(" *"))


def item_changes(vault: Path, day: str, head: str = "HEAD") -> tuple[list[ItemChange], int]:
    """Today's list against yesterday's, as Scout's run note counts them: (changes, carried)."""
    today = _items_at(vault, head, day)
    if today is None:
        return [], 0
    yesterday = _items_at(vault, head, (date.fromisoformat(day) - timedelta(days=1)).isoformat()) or []
    before = {_key(i): i for i in yesterday}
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
    log = _git(vault, "log", "--reverse", "--numstat", "--format=@@%h%x00%ct%x00%s", f"{base}..{head}")
    commits: list[Commit] = []
    for chunk in log.split("@@")[1:]:
        header, *rows = chunk.strip("\n").split("\n")
        sha, ct, subject = header.split("\x00", 2)
        stats = [r.split("\t") for r in rows if r.count("\t") >= 2]
        insertions = sum(int(row[0]) for row in stats if row[0].isdigit())
        commits.append(Commit(sha, subject, len(stats), insertions, float(ct)))
    return commits


def commit_before(vault: Path, ts: float) -> str:
    """The newest commit older than ``ts``: the vault as it stood when the run began."""
    sha = _git(vault, "rev-list", "-1", f"--before={int(ts)}", "HEAD").strip()
    return sha or _git(vault, "rev-list", "--max-parents=0", "HEAD").strip().splitlines()[0]
