"""``scoutctl query``: the read interface other agents use to ask Scout (``scoutctl mcp serve`` serves it over MCP).

Codex, Gemini CLI, Antigravity, Claude Code outside the plugin, or any other agent on the owner's
computer calls ``scoutctl query <verb> --as <agent>`` and gets one JSON document back. It adds no new
way to see a note: every verb runs over the labelled reads in :mod:`scout.kb.read`, as a reader the
agent's name decides, and every call lands in the audit log (``.scout-logs/kb-reads.jsonl``) with
the agent's name.

Which notes an agent sees (:func:`reader_for`):

- An agent listed under ``scout-config.yaml → privacy.delegates.<agent>`` reads as ``delegate:<agent>``:
  exactly what that delegate may see (private notes only with ``include_private: true``; never a
  local-only, shared-in or phone-inbox note).
- Any other agent reads as ``elsewhere``, the owner outside the vault: no private, local-only or
  shared-in note. That is what the scout-ask skill sees from another repository today.
- The ambient reader (``SCOUT_READER``, or ``autonomous`` in a scheduled run) can only be narrowed,
  as with every ``scoutctl kb`` read: an adapter that sets ``SCOUT_READER=delegate:codex`` in Codex's
  environment pins it there, and ``--as`` can't name another agent or widen it.

``--as`` alone is the agent's own word: an agent on the same account could still run ``scoutctl kb``
as the owner. The enforced boundary is the ambient reader an adapter sets, or a delegate checkout.

A delegate reads what its mirror would hold, never the working tree (:mod:`scout.delegate_view`): the
vault's ``HEAD``, without the lines that name a note hidden from it and without the frontmatter keys no
delegate is served. ``changes`` shows it only the notes in that view, under a generic subject and no author.
The owner's own agent (``profile: owner``, trusted) reads the vault live, as every other reader does.

Every verb prints the same envelope (:func:`envelope`), versioned by :data:`SCHEMA_VERSION`. Exit
codes: 0 found, 1 nothing found, 2 a bad call, 3 refused (the agent can't read as asked, or a note
it can't see).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from scout import layout
from scout.kb.delta import DELEGATE_SUBJECT as DELTA_DELEGATE_SUBJECT
from scout.kb.frontmatter import frontmatter_block
from scout.kb.privacy import Label, Policy, load_frontmatter_yaml, load_policy
from scout.kb.reader import ELSEWHERE_READER, delegate_id, is_delegate_id, resolve_reader

if TYPE_CHECKING:
    from scout.kb.listing import Listing, ListingCache

SCHEMA_VERSION = 1

# The agents Scout knows by name. Any other id that is a valid delegate id works the same way.
KNOWN_AGENTS = ("claude-code", "codex", "gemini", "antigravity")
AGENT_ENV = "SCOUT_AGENT"

VERBS = ("info", "search", "get", "related", "changes", "list", "links")

# Where `query search` looks, by --in. "kb" is the default: the KB's notes, not drafts or raw files. The per-space
# kinds (projects, topics, sources, meetings) are written for layout v2 (every space's folder of that kind) and
# resolved for the vault's own layout by _scope_globs.
SCOPES: dict[str, tuple[str, ...]] = {
    "kb": ("knowledge-base/**/*.md",),
    "projects": (layout.SPACE_PATHS["projects"].format(space="*") + "/**/*.md",),
    "people": ("knowledge-base/people/**/*.md", layout.SPACE_PATHS["people"].format(space="*") + "/**/*.md"),
    "topics": (layout.SPACE_PATHS["topics"].format(space="*") + "/**/*.md",),
    "sources": (layout.SPACE_PATHS["sources"].format(space="*") + "/**/*.md",),
    "meetings": (layout.SPACE_PATHS["meetings"].format(space="*") + "/**/*.md",),
    "action-items": ("action-items/**/*.md",),
    "all": ("**/*.md",),
}
_SPACE_SCOPES = ("projects", "topics", "sources", "meetings")
# A hit in a canonical folder outranks the same hit in a log or an archive. A folder kind counts whether it sits
# right under knowledge-base/ (layout v1, or the identity notes) or in a space (layout v2).
_KIND_WEIGHT = {"projects": 3.0, "people": 2.0, "topics": 2.0, "organizations": 2.0, "sources": 1.0}
_ENTITIES_PREFIX = layout.V2["entities_dir"] + "/"
_DEMOTED = (
    "/archive/",
    "/archived/",
    layout.V1["session_log_dir"] + "/",
    layout.V2["session_log_dir"] + "/",
    layout.V2["kb_index"],
)
# The dated daily lists (``action-items/action-items-YYYY-MM-DD.md``, a thousand and more of
# them) repeat the same task day after day: outside ``--in action-items`` they rank below a note.
_DAILY_LISTS = "action-items/"

MAX_TERMS = 8
# The word index weighs each word by how rare it is, so a whole question can go in: its small words cost nothing.
MAX_INDEX_TERMS = 24
MAX_LIMIT = 50
SNIPPETS_PER_HIT = 3
SNIPPET_WIDTH = 240
DEFAULT_MAX_BYTES = 60_000
MAX_HOPS = 3
MAX_CHANGES = 200
# The most commits one `changes` call walks, whatever ``since`` says: commits that touch no note the reader
# sees don't count toward ``limit``, so without a cap a wide window could run on for minutes.
MAX_EXAMINED = 2000
MAX_LIST = 500
MAX_LINKS = 200
# The subject a delegate is shown for every commit (#1039 H7): a vault commit's subject never reaches its mirror,
# and may name a hidden note, a proposal or an outcome. One word with `kb delta`'s.
DELEGATE_SUBJECT = DELTA_DELEGATE_SUBJECT
_FRESHNESS_KEYS = ("last_updated", "last_verified", "verified_against")


class QueryError(Exception):
    """A call that can't go on: ``code`` is the exit code (2 a bad call, 3 refused), ``kind`` a stable word."""

    def __init__(self, kind: str, message: str, code: int) -> None:
        super().__init__(message)
        self.kind = kind
        self.code = code


