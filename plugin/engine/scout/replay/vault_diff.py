"""What a recorded run wrote, read from its vault's git: claims, review-queue entries, item changes, commits.

A claim is a bullet in a knowledge-base note that is new after the run and carries a verification marker or cites
a source (design §Decisions 1). The replay says only what the bullet itself shows: the run's marker if it wrote
one (``[contradicted]``, ``[unverified — not queried this run]`` …), otherwise how many distinct sources it cites.
It never infers "verified" from a missing marker or from the count: a run can write a conflict with two links and
no marker.

New means that its words are new. A bullet the run moved, rewrapped or reformatted, or whose sentences it put in
another order, is one it already had; a changed number, sign, tick, word, word order or marker makes it a new claim,
because it then says something else.

What the run wrote is given as steps, each a commit with its parent, so what somebody else committed in between is
never the run's. A :class:`Shows` decides what of it may be shown; what may not isn't counted either.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from scout.action_items.parser import ActionItem, parse_lines
from scout.changes.run_commits import HARDENED_GIT_ENV

MARKERS = ("contradicted", "unverified", "speculative", "stale", "single-source")  # the most serious first
# ``[unverified]`` or, with its reason, ``[unverified — not queried this run]``, which may hold a link. Not a link's
# text, and not another term that starts with the same word (``[stale-while-revalidate]``).
_REASON = r"(?=\]|\s*[—–:;,(]|\s+(?:-|\[|\d|(?:since|as of|per|by|via|until)\b))"
_MARKER = re.compile(
    r"(?<!\[)\[(" + "|".join(MARKERS) + r")" + _REASON + r"(?:[^\[\]]|\[\[[^\[\]]*\]\]|\[[^\[\]]*\])*\](?!\()",
    re.IGNORECASE,
)
_CLAIM_DIRS = ("projects", "people", "topics")
_SOURCE_NOTE = re.compile(r"knowledge-base/(?:[^/]+/)?sources/")
_URL = re.compile(r"https?://(?:[^\s()\]>\"'`|]|\([^\s()]*\))+", re.IGNORECASE)
_LOCAL = re.compile(
    r"(?:localhost|[\w.-]+\.(?:localhost|local|test)|0\.0\.0\.0|127\.\d+\.\d+\.\d+|\[?::1?\]?)(?::\d+)?(?:/|$)|\[",
    re.IGNORECASE,
)
_REPO_REF = re.compile(r"\b([\w.-]+/[\w.-]+)#(\d+)\b")
_TICKET = re.compile(r"\b([A-Z][A-Z0-9]+)-\d+\b")
_NOTE_LINK = re.compile(r"\[\[([^\]|#]+)")
_WIKILINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]")
_MDLINK = re.compile(r"\[([^\]]*)\]\((?:[^()]|\([^()]*\))*\)")
_STRUCK = re.compile(r"~~.*?~~")
_PARENS = re.compile(r"\s*\(([^()]*)\)")
_CITING_WORDS = frozenset({"per", "via", "and", "see", "source", "sources", "from", "cf"})
# A link's text that only names what it links to. Any other text says something, so it stays: "[not confirmed](…)".
_NAMING_WORDS = _CITING_WORDS | frozenset(
    """
    a an the pr prs issue issues ticket tickets commit comment comments review thread threads message messages dm slack
    channel linear jira github gmail email mail calendar event granola notion drive fathom doc docs document sheet
    slides page wiki note notes meeting transcript recording sync standup call link here
    """.split()
)
_REFERENCE = re.compile(r"[\w.-]+/[\w.-]+#\d+|#?\d[\d:./-]*|[A-Za-z][A-Za-z0-9]*-\d+|[a-z]", re.IGNORECASE)
# What a sentence says: its words, a number's sign, and symbols that carry meaning (✅, %, <, ?). Punctuation doesn't.
_TOKEN = re.compile(
    r"[+\-−±](?=[$€£]?\d)|\w+(?:[.,:/'’-]\w+)*|[^\w\s.,;:!()\[\]{}\"'“”‘’*`/\\|–—…·•\-\ufe0e\ufe0f]", re.IGNORECASE
)
_BULLET = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+(.*)")
_RULE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_CHECKBOX = re.compile(r"^\s*[-*]\s*\[[ xX]\]")
_HEADING = re.compile(r"^(#{2,3})\s+(.*)")
_PERSONAL_SECTION = re.compile(r"\bpersonal\b", re.IGNORECASE)
_DAILY = re.compile(r"action-items/action-items-\d{4}-\d{2}-\d{2}\.md")
TEXT_MAX = 70
NEUTRAL_SUBJECT = "vault update"  # what a commit says when its own words may not be shown

Step = tuple[str, str]  # (a commit's parent, the commit)


class Shows(Protocol):
    """What a replay may show: a file as it was at a commit, and a line of it."""

    left_out: bool  # set when something the run did isn't shown: the replay says so, and no more

    def file_ok(self, rel: str, rev: str) -> bool: ...

    def text_ok(self, text: str) -> bool: ...


class _Everything:
    """For a vault of invented data."""

    left_out = False

    def file_ok(self, rel: str, rev: str) -> bool:
        return True

    def text_ok(self, text: str) -> bool:
        return True


EVERYTHING: Shows = _Everything()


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
    full: str = ""  # the whole SHA
    paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class ItemChange:
    change: str  # new, done, moved
    priority: str
    title: str
    path: str = ""  # the list it is on


@dataclass
class _Block:
    lines: list[str] = field(default_factory=list)
    bullet: bool = False

    @property
    def text(self) -> str:
        return " ".join(line.strip() for line in self.lines)


# Reading history starts no program and contacts no remote, whatever the vault's own git config names. A missing object
# is never fetched; GIT_ALLOW_PROTOCOL covers a git too old for GIT_NO_LAZY_FETCH.
_SAFE_C = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null")
_SAFE_ENV = {
    **HARDENED_GIT_ENV,
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_ALLOW_PROTOCOL": "none",
    "GIT_TERMINAL_PROMPT": "0",
    "LC_ALL": "C",
}
_MISSING = re.compile(r"unable to read|could not read|missing|bad object|not a tree object|lazy fetch", re.I)
_INCOMPLETE = "part of the vault's git history isn't on this machine (a partial or shallow clone?)"


def _git_env() -> dict[str, str]:
    """No inherited ``GIT_*`` variable: ``GIT_DIR`` and its like point git at another repository."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | _SAFE_ENV


