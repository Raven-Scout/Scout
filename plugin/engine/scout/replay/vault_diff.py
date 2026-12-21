"""What a recorded run wrote, read from its vault's git: claims, review-queue entries, item changes, commits.

A claim is a bullet in a knowledge-base note that is new after the run and carries a verification marker or cites
a source (design §Decisions 1). The replay says only what the bullet itself shows: the run's marker if it wrote
one (``[contradicted]``, ``[unverified — not queried this run]`` …), otherwise how many distinct sources it cites.
It never infers "verified" from a missing marker or from the count: a run can write a conflict with two links and
no marker.

New means that its words are new. A bullet the run moved, rewrapped, reformatted or put in another order is one it
already had; a changed number, word or marker makes it a new claim, because it then says something else.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from scout.action_items.parser import ActionItem, parse_lines

MARKERS = ("contradicted", "unverified", "speculative", "stale", "single-source")  # the most serious first
# ``[unverified]`` or, with its reason, ``[unverified — not queried this run]``, which may hold a link. Not a link's
# text, and not another term that starts with the same word (``[stale-while-revalidate]``).
_REASON = r"(?=\]|\s*[—–:;,(]|\s+(?:-|\[|\d|(?:since|as of|per|by|via|until)\b))"
_MARKER = re.compile(
    r"(?<!\[)\[(" + "|".join(MARKERS) + r")" + _REASON + r"(?:[^\[\]]|\[\[[^\[\]]*\]\]|\[[^\[\]]*\])*\](?!\()",
    re.IGNORECASE,
)
_CLAIM_DIRS = ("projects", "people", "topics")
_URL = re.compile(r"https?://(?:[^\s()\]>\"'`|]|\([^\s()]*\))+", re.IGNORECASE)
_REPO_REF = re.compile(r"\b([\w.-]+/[\w.-]+)#(\d+)\b")
_TICKET = re.compile(r"\b([A-Z][A-Z0-9]+)-\d+\b")
_NOTE_LINK = re.compile(r"\[\[([^\]|#]+)")
_WIKILINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")
_MDLINK = re.compile(r"\[([^\]]*)\]\((?:[^()]|\([^()]*\))*\)")
_STRUCK = re.compile(r"~~.*?~~")
_PARENS = re.compile(r"\s*\(([^()]*)\)")
_CITING_WORDS = frozenset({"per", "via", "and", "see", "source", "sources", "from", "cf"})
_BULLET = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+(.*)")
_RULE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_CHECKBOX = re.compile(r"^\s*[-*]\s*\[[ xX]\]")
TEXT_MAX = 70


class GitError(LookupError):
    """git couldn't answer, so the replay can't tell what the run did."""


@dataclass(frozen=True)
class Claim:
    tag: str  # the run's marker, or "cited"
    text: str
    note: str
    sources: int = 0  # distinct sources the bullet cites: URLs, repo#N, tracker keys, links to source notes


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


@dataclass
class _Block:
    lines: list[str] = field(default_factory=list)
    bullet: bool = False

    @property
    def text(self) -> str:
        return " ".join(line.strip() for line in self.lines)


def _git(vault: Path, *args: str) -> str:
    """git's answer, whatever the owner's git config says. Never a silent empty one: that would read as "nothing"."""
    out = subprocess.run(["git", "--no-optional-locks", "-C", str(vault), *args], capture_output=True, check=False)
    if out.returncode != 0:
        reason = out.stderr.decode("utf-8", errors="replace").strip().split("\n")[0]
        raise GitError(f"git {args[0]} failed in the vault: {reason or out.returncode}")
    return out.stdout.decode("utf-8", errors="replace")


def _files(vault: Path, rev: str, folder: str) -> list[str]:
    return [f for f in _git(vault, "ls-tree", "-r", "-z", "--name-only", rev, "--", folder).split("\0") if f]


def _changed(vault: Path, base: str, head: str, *paths: str) -> list[tuple[int, str]]:
    """(lines added, file) for every file that differs. ``diff-tree`` ignores the owner's diff settings."""
    plain = ("--no-ext-diff", "--no-textconv", "--no-renames", "-r", "-z", "--numstat")
    rows = [r.split("\t", 2) for r in _git(vault, "diff-tree", *plain, base, head, "--", *paths).split("\0")]
    return [(int(r[0]) if r[0].isdigit() else 0, r[2]) for r in rows if len(r) == 3]