@dataclass
class QueryResult:
    """One verb's answer: the ``results`` (and any extra top-level keys), the labels it returned for
    the audit log, and the exit code."""

    results: Any
    extra: dict[str, Any] = field(default_factory=dict)
    labels: list[Mapping[str, Any]] = field(default_factory=list)
    denied: int = 0
    code: int = 0


# ----- who is asking --------------------------------------------------------------------


def agent_id(flag: str | None, env: Mapping[str, str]) -> str:
    """The calling agent's id: ``--as``, else ``SCOUT_AGENT``. ``QueryError`` (2) when neither is a valid id.

    An id is a delegate id (lower-case letters, digits and hyphens, at most 40), so the same name
    can be listed under ``privacy.delegates``.
    """
    raw = flag if flag is not None else env.get(AGENT_ENV)
    if raw is None or not raw.strip():
        raise QueryError(
            "agent_required",
            f"name the calling agent with --as <agent> or {AGENT_ENV} (e.g. {', '.join(KNOWN_AGENTS)})",
            2,
        )
    value = raw.strip()
    if not value.isascii() or not is_delegate_id(value.lower()):
        raise QueryError(
            "bad_agent",
            f"{value!r} isn't an agent id: lower-case letters, digits and hyphens, at most 40 characters",
            2,
        )
    return value.lower()


def reader_for(agent: str, vault: Path, env: Mapping[str, str], *, known_delegate: bool = False) -> str:
    """The reader ``agent``'s query runs as (module docstring). ``QueryError`` (3) when the ambient
    reader can't be narrowed to it.

    An agent the live policy doesn't list reads as ``elsewhere`` only when nothing says it is or was a delegate:
    the live config loads whole, no committed version of it ever listed the agent and the one at ``HEAD`` loads
    whole (:func:`scout.delegate_view.held_as_delegate`), and the caller doesn't know it as one
    (``known_delegate``: the server holds its inbox clone). Else it is refused (``view_unavailable``), as its view
    would be: ``elsewhere`` reads the working tree, which no delegate may, and removing a delegate never widens
    what its token reads.
    """
    import typer

    from scout.delegate_view import held_as_delegate

    base = resolve_reader(None, env)
    if delegate_id(base) == agent:  # an adapter pinned this agent already
        return base
    live = load_policy(vault)
    listed = live.delegate(f"delegate:{agent}") is not None
    unreadable = "privacy-overlay-unreadable" in live.warnings  # it can't say who isn't a delegate
    if not listed and (known_delegate or unreadable or held_as_delegate(vault, agent)):
        raise QueryError(
            "view_unavailable",
            f"Scout can't show {agent} the vault as its mirror would: the live scout-config.yaml doesn't list it "
            "as a delegate (or can't be read), but its committed history or this server says it is (or was) one",
            3,
        )
    wanted = f"delegate:{agent}" if listed else ELSEWHERE_READER
    try:
        return resolve_reader(wanted, env)
    except typer.BadParameter as e:
        raise QueryError(
            "reader_refused",
            f"this environment reads as {base}, and {agent} may not read as {wanted} from it",
            3,
        ) from e


def view_of(reader: str, vault: Path) -> dict[str, Any]:
    """What a reader's view is, in words an agent can act on: one :func:`reader_for` can give."""
    if reader == ELSEWHERE_READER:
        return {"kind": "elsewhere", "includes_private": False}
    rule = load_policy(vault).delegate(reader)
    if rule is None:  # a pinned delegate the policy doesn't list sees nothing
        return {"kind": "none", "includes_private": False}
    view: dict[str, Any] = {"kind": "delegate", "includes_private": rule.sees_private}
    if rule.owner:  # the owner's own agent: private notes and local_only_add paths too (privacy.visible_to)
        view["profile"] = "owner"
    elif rule.owner_untrusted:  # the config says owner, but the owner hasn't granted it: a plain delegate
        view["warning"] = untrusted_warning(rule.id)
    return view


def untrusted_warning(delegate: str) -> str:
    """What to tell the owner when the config gives ``delegate`` ``profile: owner`` but the owner store doesn't."""
    return f"profile: owner in config, but not trusted: run `scoutctl delegate trust {delegate}`"