def _git_bytes(vault: Path, *args: str, stdin: bytes | None = None) -> bytes:
    """git's answer, whatever the owner's git config says. Never a silent empty one: that would read as "nothing"."""
    out = subprocess.run(
        ["git", "--no-optional-locks", *_SAFE_C, "-C", str(vault), *args],
        input=stdin,
        env=_git_env(),
        capture_output=True,
        check=False,
    )
    if out.returncode != 0:
        said = out.stderr.decode("utf-8", errors="replace").splitlines()
        reason = next((line for line in said if line.startswith(("fatal:", "error:"))), "")  # past git's hints
        if _MISSING.search(reason):
            raise GitError(_INCOMPLETE)
        raise GitError(f"git {args[0]} failed in the vault: {reason or out.returncode}")
    return out.stdout


def _git(vault: Path, *args: str) -> str:
    return _git_bytes(vault, *args).decode("utf-8", errors="replace")


def check_history(vault: Path) -> None:
    """Refuse a vault whose git history is another folder's: its notes would be judged by this vault's settings."""
    dot = vault / ".git"
    found = _git(vault, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir")
    try:
        top, git_dir, common = found.removesuffix("\n").split("\n")
        own = os.path.samefile(top, vault) and not dot.is_symlink()
        if own and dot.is_dir():
            own = os.path.samefile(git_dir, dot) and os.path.samefile(common, dot)
        elif own:  # a worktree of a repository, which names this folder in turn
            back = (Path(git_dir) / "gitdir").read_text(encoding="utf-8").strip()
            own = os.path.samefile(Path(git_dir) / back, dot)
    except (OSError, ValueError):
        own = False
    if not own:
        raise GitError(f"{vault} doesn't have a git history of its own, so there is nothing to replay")


def _tree(vault: Path, rev: str, *paths: str) -> dict[str, str]:
    """Each file under ``paths`` at ``rev`` and the object that holds it."""
    rows = [row.partition("\t") for row in _git(vault, "ls-tree", "-r", "-z", rev, "--", *paths).split("\0")]
    return {path: meta.split()[2] for meta, _, path in rows if path and meta.split()[1] == "blob"}


def files_at(vault: Path, rev: str, folder: str) -> list[str]:
    return list(_tree(vault, rev, folder))


def texts_at(vault: Path, rev: str, paths: Iterable[str]) -> dict[str, str]:
    """The text at ``rev`` of each of ``paths`` that was there, read in one go."""
    wanted = set(paths)
    if not wanted:
        return {}
    folders = sorted({p.split("/", 1)[0] for p in wanted})
    held = {path: sha for path, sha in _tree(vault, rev, *folders).items() if path in wanted}
    if not held:
        return {}
    out = _git_bytes(vault, "cat-file", "--batch", stdin="".join(f"{sha}\n" for sha in held.values()).encode())
    texts = {}
    at = 0
    for path in held:
        head_end = out.index(b"\n", at)
        head = out[at:head_end].split()
        if len(head) != 3:  # "<sha> missing", with no error
            raise GitError(_INCOMPLETE)
        size = int(head[2])
        texts[path] = out[head_end + 1 : head_end + 1 + size].decode("utf-8", errors="replace")
        at = head_end + 1 + size + 1
    return texts


def _changed(vault: Path, base: str, head: str, *paths: str) -> list[tuple[int, str]]:
    """(lines added, file) for every file that differs. ``diff-tree`` ignores the owner's diff settings."""
    plain = ("--no-ext-diff", "--no-textconv", "--no-renames", "-r", "-z", "--numstat")
    rows = [r.split("\t", 2) for r in _git(vault, "diff-tree", *plain, base, head, "--", *paths).split("\0")]
    return [(int(r[0]) if r[0].isdigit() else 0, r[2]) for r in rows if len(r) == 3]


def _is_claim_note(path: str) -> bool:
    parts = path.split("/")
    if len(parts) < 3 or parts[0] != "knowledge-base" or not path.endswith(".md"):
        return False
    # knowledge-base/<kind>/… (layout v1, and v2's identity notes) or knowledge-base/<space>/<kind>/… (layout v2).
    if parts[1] not in _CLAIM_DIRS and not (len(parts) > 3 and parts[2] in _CLAIM_DIRS):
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

    def named(m: re.Match[str]) -> str:
        words = [w.strip(".,;:'\"*`") for w in m.group(1).split()]
        return " " if all(w.lower() in _NAMING_WORDS or _REFERENCE.fullmatch(w) for w in words if w) else m.group(1)

    def citation_only(m: re.Match[str]) -> str:
        inner = m.group(1)
        while (less := re.sub("\ue000([^\ue000\ue001]*)\ue001", named, inner)) != inner:
            inner = less
        cites = "\ue000" in m.group(1)
        return "" if cites and set(re.findall(r"[\w?]+", inner.lower())) <= _CITING_WORDS else m.group(0)

    text = re.sub("[\ue000\ue001]", "", _PARENS.sub(citation_only, text))
    text = text.replace("**", "").replace("`", "")
    text = re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\s+", " ", text))
    return re.sub(r"^(?:[ —·]|-(?![$€£]?\d))+", "", text).rstrip(" -—·")  # a leading "-5%" keeps its sign


def _marker(text: str) -> str | None:
    """The marker the run wrote in a text, struck-out ones aside; the most serious when there are several."""
    found = {m.lower() for m in _MARKER.findall(_STRUCK.sub("", text))}
    return min(found, key=MARKERS.index) if found else None


def _said(text: str) -> frozenset[tuple[str, ...]]:
    """What a block says, one entry per sentence: its words in order, with the block's marker. An open task says what
    is still to do, so ticking it off says something new."""
    tag = _marker(text) or ("open" if re.match(r"\[ \]\s", text) else "")
    sentences = re.split(r"(?<=[.!?;])\s+", _plain(re.sub(r"^\[[ xX]\]\s+", "", text)))
    said = (tuple(_TOKEN.findall(s.lower())) for s in sentences)
    return frozenset((tag, *words) for words in said if words)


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


@dataclass(frozen=True)
class _Body:
    """A bullet a commit added to a claim note."""

    path: str
    rev: str
    text: str
    said: frozenset[tuple[str, ...]]


def claims_added(
    vault: Path, steps: Sequence[Step], *, trackers: frozenset[str] = frozenset(), shows: Shows = EVERYTHING
) -> list[Claim]:
    """Claims the steps added that are still there after the last one. ``trackers`` are ticket prefixes (``PROJ``)
    the run read."""
    before: set[tuple[str, ...]] = set()
    found: dict[tuple[str, frozenset[tuple[str, ...]]], _Body] = {}
    touched: set[str] = set()
    for parent, commit in steps:
        changed = [f for _, f in _changed(vault, parent, commit, "knowledge-base") if f.endswith(".md")]
        touched |= set(changed)
        old, new = texts_at(vault, parent, changed), texts_at(vault, commit, changed)
        before |= {said for text in old.values() for block in _blocks(text) for said in _said(block.text)}
        for path in changed:
            for text in _claim_bodies(path, new.get(path, "")):
                if (said := _said(text)) and not said <= before:
                    found.setdefault((path, said), _Body(path, commit, text, said))
    if not found:
        return []
    last = steps[-1][1]
    left = {_said(text) for path, note in texts_at(vault, last, touched).items() for text in _claim_bodies(path, note)}
    kept = [b for b in found.values() if b.said in left]
    bodies = [
        b
        for b in kept
        if shows.file_ok(b.path, b.rev)
        and shows.text_ok(b.text)
        and all(map(shows.text_ok, b.path.removesuffix(".md").split("/")))
    ]
    # A prefix also counts once the run links one of its keys somewhere: then it is a tracker, not "UTF-8".
    keys = [key for b in bodies for url in _URL.findall(b.text) if (key := _source_id(url)).startswith("key:")]
    known = set(trackers) | {key[4:].rsplit("-", 1)[0] for key in keys}
    notes = _source_notes(vault, last)
    claims: list[Claim] = []
    shown = set(bodies)
    for body in kept:
        marker = _marker(body.text)
        sources = count_sources(body.text, trackers=known, source_notes=notes)
        if marker is None and sources == 0:
            continue
        if body not in shown:
            shows.left_out = True
            continue
        claims.append(Claim(marker or "cited", _shorten(_plain(body.text)), body.path.removesuffix(".md"), sources))
    return claims


def _claim_bodies(path: str, text: str) -> list[str]:
    if not _is_claim_note(path):
        return []
    return [body for block in _blocks(text) if (body := _claim_body(block))]


def _source_notes(vault: Path, head: str) -> dict[str, frozenset[str]]:
    """The vault's source notes and the URLs each gives as its own (in its frontmatter): a link to one of these is a
    citation; to a topic, it isn't."""
    notes = {}
    # knowledge-base/sources/ on layout v1, every space's sources/ on v2.
    paths = [f for f in files_at(vault, head, "knowledge-base") if f.endswith(".md") and _SOURCE_NOTE.match(f)]
    for path, text in texts_at(vault, head, paths).items():
        front = text.split("\n---", 1)[0] if text.startswith("---") else ""
        notes[_stem(path)] = frozenset(map(_source_id, _URL.findall(front))) - {""}
    return notes


def _stem(link: str) -> str:
    return link.strip().rsplit("/", 1)[-1].removesuffix(".md")


def _source_id(url: str) -> str:
    """One name for every way to link a page: http or https, with or without a trailing slash, query or anchor, a PR
    or one of its tabs, a ticket with or without its title, a Google file open for editing or viewing. A page on the
    owner's own machine is no source, so it has no name (""). Two pages that differ only in their query count as one:
    the replay would rather show too few sources than too many."""
    page = re.split(r"[?#]", url, maxsplit=1)[0].rstrip(".,;:!?*_~…/")
    page = re.sub(r"^https?://(?:www\.)?", "", page, flags=re.IGNORECASE)
    if _LOCAL.match(page):
        return ""
    if m := re.match(r"(?:docs|drive|sheets|slides)\.google\.com/(?:\S*?/)?d/(?:e/)?([\w-]{10,})", page, re.IGNORECASE):
        return f"gdoc:{m.group(1)}"
    if m := re.match(r"https?://(?:docs|drive)\.google\.com/\S*?[?&]id=([\w-]{10,})", url, re.IGNORECASE):
        return f"gdoc:{m.group(1)}"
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
    found = {_source_id(url) for url in _URL.findall(text)} - {""}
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


QUEUE = "knowledge-base/review-queue.md"


def queue_added(vault: Path, steps: Sequence[Step], *, shows: Shows = EVERYTHING) -> list[QueueEntry]:
    """Review-queue entries the steps added that are still there after the last one, each with the marker written in
    its title or its lines, if any."""
    before: set[tuple[str, ...]] = set()
    added: set[tuple[str, ...]] = set()
    after: list[tuple[str, list[str]]] = []
    for parent, commit in steps:
        before |= {_queue_key(title) for title, _ in _queue_entries(vault, parent)}
        after = _queue_entries(vault, commit)
        added |= {_queue_key(title) for title, _ in after} - before
    mine = [(title, lines) for title, lines in after if _queue_key(title) in added]
    file_ok = not mine or shows.file_ok(QUEUE, steps[-1][1])
    ok = [(title, lines) for title, lines in mine if file_ok and all(shows.text_ok(line) for line in lines)]
    if len(ok) < len(mine):
        shows.left_out = True
    return [QueueEntry(_shorten(_plain(title)), _marker(" ".join(lines))) for title, lines in ok]


def _queue_key(title: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\w+", _MARKER.sub("", title).lower()))


def _queue_entries(vault: Path, rev: str) -> list[tuple[str, list[str]]]:
    """Each entry's title and all its lines, the title first."""
    entries: list[tuple[str, list[str]]] = []
    inside = False
    for line in _visible_lines(texts_at(vault, rev, [QUEUE]).get(QUEUE, "")):
        if line.startswith("### "):
            title = re.sub(r"^###\s+(?:\[?\d{4}-\d{2}-\d{2}\]?\s*[—–:-]?\s*)?", "", line).strip()
            entries.append((title, [title]))
            inside = True
        elif re.match(r"#{1,2} ", line):
            inside = False
        elif inside:
            entries[-1][1].append(line)
    return entries


@dataclass(frozen=True)
class _List:
    """One version of a daily list: its items by key, and the keys that may not be shown."""

    items: dict[str, ActionItem]
    hidden: frozenset[str]


def _list_at(vault: Path, rev: str, path: str, shows: Shows) -> _List:
    # Only checkbox lines are items; Today's Focus, meetings and run notes are bullets too.
    lines = [line.rstrip("\r") for line in texts_at(vault, rev, [path]).get(path, "").split("\n")]
    items = {i.short_prefix or i.title: i for i in parse_lines(lines) if _CHECKBOX.match(i.raw_line)}
    if shows is EVERYTHING:
        return _List(items, frozenset())
    file_ok = shows.file_ok(path, rev)
    return _List(items, frozenset(k for k, i in items.items() if not file_ok or not _item_ok(i, lines, shows)))


def _item_ok(item: ActionItem, lines: Sequence[str], shows: Shows) -> bool:
    """Not under a Personal heading, and nothing in the item or the lines under it is private."""
    level = 4
    for line in reversed(lines[: item.line_number - 1]):
        if (m := _HEADING.match(line)) and len(m.group(1)) < level:
            level = len(m.group(1))
            if _PERSONAL_SECTION.search(m.group(2)):
                return False
        if level == 2:
            break
    under = []
    for line in lines[item.line_number :]:
        if not line.strip() or not line[0].isspace():
            break
        under.append(line)
    return all(shows.text_ok(text) for text in (item.raw_line, *item.details, *item.notes, *under))


def _title(item: ActionItem) -> str:
    """The item's bold title, without the ``— why`` tail the list line carries."""
    return _shorten(_plain(item.title.split(" — ")[0].strip(" *")))


def item_changes(
    vault: Path, day: str, steps: Sequence[Step], *, shows: Shows = EVERYTHING
) -> tuple[list[ItemChange], int] | str:
    """What the steps did to the daily lists they touched (more than one when the run went on past midnight; the
    day's own when they touched none): (changes, carried).

    Each step is compared with the list as it found it: the same day's when there was one, else the newest one
    before it (Friday's on a Monday). An item two steps touch counts once, from its first state to its last. With a
    list missing, the answer says which one: the replay shows that, not "0 new".
    """
    touched = [{f for _, f in _changed(vault, *step, "action-items") if _DAILY.fullmatch(f)} for step in steps]
    found: dict[str, ActionItem | None] = {}  # each item a step touched, as the first one found it
    hidden: set[str] = set()
    for (parent, commit), paths in zip(steps, touched, strict=True):
        for path in sorted(paths):
            if not texts_at(vault, commit, [path]):
                continue
            earlier = [f for f in files_at(vault, parent, "action-items") if _DAILY.fullmatch(f) and f <= path]
            if not earlier:
                return "no earlier list to compare"
            before, after = _list_at(vault, parent, max(earlier), shows), _list_at(vault, commit, path, shows)
            hidden |= before.hidden | after.hidden
            for key, item in after.items.items():
                # An item the step gave a tag has a new key; its title says which one it was.
                was = item.title if key not in before.items and item.title not in after.items else key
                if was in before.hidden:
                    hidden.add(key)
                if was != key and was in found:
                    found.setdefault(key, found.pop(was))
                prev = before.items.get(was)
                if prev is None or (prev.status, prev.priority) != (item.status, item.priority):
                    found.setdefault(key, prev)
    lists = sorted(set().union(*touched)) or [f"action-items/action-items-{day}.md"]
    last = [(path, _list_at(vault, steps[-1][1], path, shows)) for path in lists if steps]
    last = [(path, left) for path, left in last if left.items or texts_at(vault, steps[-1][1], [path])]
    if not last:
        return "no list committed for the day"
    changes: list[ItemChange] = []
    carried = 0
    newest = last[-1][1].items
    items = {key: (path, item) for path, left in last for key, item in left.items.items()}
    hidden = hidden.union(*(left.hidden for _, left in last))
    for key, (path, item) in items.items():
        change = _change(item, found[key]) if key in found else ""
        carries = key in newest and item.status != "done" and change != "new"
        if key in hidden:
            shows.left_out = shows.left_out or bool(change) or carries
            continue
        if change:
            prev = found[key]
            priority = prev.priority if prev and change == "done" else ""
            changes.append(ItemChange(change, priority or item.priority, _title(item), path))
        carried += carries
    return changes, carried


def _change(item: ActionItem, prev: ActionItem | None) -> str:
    """What became of an item since ``prev``: ``new``, ``done``, ``moved`` (to another priority) or nothing."""
    if item.status == "done":
        return "" if prev and prev.status == "done" else "done"
    if prev is None:
        return "new"
    return "moved" if item.priority and prev.priority and item.priority != prev.priority else ""


def uncommitted(vault: Path) -> list[str]:
    """The notes and lists the run changed but never committed."""
    paths = ("knowledge-base", "action-items")
    rows = _git(vault, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--", *paths)
    return [row[3:] for row in rows.split("\0") if row]


def commits_between(vault: Path, base: str, head: str = "HEAD") -> list[Commit]:
    """The commits after ``base``, oldest first."""
    return [_commit(vault, sha) for sha in _git(vault, "rev-list", "--reverse", f"{base}..{head}").split()]


def commits_during(vault: Path, start: float, end: float) -> list[Commit]:
    """The commits made between two moments, oldest first. A merge isn't one of them: it wrote nothing itself, and
    compared with its parent it would bring in work from any time."""
    listed = _git(vault, "rev-list", "--no-merges", "--reverse", "--timestamp", "HEAD").split("\n")
    times = {sha: int(ts) for ts, sha in (row.split() for row in listed if row)}
    return [_commit(vault, sha) for sha, ts in times.items() if int(start) <= ts <= end]  # git keeps whole seconds


def step_of(vault: Path, sha: str) -> Step:
    """The commit with its first parent (the empty tree for a vault's first commit)."""
    parents = _git(vault, "rev-list", "--parents", "-n", "1", sha).split()[1:]
    return (parents[0] if parents else _git(vault, "hash-object", "-t", "tree", os.devnull).strip()), sha


def _commit(vault: Path, sha: str) -> Commit:
    raw = _git(vault, "show", "-s", "--no-show-signature", "--no-color", "--format=%ct%x00%s", sha)
    ts, _, subject = raw.strip("\n").partition("\0")
    changed = _changed(vault, *step_of(vault, sha))
    paths = tuple(path for _, path in changed)
    return Commit(sha[:7], subject, len(changed), sum(n for n, _ in changed), float(ts), sha, paths)


def shown_subject(commit: Commit, shows: Shows) -> str:
    """The commit's subject, or neutral words when it touches or names anything that may not be shown: a subject
    can describe a private note in words no check would catch."""
    ok = shows.text_ok(commit.subject) and all(shows.file_ok(path, commit.full) for path in commit.paths)
    return commit.subject if ok else NEUTRAL_SUBJECT