def _text_at(vault: Path, rev: str, path: str) -> str:
    """The file at ``rev``, or nothing when it wasn't there."""
    if path not in _files(vault, rev, path):
        return ""
    return _git(vault, "cat-file", "blob", f"{rev}:{path}")


def _is_claim_note(path: str) -> bool:
    parts = path.split("/")
    if len(parts) < 3 or parts[0] != "knowledge-base" or parts[1] not in _CLAIM_DIRS or not path.endswith(".md"):
        return False
    if "sources" in parts or "session-log" in parts:
        return False
    return "log" not in re.split(r"[\W_]+", parts[-1].lower())


def _visible_lines(text: str) -> list[str]:
    """The note's lines as a reader sees them: no frontmatter, code block or comment. A line that is left out
    becomes a blank one."""
    lines = [line.rstrip("\r") for line in text.split("\n")]
    if lines[0] == "---" and "---" in lines[1:]:
        lines = lines[lines.index("---", 1) + 1 :]
    kept: list[str] = []
    fence = ""
    for line in lines:
        mark = _FENCE.match(line)
        if fence:
            if mark and mark.group(1).startswith(fence):
                fence = ""
            kept.append("")
        elif mark:
            fence = mark.group(1)
            kept.append("")
        else:
            kept.append(line)
    return re.sub(r"<!--.*?(?:-->|\Z)", "", "\n".join(kept), flags=re.DOTALL).split("\n")


def _blocks(text: str) -> list[_Block]:
    """The note's bullets and paragraphs, each with its wrapped lines joined."""
    blocks: list[_Block] = []
    current: _Block | None = None
    for line in _visible_lines(text):
        if not line.strip() or line.lstrip().startswith(("#", "|", ">")) or _RULE.match(line):
            current = None
        elif m := _BULLET.match(line):
            current = _Block([m.group(1)], bullet=True)
            blocks.append(current)
        elif current is None:
            current = _Block([line])
            blocks.append(current)
        else:
            current.lines.append(line)
    return blocks


def _plain(text: str) -> str:
    """The words of a line, without its markup, marker, struck-out text, bare URLs, and the parentheses that only
    hold citations. Parentheses that say anything more (``(not confirmed, see [x](…))``) stay."""
    text = _STRUCK.sub("", _MARKER.sub("", text))
    # Citations sit between two private-use characters while the parentheses are read.
    text = _WIKILINK.sub("\ue000\\1\ue001", _MDLINK.sub("\ue000\\1\ue001", text))
    text = _URL.sub("\ue000\ue001", text)
    text = _REPO_REF.sub("\ue000\\g<0>\ue001", text)
    text = _TICKET.sub("\ue000\\g<0>\ue001", text)

    def citation_only(m: re.Match[str]) -> str:
        inner = m.group(1)
        while (less := re.sub("\ue000[^\ue000\ue001]*\ue001", " ", inner)) != inner:
            inner = less
        cites = "\ue000" in m.group(1)
        return "" if cites and set(re.findall(r"\w+", inner.lower())) <= _CITING_WORDS else m.group(0)

    text = re.sub("[\ue000\ue001]", "", _PARENS.sub(citation_only, text))
    text = text.replace("**", "").replace("`", "")
    return re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\s+", " ", text)).strip(" -—·")


def _marker(text: str) -> str | None:
    """The marker the run wrote in a text, struck-out ones aside; the most serious when there are several."""
    found = {m.lower() for m in _MARKER.findall(_STRUCK.sub("", text))}
    return min(found, key=MARKERS.index) if found else None


def _said(text: str) -> set[tuple[str, ...]]:
    """What a block says, one entry per sentence: its words in any order, with the block's marker."""
    tag = _marker(text) or ""
    sentences = re.split(r"(?<=[.!?;])\s+", _plain(text))
    bags = (tuple(sorted(re.findall(r"\w+(?:[.,:/-]\w+)*", s.lower()))) for s in sentences)
    return {(tag, *bag) for bag in bags if bag}


def _shorten(text: str) -> str:
    """At most TEXT_MAX characters, cut at a word boundary so no name is left half-written."""
    if len(text) <= TEXT_MAX:
        return text
    cut = text[: TEXT_MAX - 1]
    if " " in cut:
        cut = cut[: cut.rindex(" ")]
    return cut.rstrip(" ,;:—-") + "…"