def envelope(
    command: str,
    agent: str | None,
    reader: str | None,
    result: QueryResult | None = None,
    error: QueryError | None = None,
) -> dict[str, Any]:
    """The one JSON shape every verb prints."""
    out: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "command": command, "agent": agent, "reader": reader}
    if error is not None:
        out["ok"] = False
        out["error"] = {"kind": error.kind, "message": str(error)}
        return out
    assert result is not None
    out["ok"] = result.code == 0
    out.update(result.extra)
    out["results"] = result.results
    return out


# ----- note helpers ---------------------------------------------------------------------


def _split(text: str) -> tuple[dict[str, Any], str]:
    """``(frontmatter, body)``. A missing, unclosed or unparseable block counts as none: the body is the whole text."""
    lines = text.removeprefix("\ufeff").splitlines(keepends=True)
    block = frontmatter_block([line.rstrip("\r\n") for line in lines])
    if block is None:
        return {}, text
    try:
        data = load_frontmatter_yaml("\n".join(block))
    except yaml.YAMLError:
        return {}, text
    if data is not None and not isinstance(data, dict):
        return {}, text
    return data or {}, "".join(lines[len(block) + 2 :]).lstrip("\n")


def _scalar(value: Any) -> Any:
    """A YAML value as JSON: dates become ISO strings."""
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, list):
        return [_scalar(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _scalar(v) for k, v in value.items()}
    return value


def _freshness(fm: Mapping[str, Any]) -> dict[str, Any]:
    return {k: _scalar(fm.get(k)) for k in _FRESHNESS_KEYS}


_HEADING = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)


def _title(fm: Mapping[str, Any], body: str, rel: str) -> str:
    """The note's ``title:``, else its first heading, else its ``name:``, else its file name."""
    if isinstance(fm.get("title"), str) and fm["title"].strip():
        return str(fm["title"]).strip()
    m = _HEADING.search(body)
    if m:
        return m.group(1)
    if isinstance(fm.get("name"), str) and fm["name"].strip():
        return str(fm["name"]).strip()
    return Path(rel).stem


def _body_start(text: str) -> int:
    """The 1-based line the body starts on: 1 for a note with no frontmatter."""
    lines = text.removeprefix("\ufeff").splitlines()
    block = frontmatter_block(lines)
    return 1 if block is None else len(block) + 3


def _note_row(rel: str, label: Label, text: str) -> dict[str, Any]:
    fm, body = _split(text)
    return {
        "path": rel,
        "title": _title(fm, body, rel),
        "type": _scalar(fm.get("type")),
        "status": _scalar(fm.get("status")),
        "private": label.visibility == "private",
        "freshness": _freshness(fm),
    }


def _read_text(vault: Path, reader: str, rel: str) -> tuple[Label, str]:
    from scout.kb.read import Denied, UsageError, read_file

    try:
        label, data = read_file(vault, reader, rel)
    except Denied as e:
        raise QueryError("denied", "Scout can't share that note with this agent", 3) from e
    except UsageError as e:
        raise QueryError("bad_path", str(e), 2) from e
    return label, data.decode("utf-8", errors="replace")


def committed_text(vault: Path, reader: str, rel: str) -> str:
    """The note a proposed edit to ``rel`` is checked against. For a delegate reading through its view: the note
    as committed at the view's ``HEAD``, whole, and refused like a read (``denied``) unless the view holds it, so
    nothing the owner hasn't committed changes the answer. For any other reader: the vault's note."""
    import subprocess

    from scout.delegate_view import ViewError, view_for

    try:
        view = view_for(vault, reader)
    except ViewError as e:
        raise _unavailable(e) from e
    if view is None:
        return _read_text(vault, reader, rel)[1]
    label, _shown = _read_text(view.root, reader, rel)
    proc = subprocess.run(
        ["git", "-C", str(vault), "cat-file", "blob", f"{view.head}:{label.path}"], capture_output=True, check=False
    )
    if proc.returncode != 0:
        raise QueryError("denied", "Scout can't share that note with this agent", 3)
    return proc.stdout.decode("utf-8", errors="replace")


def _unavailable(e: Exception) -> QueryError:
    return QueryError("view_unavailable", f"Scout can't show this agent the vault as its mirror would: {e}", 3)


def _served(vault: Path, reader: str) -> Path:
    """The folder ``reader``'s reads of ``vault`` run over: a delegate's view (what its mirror would hold,
    :mod:`scout.delegate_view`), else ``vault``. ``QueryError`` (3) when the view can't be built."""
    from scout.delegate_view import ViewError, root_for

    try:
        return root_for(vault, reader)
    except ViewError as e:
        raise _unavailable(e) from e


# ----- the verbs ------------------------------------------------------------------------


def info(vault: Path, reader: str, agent: str) -> QueryResult:
    """Who is asking, what its view is, and how many notes it can see per top-level folder."""
    from scout import __version__
    from scout.kb.read import visible_files

    counts: dict[str, int] = {}
    for rel, _label in visible_files(_served(vault, reader), reader, ("**/*.md",)):
        parts = rel.split("/")
        top = "/".join(parts[:2]) if parts[0] == "knowledge-base" and len(parts) > 2 else parts[0]
        counts[top] = counts.get(top, 0) + 1
    return QueryResult(
        results={
            "view": view_of(reader, vault),
            "notes_visible": dict(sorted(counts.items())),
            "verbs": list(VERBS),
            "search_scopes": list(SCOPES),
        },
        extra={"engine_version": __version__, "vault": str(vault)},
    )


def _terms(text: str, most: int = MAX_TERMS) -> list[str]:
    words = [w.lower() for w in re.findall(r"[^\W_]+(?:[-'][^\W_]+)*", text)]
    long = [w for w in words if len(w) >= 2] or words
    return list(dict.fromkeys(long))[:most]


def _folder_weight(rel: str) -> float:
    if any(d in rel for d in _DEMOTED) or rel.startswith(_DAILY_LISTS):
        return -2.0
    if rel.startswith(_ENTITIES_PREFIX):
        return 2.0
    parts = rel.split("/")
    if parts[0] != layout.V2["knowledge_base"]:
        return 0.0
    # knowledge-base/<kind>/… or knowledge-base/<space>/<kind>/…
    return next((_KIND_WEIGHT[p] for p in parts[1:3] if p in _KIND_WEIGHT), 0.0)


def _scope_globs(vault: Path, scope: str) -> tuple[str, ...]:
    """``SCOPES[scope]`` for the layout ``vault`` has on disk (a v1 vault keeps one folder per kind, no spaces)."""
    if scope in _SPACE_SCOPES and layout.for_vault(vault).version == 1:
        return (layout.V1_SPACE_PATHS[scope] + "/**/*.md",)
    return SCOPES[scope]


def _folder_share(rel: str) -> float:
    """What a note's folder multiplies its score by, from the word index: up to 1.3, and 0.6 for a daily list, a log
    or an archive."""
    weight = _folder_weight(rel)
    return 1 + weight * (0.1 if weight > 0 else 0.2)


def _search_order(rel: str) -> tuple[float, str]:
    """The order a search that may run out of time looks at files: canonical notes first,
    daily lists, logs and archives last."""
    return (-_folder_weight(rel), rel)