def _claim_body(block: _Block) -> str | None:
    """The bullet's text when it states something: not an open task, a struck-out line or a bare link list."""
    if not block.bullet:
        return None
    body = block.text
    if re.match(r"\[ \]\s", body):
        return None
    body = _STRUCK.sub("", re.sub(r"^\[[xX]\]\s+", "", body))
    return body if re.search(r"\w", _URL.sub("", _WIKILINK.sub("", _MARKER.sub("", body)))) else None


def claims_added(vault: Path, base: str, head: str = "HEAD", *, trackers: frozenset[str] = frozenset()) -> list[Claim]:
    """Claims that are new between two commits. ``trackers`` are ticket prefixes (``PROJ``) the run read."""
    changed = [f for _, f in _changed(vault, base, head, "knowledge-base") if f.endswith(".md")]
    before = {said for f in changed for block in _blocks(_text_at(vault, base, f)) for said in _said(block.text)}
    bodies = [
        (path, body)
        for path in changed
        if _is_claim_note(path)
        for block in _blocks(_text_at(vault, head, path))
        if (body := _claim_body(block)) and (said := _said(body)) and not said <= before
    ]
    # A prefix also counts once the run links one of its keys somewhere: then it is a tracker, not "UTF-8".
    keys = [key for _, body in bodies for url in _URL.findall(body) if (key := _source_id(url)).startswith("key:")]
    known = set(trackers) | {key[4:].rsplit("-", 1)[0] for key in keys}
    notes = _source_notes(vault, head)
    claims: list[Claim] = []
    for path, body in bodies:
        marker = _marker(body)
        sources = count_sources(body, trackers=known, source_notes=notes)
        if marker is None and sources == 0:
            continue
        claims.append(Claim(marker or "cited", _shorten(_plain(body)), path.removesuffix(".md"), sources))
    return claims


def _source_notes(vault: Path, head: str) -> dict[str, frozenset[str]]:
    """The vault's source notes and the URLs each gives as its own (in its frontmatter): a link to one of these is a
    citation; to a topic, it isn't."""
    notes = {}
    for path in _files(vault, head, "knowledge-base/sources"):
        if path.endswith(".md"):
            text = _git(vault, "cat-file", "blob", f"{head}:{path}")
            front = text.split("\n---", 1)[0] if text.startswith("---") else ""
            notes[_stem(path)] = frozenset(map(_source_id, _URL.findall(front)))
    return notes


def _stem(link: str) -> str:
    return link.strip().rsplit("/", 1)[-1].removesuffix(".md")


def _source_id(url: str) -> str:
    """One name for every way to link a page: http or https, with or without a trailing slash, query or anchor, a PR
    or one of its tabs, a ticket with or without its title. Two pages that differ only in their query count as one:
    the replay would rather show too few sources than too many."""
    page = re.split(r"[?#]", url, maxsplit=1)[0].rstrip(".,;:!?*_~…/")
    page = re.sub(r"^https?://(?:www\.)?", "", page, flags=re.IGNORECASE)
    if m := re.match(r"github\.com/([\w.-]+/[\w.-]+)/(?:pull|issues)/(\d+)(?:/|$)", page, re.IGNORECASE):
        return f"gh:{m.group(1).lower()}#{m.group(2)}"
    if m := re.search(r"/(?:issue|browse)/([A-Za-z][A-Za-z0-9]*-\d+)(?:/|$)", page):
        return f"key:{m.group(1).upper()}"
    host, _, path = page.partition("/")
    return f"url:{host.lower()}/{path}"


def count_sources(
    text: str,
    *,
    trackers: Collection[str] = frozenset(),
    source_notes: Mapping[str, Collection[str]] | None = None,
) -> int:
    """Distinct sources a line cites: URLs; ``org/repo#N``; tracker keys whose prefix is a known tracker (so
    ``UTF-8`` and ``SHA-256`` are not tickets); links to source notes. However it is written, one source counts
    once, and so do a source note and the page it is about."""
    known = source_notes or {}
    found = {_source_id(url) for url in _URL.findall(text)}
    rest = _URL.sub(" ", text)
    found |= {f"gh:{repo.lower()}#{number}" for repo, number in _REPO_REF.findall(rest)}
    linked = " ".join(found)
    for m in _TICKET.finditer(rest):
        if m.group(1) in trackers and not re.search(rf"url:\S*\b{re.escape(m.group(0))}\b", linked, re.IGNORECASE):
            found.add(f"key:{m.group(0)}")
    notes = {_stem(n) for n in _NOTE_LINK.findall(rest) if "sources" in n.split("/")[:2] or _stem(n) in known}
    for note in notes:
        found -= set(known.get(note, ()))
    return len(found) + len(notes)