def _clip(line: str, terms: Sequence[str]) -> str:
    line = line.strip()
    if len(line) <= SNIPPET_WIDTH:
        return line
    low = line.lower()
    at = min((low.find(t) for t in terms if t in low), default=0)
    start = max(0, at - SNIPPET_WIDTH // 3)
    return ("…" if start else "") + line[start : start + SNIPPET_WIDTH] + "…"


def _own_agent(policy: Policy, reader: str) -> bool:
    """Whether ``reader`` is the owner's own agent: the one a kept listing and the word index are for. Any other agent
    may not see every note, and is only ever answered from labels and notes read for that call."""
    rule = policy.delegate(reader)
    return rule is not None and rule.owner


def _listing(
    listings: ListingCache | None, vault: Path, policy: Policy, scope: str, deadline: float | None
) -> tuple[Listing, bool]:
    """``(listing, whether a server keeps it)`` for the owner's own agent: the newest a server has time for, else one
    made for this call."""
    import os
    import time

    from scout.kb.listing import Listing, StillListing
    from scout.kb.read import all_labels, policy_hash

    if listings is not None:
        try:
            kept = listings.newest(vault, policy, deadline)
        except StillListing as e:
            raise QueryError(
                "timed_out",
                "Scout is still listing the vault's notes, and goes on with that meanwhile; ask again in a minute",
                2,
            ) from e
        if kept is not None:
            return kept, True
    stats: dict[str, os.stat_result] = {}
    at = time.time()
    labels = all_labels(vault.resolve(), policy, (*SCOPES["all"], *_scope_globs(vault, scope)), stats=stats)
    return Listing(labels, policy_hash(policy), at, stats), False


@dataclass
class _Ranked:
    """What a search matched, before any of it is read to be shown: best first, whichever way it was found."""

    terms: list[str]
    paths: list[str]
    show: Callable[[str, str], dict[str, Any] | None]  # (path, the note as it is now) -> its score, terms and lines
    searched: int
    files: int


def _ran_out() -> QueryError:
    return QueryError(
        "timed_out",
        "Scout ran out of time listing the vault or reading its first notes (this computer may be busy); "
        "ask again in a minute",
        2,
    )


def search(
    vault: Path,
    reader: str,
    text: str,
    scope: str,
    limit: int,
    *,
    deadline: float | None = None,
    listings: ListingCache | None = None,
) -> QueryResult:
    """The notes that best match ``text``'s words, best first, each with up to three matching lines.

    The owner's own agent is answered from the word index (:mod:`scout.kb.word_index`, which says how it ranks).
    Any other agent, and any search the index can't answer, by a scan of the reader's visible notes, ranked by
    distinct words matched first, then words in the path, then the folder, then how often.

    With ``deadline`` (a :func:`time.monotonic` value) the search stops reading notes when it passes and ranks what
    it has: ``partial`` is then true, and ``searched_notes`` says how many of ``notes_in_scope``
    it covers (canonical notes first). A search the deadline stopped
    before it covered one note is ``QueryError`` ``timed_out`` (2), never an empty answer.

    With ``listings`` (a server's :class:`~scout.kb.listing.ListingCache`) the owner's own agent searches the files of
    the newest listing there is time for, and ``listing_age_s`` says how old it is: a note added since isn't found.
    Every note returned is read and labelled again first, whatever the listing or the index said."""
    from scout.kb import timing

    if scope not in SCOPES:
        raise QueryError("bad_scope", f"--in takes one of: {', '.join(SCOPES)}", 2)
    if not 1 <= limit <= MAX_LIMIT:
        raise QueryError("bad_limit", f"--limit takes 1 to {MAX_LIMIT}", 2)
    if not _terms(text):
        raise QueryError("bad_query", "the search has no words in it", 2)
    vault = _served(vault, reader)
    policy = load_policy(vault)
    listing, kept, ranked = None, False, None
    if _own_agent(policy, reader):
        listing, kept = _listing(listings, vault, policy, scope, deadline)
        ranked = _from_index(vault, reader, policy, listing, text, scope, deadline, listings if kept else None)
    if ranked is None:
        files = None if listing is None else listing.files(reader, policy, _scope_globs(vault, scope))
        ranked = _from_scan(vault, reader, text, scope, deadline, files)

    results = []
    labels: list[Mapping[str, Any]] = []
    with timing.phase("read"):
        read = [(rel, *_read_shown(vault, reader, rel)) for rel in ranked.paths[:limit]]
    for rel, label, body in read:
        if label is None:  # changed under us since the search: leave it out
            continue
        shown = ranked.show(rel, body)
        if shown is None:
            continue
        results.append({**_note_row(rel, label, body), **shown})
        labels.append(label.to_json())
    complete = ranked.searched >= ranked.files
    return QueryResult(
        results=results,
        extra={
            "query": {"text": text, "terms": ranked.terms, "scope": scope, "limit": limit},
            "truncated": len(ranked.paths) > limit or not complete,
            "total_matching_notes": len(ranked.paths),
            "partial": not complete,
            "searched_notes": ranked.searched,
            "notes_in_scope": ranked.files,
            **({"listing_age_s": round(listing.age)} if listing is not None and kept else {}),
        },
        labels=labels,
        code=0 if results else 1,
    )


def _from_index(
    vault: Path,
    reader: str,
    policy: Policy,
    listing: Listing,
    text: str,
    scope: str,
    deadline: float | None,
    server: ListingCache | None,
) -> _Ranked | None:
    """The search by the word index, for the owner's own agent; None when the index can't answer. A ``server`` goes on
    indexing what this search had no time for, or no need of (the notes outside its scope)."""
    from scout.kb import word_index
    from scout.kb.note_index import stat_key

    terms = _terms(text, MAX_INDEX_TERMS)
    files = listing.files(reader, policy, _scope_globs(vault, scope))
    if not files:
        return _Ranked(terms, [], lambda _rel, _body: None, 0, 0)
    scoped = [rel for rel, _label in files]
    every = [*listing.files(reader, policy, SCOPES["all"]), *files]
    notes = word_index.Notes.listed(vault, reader, policy, every, listing.stats, _search_order)
    found = word_index.search(notes, text, terms, scoped, _folder_share, deadline)
    if found is None:
        return None
    if server is not None and not found.all_current:
        word_index.catch_up_later(notes, server.log)
    if not found.covered:
        raise _ran_out()
    hits = {hit.path: hit for hit in found.hits}

    def show(rel: str, body: str) -> dict[str, Any] | None:
        matched, lines = _matching_lines(body, rel, terms)
        if not matched:  # it changed since it was indexed, or the index folds a letter this search doesn't
            try:
                if stat_key((vault / rel).lstat()) != notes.keys[rel]:
                    return None
            except OSError:
                return None
        return {"score": hits[rel].score, "matched_terms": matched, "snippets": lines}

    return _Ranked(terms, list(hits), show, found.covered, len(files))


def _matching_lines(text: str, rel: str, terms: Sequence[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """``(terms in the note or its path, its best lines)``: the lines with the most, and the longest, of the terms;
    body lines before frontmatter, whole words before parts of one, then the earliest."""
    from scout.kb.word_index import fold, start_of

    folded = {t: start_of(fold(t)) for t in terms}
    whole = {t: re.compile(rf"(?<![^\W_]){re.escape(fold(t))}(?![^\W_])") for t in terms}
    path = fold(rel)
    matched = {t for t, f in folded.items() if f in path}
    start = _body_start(text)
    scored = []
    for n, line in enumerate(text.split("\n"), 1):
        low = fold(line)
        here = [t for t, f in folded.items() if f in low]
        if not here:
            continue
        matched.update(here)
        value = sum(len(t) * (2 if whole[t].search(low) else 1) for t in here)
        scored.append((n < start, -value, n, line))
    best = sorted(scored)[:SNIPPETS_PER_HIT]
    return sorted(matched), [
        {"line": n, "text": _clip(line, terms)} for _front, _value, n, line in sorted(best, key=lambda s: s[2])
    ]


def _from_scan(
    vault: Path,
    reader: str,
    text: str,
    scope: str,
    deadline: float | None,
    files: Sequence[tuple[str, Label]] | None,
) -> _Ranked:
    """The search by reading every note in scope that ``reader`` may see (``files``, when the caller has them)."""
    from scout.kb.read import search_within

    terms = _terms(text)
    run = search_within(
        vault,
        reader,
        "|".join(re.escape(t) for t in terms),
        _scope_globs(vault, scope),
        ignore_case=True,
        deadline=deadline,
        first=_search_order,
        files=files,
    )
    if run.files and not run.searched:  # the time went on the listing or the first notes: not "nothing found"
        raise _ran_out()

    by_file: dict[str, dict[str, Any]] = {}
    for m in run.matches:
        row = by_file.setdefault(m.path, {"count": 0, "terms": set(), "lines": []})
        low = m.text.lower()
        row["count"] += 1
        row["terms"] |= {t for t in terms if t in low}
        if len(row["lines"]) < 4 * SNIPPETS_PER_HIT:
            row["lines"].append({"line": m.line, "text": _clip(m.text, terms)})

    def score(rel: str, row: Mapping[str, Any]) -> float:
        path_low = rel.lower()
        in_path = sum(1 for t in terms if t in path_low)
        return len(row["terms"]) * 10 + in_path * 4 + _folder_weight(rel) + min(row["count"], 20) / 10

    def show(rel: str, body: str) -> dict[str, Any]:
        row = by_file[rel]
        start = _body_start(body)  # body lines first: a frontmatter line says less than a sentence does
        snippets = sorted(row["lines"], key=lambda s: (s["line"] < start, s["line"]))[:SNIPPETS_PER_HIT]
        return {
            "score": round(score(rel, row), 2),
            "matched_terms": sorted(row["terms"]),
            "snippets": sorted(snippets, key=lambda s: s["line"]),
        }

    paths = [rel for rel, _row in sorted(by_file.items(), key=lambda kv: (-score(*kv), kv[0]))]
    return _Ranked(terms, paths, show, run.searched, run.files)


def _read_shown(vault: Path, reader: str, rel: str) -> tuple[Label | None, str]:
    try:
        return _read_text(vault, reader, rel)
    except QueryError:
        return None, ""


def _looks_like_path(ref: str) -> bool:
    return "/" in ref or ref.endswith(".md")


def get(vault: Path, reader: str, ref: str, max_bytes: int) -> QueryResult:
    """One note by name, alias, slug or vault path: its frontmatter, freshness and body.

    A name goes through ``kb resolve`` (exact matches on names, aliases and slugs, then the fuzzy
    people match); other matches come back as ``alternatives``. The body is cut at ``max_bytes``.
    """
    from scout.kb.read import load_graph, resolve

    if max_bytes < 1:
        raise QueryError("bad_max_bytes", "--max-bytes takes 1 or more", 2)
    ref = ref.strip()
    if not ref:
        raise QueryError("bad_query", "name a note: a name, alias, slug or vault path", 2)
    vault = _served(vault, reader)
    alternatives: list[dict[str, Any]] = []
    matched: dict[str, Any] = {"by": "path"}
    if _looks_like_path(ref):
        rel = ref
    else:
        rows = resolve(vault, reader, load_graph(vault, reader), ref)
        if not rows:
            return QueryResult(results=None, extra={"ref": ref, "alternatives": []}, code=1)
        best, *rest = rows
        rel = best["path"]
        matched = {"by": best["matched_field"], "strength": best["match_strength"], "entity": best["name"]}
        alternatives = [
            {
                "path": r["path"],
                "entity": r["name"],
                "strength": r["match_strength"],
                "private": (r.get("label") or {}).get("visibility") == "private",
            }
            for r in rest
        ]
    label, text = _read_text(vault, reader, rel)
    fm, body = _split(text)
    encoded = body.encode("utf-8")
    truncated = len(encoded) > max_bytes
    if truncated:
        body = encoded[:max_bytes].decode("utf-8", errors="ignore")
    note = _note_row(label.path, label, text)
    note.update(
        {
            "frontmatter": _scalar(fm),
            "body": body,
            "body_bytes": len(encoded),
            "truncated": truncated,
            "matched": matched,
        }
    )
    return QueryResult(results=note, extra={"ref": ref, "alternatives": alternatives}, labels=[label.to_json()])


def related(vault: Path, reader: str, name: str, hops: int) -> QueryResult:
    """Entities reachable from ``name`` within ``hops`` typed relationships, nearest first."""
    from scout.kb.read import load_graph, resolve

    if not 1 <= hops <= MAX_HOPS:
        raise QueryError("bad_hops", f"--hops takes 1 to {MAX_HOPS}", 2)
    vault = _served(vault, reader)
    graph = load_graph(vault, reader)
    start = name if graph.entity(name) else None
    if start is None:
        start = next((r["name"] for r in resolve(vault, reader, graph, name) if r.get("name")), None)
    if start is None:
        return QueryResult(results=[], extra={"entity": None, "ref": name}, code=1)
    reached = graph.traverse(start, max_hops=hops)
    rows: list[dict[str, Any]] = []
    labels: list[Mapping[str, Any]] = []
    for r in sorted(reached, key=lambda r: (r["hops"], str(r["entity"]))):
        label = r.get("_label") or {}
        entity = graph.entity(r["entity"]) or {}
        rows.append(
            {
                "entity": r["entity"],
                "type": _scalar(entity.get("type")),
                "path": label.get("path"),
                "hops": r["hops"],
                "via": r["via"],
                "private": label.get("visibility") == "private",
            }
        )
        if label:
            labels.append(label)
    start_label = graph.label_of(start) or {}
    return QueryResult(
        results=rows,
        extra={"entity": {"name": start, "path": start_label.get("path")}, "ref": name, "hops": hops},
        labels=labels + ([start_label] if start_label else []),
        code=0,
    )


# ----- what changed, what is where, what links where ------------------------------------------


def changes(vault: Path, reader: str, since: str, limit: int) -> QueryResult:
    """The vault's commits since ``since`` (a duration such as 2d, a date such as 2026-12-01, or a
    commit) that touch a note this reader sees, newest first: each with its date, subject and the
    visible notes it changed. No diffs: ``get`` a note to read it as it is now. At most
    :data:`MAX_EXAMINED` commits are walked; ``capped`` says when the window held more.

    A delegate is shown what its mirror would hold: only the notes in its view (:mod:`scout.delegate_view`),
    every subject as :data:`DELEGATE_SUBJECT` and no author, since no vault commit's subject or author reaches
    a mirror."""
    from scout.delegate_view import ViewError, view_for
    from scout.kb.delta import iter_delta
    from scout.kb.read import UsageError

    if not 1 <= limit <= MAX_CHANGES:
        raise QueryError("bad_limit", f"--limit takes 1 to {MAX_CHANGES}", 2)
    since = since.strip()
    if not since:
        raise QueryError(
            "bad_since", "say since when: a duration (8h, 2d, 1w), a date (2026-12-01) or a full commit sha", 2
        )
    try:
        view = view_for(vault, reader)
    except ViewError as e:
        raise _unavailable(e) from e
    try:
        commits = iter_delta(vault, reader, since, with_diff=False, max_commits=MAX_EXAMINED)
    except UsageError as e:
        raise QueryError("bad_since", str(e), 2) from e
    # Lazily: only the commits up to the limit (and one more, to say there are more) are labelled;
    # labelling all of a busy two days took most of a minute.
    try:
        rows, labels, more = _change_rows(commits, limit, vault, None if view is None else view.paths)
    finally:
        commits.close()
    capped = commits.capped and not more  # stopped by the cap, not by the limit: older commits weren't walked
    extra: dict[str, Any] = {"since": since, "limit": limit, "truncated": more or capped}
    if capped:
        extra["capped"] = (
            f"only the newest {MAX_EXAMINED} commits since {since} were looked at; ask for a shorter window"
        )
    return QueryResult(
        results=rows,
        extra=extra,
        labels=list(labels.values()),
        code=0 if rows else 1,
    )


def _through_link(root: Path, rel: str) -> bool:
    """Whether ``rel`` is, or lies under, a symlink in ``root``'s working tree: a path no read follows, since its
    target can be outside the vault (another account's vault, on a server that serves several)."""
    here = root
    for part in rel.split("/"):
        here = here / part
        if here.is_symlink():
            return True
    return False


def _change_rows(
    commits: Any, limit: int, root: Path, shown: frozenset[str] | None = None
) -> tuple[list[dict[str, Any]], dict[str, Mapping[str, Any]], bool]:
    """Up to ``limit`` commits as rows. ``shown``: a delegate's view, whose notes are the only ones listed, under a
    generic subject and no author. Else a path that is a symlink in ``root``, or under one, isn't listed, as no
    other verb lists or reads it."""
    rows: list[dict[str, Any]] = []
    labels: dict[str, Mapping[str, Any]] = {}
    more = False
    for c in commits:
        if len(rows) == limit:
            more = True
            break
        notes = []
        for rel, label in c.paths:
            if not rel.endswith(".md") or any(part.startswith(".") for part in rel.split("/")):
                continue  # Scout's own state and attachments: not notes
            if shown is not None and rel not in shown:
                continue  # not in the delegate's view: hidden, redacted out, or not committed
            if shown is None and _through_link(root, rel):
                continue  # a symlink: its name, never what it points at, which may be outside the vault
            notes.append({"path": rel, "private": label.visibility == "private"})
            labels.setdefault(rel, label.to_json())
        if not notes and not c.shallow_boundary:
            continue
        rows.append(
            {
                "sha": c.sha,
                "date": c.date,
                "subject": c.subject if shown is None else DELEGATE_SUBJECT,
                "author": c.author if shown is None else None,
                "notes": notes,
                "shallow_boundary": c.shallow_boundary,
            }
        )
    return rows, labels, more


def _folder(raw: str) -> str:
    folder = raw.strip().strip("/")
    parts = folder.split("/") if folder else []
    # A folder name, never a pattern: the walk takes globs, so a `?` or `[...]` would match folders not named.
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts) or any(c in folder for c in "\\*?[]"):
        raise QueryError("bad_folder", f"{raw!r} isn't a vault folder (e.g. knowledge-base/projects)", 2)
    return folder


def list_folder(vault: Path, reader: str, folder: str, limit: int) -> QueryResult:
    """One folder's notes (with title, type, status and freshness) and its subfolders (with how many
    notes this reader sees under each). ``""`` is the vault's top."""
    from scout.kb.read import visible_files

    if not 1 <= limit <= MAX_LIST:
        raise QueryError("bad_limit", f"--limit takes 1 to {MAX_LIST}", 2)
    folder = _folder(folder)
    vault = _served(vault, reader)
    prefix = f"{folder}/" if folder else ""
    subfolders: dict[str, int] = {}
    here: list[tuple[str, Label]] = []
    for rel, label in visible_files(vault, reader, (f"{prefix}**/*.md",)):
        rest = rel[len(prefix) :]
        if "/" in rest:
            sub = prefix + rest.split("/", 1)[0]
            subfolders[sub] = subfolders.get(sub, 0) + 1
        else:
            here.append((rel, label))
    notes: list[dict[str, Any]] = []
    labels: list[Mapping[str, Any]] = []
    for rel, _label in here[:limit]:
        try:
            label, text = _read_text(vault, reader, rel)
        except QueryError:  # changed under us: leave it out
            continue
        notes.append(_note_row(rel, label, text))
        labels.append(label.to_json())
    return QueryResult(
        results={
            "folders": [{"path": k, "notes": v} for k, v in sorted(subfolders.items())],
            "notes": notes,
        },
        extra={"folder": folder, "limit": limit, "truncated": len(here) > limit, "total_notes": len(here)},
        labels=labels,
        code=0 if notes or subfolders else 1,
    )


def _link_key(target: str) -> str:
    """A wikilink target as the key it resolves by: its last path part, case-folded, without ``.md``."""
    return target.replace("\\", "/").rsplit("/", 1)[-1].removesuffix(".md").strip().casefold()


def links(vault: Path, reader: str, ref: str, limit: int) -> QueryResult:
    """One note's ``[[wikilinks]]``: the notes it links to and the notes that link to it, among the
    notes this reader sees. A link to a note it can't see, or to none, comes back as ``unresolved``; one
    to an agent's note the owner hasn't accepted, only for a reader who sees that note."""
    from scout.kb.lint_rules import wikilink_targets
    from scout.kb.read import search as kb_search
    from scout.kb.read import visible_files
    from scout.kb.unaccepted import names_one, unaccepted_keys

    if not 1 <= limit <= MAX_LINKS:
        raise QueryError("bad_limit", f"--limit takes 1 to {MAX_LINKS}", 2)
    vault = _served(vault, reader)
    found = get(vault, reader, ref, 1)
    if found.results is None:
        return QueryResult(results=None, extra={"ref": ref}, code=1)
    rel = found.results["path"]
    label, text = _read_text(vault, reader, rel)
    _fm, body = _split(text)

    by_key: dict[str, list[tuple[str, Label]]] = {}
    for path, lab in visible_files(vault, reader, ("**/*.md",)):
        by_key.setdefault(Path(path).stem.casefold(), []).append((path, lab))

    def kb_first(rows: list[tuple[str, Label]]) -> tuple[str, Label]:
        return min(rows, key=lambda r: (not r[0].startswith("knowledge-base/"), r[0]))

    outgoing: list[dict[str, Any]] = []
    unresolved: list[str] = []
    hidden = unaccepted_keys(vault, reader)
    seen: set[str] = set()
    labels: dict[str, Mapping[str, Any]] = {rel: label.to_json()}
    for target in wikilink_targets(body):
        key = _link_key(target)
        if not key or key in seen:
            continue
        seen.add(key)
        hits = by_key.get(key)
        if not hits:
            if not names_one(target, hidden):
                unresolved.append(target)
            continue
        path, lab = kb_first(hits)
        outgoing.append({"target": target, "path": path, "private": lab.visibility == "private"})
        labels.setdefault(path, lab.to_json())

    stem = Path(rel).stem
    pattern = r"\[\[(?:[^\]|#\n]*/)?" + re.escape(stem) + r"(?:\.md)?\s*(?:[|#\]\\])"
    incoming: dict[str, dict[str, Any]] = {}
    for m in kb_search(vault, reader, pattern, ("**/*.md",), ignore_case=True):
        if m.path == rel:
            continue
        row = incoming.setdefault(m.path, {"path": m.path, "private": m.label.visibility == "private", "lines": []})
        if len(row["lines"]) < SNIPPETS_PER_HIT:
            row["lines"].append({"line": m.line, "text": _clip(m.text, [stem.lower()])})
        labels.setdefault(m.path, m.label.to_json())
    back = sorted(incoming.values(), key=lambda r: (_folder_weight(r["path"]) * -1, r["path"]))
    return QueryResult(
        results={
            "note": {"path": rel, "title": found.results["title"], "private": found.results["private"]},
            "links_to": outgoing[:limit],
            "unresolved": unresolved[:limit],
            "linked_from": back[:limit],
        },
        extra={
            "ref": ref,
            "limit": limit,
            "truncated": max(len(outgoing), len(unresolved), len(back)) > limit,
            "total_links_to": len(outgoing),
            "total_linked_from": len(back),
        },
        labels=list(labels.values()),
    )