def queue_added(vault: Path, base: str, head: str = "HEAD") -> list[QueueEntry]:
    """Review-queue entries that are new, each with the marker written in its title or its lines, if any."""
    before = {_queue_key(title) for title, _ in _queue_entries(vault, base)}
    return [
        QueueEntry(_shorten(_plain(title)), tag)
        for title, tag in _queue_entries(vault, head)
        if _queue_key(title) not in before
    ]


def _queue_key(title: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\w+", _MARKER.sub("", title).lower()))


def _queue_entries(vault: Path, rev: str) -> list[tuple[str, str | None]]:
    entries: list[tuple[str, list[str]]] = []
    inside = False
    for line in _visible_lines(_text_at(vault, rev, "knowledge-base/review-queue.md")):
        if line.startswith("### "):
            title = re.sub(r"^###\s+(?:\[?\d{4}-\d{2}-\d{2}\]?\s*[—–:-]?\s*)?", "", line).strip()
            entries.append((title, [title]))
            inside = True
        elif re.match(r"#{1,2} ", line):
            inside = False
        elif inside:
            entries[-1][1].append(line)
    return [(title, _marker(" ".join(lines))) for title, lines in entries]


def _items_at(vault: Path, rev: str, path: str) -> dict[str, ActionItem]:
    # Only checkbox lines are items; Today's Focus, meetings and run notes are bullets too.
    lines = [line.rstrip("\r") for line in _text_at(vault, rev, path).split("\n")]
    return {i.short_prefix or i.title: i for i in parse_lines(lines) if _CHECKBOX.match(i.raw_line)}


def _title(item: ActionItem) -> str:
    """The item's bold title, without the ``— why`` tail the list line carries."""
    return _shorten(_plain(item.title.split(" — ")[0].strip(" *")))


def item_changes(vault: Path, day: str, base: str, head: str = "HEAD") -> tuple[list[ItemChange], int] | str:
    """The day's list after the run against the list as the run found it: (changes, carried).

    The list it found is the newest one at ``base``: today's when an earlier run made it, else the last day that has
    one (Friday's on a Monday). With a list missing, the answer says which one: the replay shows that, not "0 new".
    """
    today = f"action-items/action-items-{day}.md"
    dated = [f for f in _files(vault, base, "action-items") if re.fullmatch(r"action-items/action-items-[\d-]+\.md", f)]
    earlier = [f for f in dated if f <= today]
    if today not in _files(vault, head, today):
        return "no list committed for the day"
    if not earlier:
        return "no earlier list to compare"
    before = _items_at(vault, base, max(earlier))
    changes: list[ItemChange] = []
    carried = 0
    for key, item in _items_at(vault, head, today).items():
        prev = before.get(key)
        done = item.status == "done"
        if prev is None:
            if not done:
                changes.append(ItemChange("new", item.priority, _title(item)))
            continue
        if done and prev.status != "done":
            changes.append(ItemChange("done", prev.priority or item.priority, _title(item)))
        elif not done and item.priority and prev.priority and item.priority != prev.priority:
            changes.append(ItemChange("moved", item.priority, _title(item)))
        carried += not done
    return changes, carried


def uncommitted(vault: Path) -> list[str]:
    """The notes and lists the run changed but never committed."""
    paths = ("knowledge-base", "action-items")
    rows = _git(vault, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--", *paths)
    return [row[3:] for row in rows.split("\0") if row]


def commits_between(vault: Path, base: str, head: str = "HEAD") -> list[Commit]:
    """The commits after ``base``, oldest first."""
    commits: list[Commit] = []
    for sha in _git(vault, "rev-list", "--reverse", f"{base}..{head}").split():
        raw = _git(vault, "show", "-s", "--no-show-signature", "--no-color", "--format=%ct%x00%s", sha)
        ts, _, subject = raw.strip("\n").partition("\0")
        changed = _changed(vault, f"{sha}^1", sha)
        commits.append(Commit(sha[:7], subject, len(changed), sum(n for n, _ in changed), float(ts)))
    return commits
