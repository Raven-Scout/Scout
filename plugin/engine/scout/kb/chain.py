"""Typed relationship chains: the set at the end of a chain of relationship types (``kb via``, #970).

Some questions are sets defined by typed relationships, not by closeness: "which open projects share a
person with X" (project → person → project), "who worked on both X and Y" (two chains, intersected),
"what does a slip of X reach" (a transitive ``dependency_of`` closure). :func:`run_chains` answers them
in one call and says why each member is in the set: the hop count, the nodes passed through (``via``)
and a few of the paths themselves.

A chain is a start entity and a list of steps. A step is written ``REL[,REL...][+][:TYPE[,TYPE...]]``:

- ``REL`` is a relationship type as frontmatter writes it (``works_on``); ``any`` matches every type.
  The inverse types :class:`~scout.kb.ontology.KnowledgeGraph` materialises (``worked_on_by`` for
  ``works_on``) are followed like any other, so a chain can walk an edge from either end.
- ``+`` repeats the step 1 to ``max_depth`` times (a transitive closure, shortest distance first).
- ``:TYPE`` keeps only nodes of those types at the end of the step: an entity's type, a note's
  (``attends:meeting``), or ``note`` for every note that isn't an entity
  (:mod:`scout.kb.note_properties`).
- ``any`` without a ``:TYPE`` lands on entities only: a project's meeting notes would crowd them out.
  ``any+`` still passes through notes. Name the relationship or a type to get the notes themselves
  (the end filter ``types`` counts for the last step).

The walk is backend-neutral: a backend hands :func:`run_chains` a :class:`ChainGraph` (its typed edges
and entity facts), so :class:`~scout.kb.backend.FilesBackend` and
:class:`~scout.kb.relate_backend.RelateBackend` share every rule and agree by construction. Both build
their graph for one reader, so evidence, members and the dropped-hubs note only ever name what that
reader can see.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

ANY_REL = "any"
DEFAULT_MAX_DEPTH = 4
MAX_DEPTH_LIMIT = 50
MAX_PATHS = 5
MAX_VIA = 20  # connecting names kept per member and per evidence row; ``via_total`` counts them all
DEFAULT_LIMIT = 50  # members ``kb via`` prints unless --limit says otherwise
# A status that means the work is over. Everything else (blank included) is open.
DONE_STATUS_RE = re.compile(r"(?i)\b(done|archived|complete|completed|closed|cancel+ed|retired)\b")
OPEN_STATUS = "open"
_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]*$")
# Frontmatter text a YAML loader reads as null, a list or a map: no status, in both backends.
_NULL_TEXT = frozenset({"", "null", "~"})


class ChainError(ValueError):
    """A step or option the chain walker can't use; the message says what to write instead."""


@dataclass(frozen=True)
class Step:
    """One step of a chain: which relationship types to follow, how often, and where it may land."""

    text: str
    rels: frozenset[str] | None  # None: any type
    closure: bool
    types: frozenset[str] | None  # lower-cased entity types, None: any

    def allows(self, rel: str) -> bool:
        return self.rels is None or rel in self.rels


def _names(raw: str, what: str, step: str) -> frozenset[str]:
    parts = [p.strip() for p in re.split(r"[,|]", raw)]
    if not parts or any(not p for p in parts):
        raise ChainError(f"step {step!r}: empty {what}")
    bad = [p for p in parts if not _NAME_RE.match(p)]
    if bad:
        raise ChainError(
            f"step {step!r}: {what} {bad[0]!r} isn't a name (letters, digits, _ and -, not starting with -)"
        )
    return frozenset(parts)


def parse_step(text: str) -> Step:
    """Parse ``REL[,REL...][+][:TYPE[,TYPE...]]`` (``|`` works as well as ``,``; ``any`` for every type)."""
    raw = text.strip()
    if not raw:
        raise ChainError("empty step")
    closure = False
    rel_part, _, type_part = raw.partition(":")
    if rel_part.endswith("+"):
        closure, rel_part = True, rel_part[:-1]
    if type_part.endswith("+"):
        closure, type_part = True, type_part[:-1]
    rels = _names(rel_part, "relationship type", raw)
    if ANY_REL in rels and len(rels) > 1:
        raise ChainError(f"step {raw!r}: 'any' already matches every relationship type")
    types = _names(type_part, "entity type", raw) if ":" in raw else None
    return Step(
        text=raw,
        rels=None if ANY_REL in rels else rels,
        closure=closure,
        types=frozenset(t.lower() for t in types) if types is not None else None,
    )


def parse_steps(texts: Sequence[str]) -> list[Step]:
    if not texts:
        raise ChainError("a chain needs at least one step, such as works_on or dependency_of+")
    return [parse_step(t) for t in texts]


def status_text(value: Any) -> str:
    """One entity status as both backends report it: blank for null, a list or a map.

    :class:`~scout.kb.backend.FilesBackend` holds the parsed YAML value; RelateDB keeps the frontmatter
    line's text when the parsed value isn't a scalar (``[a, b]``, ``null``). Both go through here, so a
    status filter and the hub cutoff read the same status whichever backend answers.
    """
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return ""
    text = str(value).strip()
    if text.lower() in _NULL_TEXT or text[:1] in ("[", "{"):
        return ""
    return text


def is_open(status: str) -> bool:
    """Whether ``status`` leaves the work open: anything but done, archived, complete, closed, cancelled, retired."""
    return not DONE_STATUS_RE.search(status or "")


def status_matches(status: str, wanted: Collection[str]) -> bool:
    """``wanted`` holds lower-case statuses; ``open`` stands for every status :func:`is_open` accepts."""
    low = (status or "").strip().lower()
    return low in wanted or (OPEN_STATUS in wanted and is_open(status))


def default_hub_cutoff(open_projects: int) -> int:
    """A quarter of the open projects, and never under 4: the Track S eval's hub rule."""
    return max(4, int(0.25 * open_projects))


@dataclass(frozen=True)
class NodeInfo:
    """What the walk needs to know about an entity or note: its type and status, and its privacy label."""

    type: str
    status: str
    label: Mapping[str, Any] | None
    note: bool = False  # a note that isn't an entity

    def is_a(self, types: Collection[str]) -> bool:
        """Whether it is one of the lower-case ``types``."""
        return self.type.lower() in types or (self.note and "note" in types)


class ChainGraph(Protocol):
    """The typed graph one backend shows one reader. Node names are entity names, the paths of notes that
    aren't entities, or the raw target of a relationship no entity answers to (a full reader's dangling
    link), which is never a member."""

    def expand(
        self, nodes: Collection[str], rels: frozenset[str] | None, *, declared: bool = False
    ) -> dict[str, list[tuple[str, str]]]:
        """Each node's outgoing typed edges ``(rel, target)``, only of ``rels`` when given.

        ``declared`` leaves out the edges that come from note properties."""
        ...

    def info(self, names: Collection[str]) -> dict[str, NodeInfo]:
        """Facts for the names that are entities or notes; others are left out."""
        ...

    def projects(self) -> dict[str, NodeInfo]:
        """Every project entity the reader sees."""
        ...

    def rel_types(self) -> set[str]:
        """Every relationship type that occurs (with materialised inverses)."""
        ...


@dataclass
class _Reach:
    hops: int
    via: set[str] = field(default_factory=set)
    paths: list[tuple[tuple[str, str], ...]] = field(default_factory=list)
    more: bool = False

    def add(self, hops: int, via: set[str], paths: Sequence[tuple[tuple[str, str], ...]], more: bool) -> None:
        """Merge another way here; keep the :data:`MAX_PATHS` shortest paths (then by name), so a shortest
        path is always among them and the first path is ``hops`` long."""
        self.hops = min(self.hops, hops)
        self.via |= via
        # distinct already: every path extends a distinct path by a distinct edge
        merged = sorted([*self.paths, *paths], key=lambda p: (len(p), p))
        if len(merged) > MAX_PATHS:
            self.more = True
            merged = merged[:MAX_PATHS]
        self.paths = merged
        self.more = self.more or more


class _Walker:
    def __init__(self, graph: ChainGraph, *, max_depth: int, hub_cutoff: int | None) -> None:
        self.g = graph
        self.max_depth = max_depth
        self.hub_cutoff = hub_cutoff
        self._info: dict[str, NodeInfo | None] = {}
        self._edges: dict[tuple[str, frozenset[str] | None], list[tuple[str, str]]] = {}
        self._hub: dict[str, int | None] = {}
        self.dropped: dict[str, int] = {}
        self.open_projects: set[str] = set()
        if hub_cutoff is not None:
            self.open_projects = {n for n, i in graph.projects().items() if is_open(i.status)}

    def info(self, name: str) -> NodeInfo | None:
        return self._info.get(name)

    def _load_info(self, names: Collection[str]) -> None:
        todo = [n for n in names if n not in self._info]
        if todo:
            found = self.g.info(todo)
            for n in todo:
                self._info[n] = found.get(n)

    def edges(self, nodes: Collection[str], rels: frozenset[str] | None) -> dict[str, list[tuple[str, str]]]:
        todo = sorted({n for n in nodes if (n, rels) not in self._edges})
        if todo:
            got = self.g.expand(todo, rels)
            for n in todo:
                self._edges[(n, rels)] = sorted(set(got.get(n, ())))
        return {n: self._edges[(n, rels)] for n in nodes}

    def _check_hubs(self, names: Collection[str]) -> None:
        """Count each new name's links to open projects; a non-project over the cutoff is a hub.

        Only declared relationships count: a mention in ``related:`` or a meeting doesn't make a hub.
        """
        todo = [n for n in names if n not in self._hub]
        if not todo:
            return
        self._load_info(todo)
        links = self.g.expand(todo, None, declared=True)
        for n in todo:
            info = self._info.get(n)
            if info is not None and info.type.lower() == "project":
                self._hub[n] = None
                continue
            degree = len({t for _, t in links.get(n, ()) if t in self.open_projects})
            assert self.hub_cutoff is not None
            self._hub[n] = degree if degree > self.hub_cutoff else None

    def blocked(self, name: str) -> bool:
        """A hub: never entered, never returned, reported once in ``dropped``."""
        if self.hub_cutoff is None:
            return False
        degree = self._hub.get(name)
        if degree is None:
            return False
        self.dropped[name] = degree
        return True

    def _lands(self, step: Step, name: str, notes: bool) -> bool:
        info = self._info.get(name)
        if step.types is None:
            return step.rels is not None or notes or info is None or not info.note
        return info is not None and info.is_a(step.types)

    def _prepare(self, names: Collection[str]) -> None:
        self._load_info(names)
        if self.hub_cutoff is not None:
            self._check_hubs(names)

    def walk(self, start: str, steps: Sequence[Step], *, end_typed: bool = False) -> dict[str, _Reach]:
        """``end_typed``: the caller keeps only some types of the end set, so notes may be in it."""
        state: dict[str, _Reach] = {start: _Reach(hops=0, paths=[()])}
        for i, step in enumerate(steps, 1):
            notes = end_typed and i == len(steps)
            nxt: dict[str, _Reach] = {}
            for src in sorted(state):
                here = state[src]
                via_src = here.via | ({src} if src != start else set())
                for target, bfs_path in self._step_from(src, step, start, notes):
                    inner = {n for _, n in bfs_path[:-1]}
                    paths = [p + bfs_path for p in here.paths]
                    reach = nxt.get(target)
                    if reach is None:
                        reach = nxt[target] = _Reach(hops=here.hops + len(bfs_path))
                    reach.add(here.hops + len(bfs_path), via_src | inner, paths, here.more)
            state = nxt
            if not state:
                break
        state.pop(start, None)
        return state

    def _step_from(
        self, src: str, step: Step, start: str, notes: bool
    ) -> list[tuple[str, tuple[tuple[str, str], ...]]]:
        """``(target, path from src)`` for every node one application of ``step`` reaches from ``src``."""
        depth_limit = self.max_depth if step.closure else 1
        seen = {src, start}
        found: list[tuple[str, tuple[tuple[str, str], ...]]] = []
        level: list[tuple[str, tuple[tuple[str, str], ...]]] = [(src, ())]
        for _ in range(depth_limit):
            out = self.edges([n for n, _ in level], step.rels)
            fresh = sorted({t for n, _ in level for rel, t in out[n] if step.allows(rel) and t not in seen})
            self._prepare(fresh)
            nxt_level: list[tuple[str, tuple[tuple[str, str], ...]]] = []
            entered: set[str] = set()  # reached at this depth: every edge to it here is a shortest one
            for node, path in level:
                for rel, t in out[node]:
                    if not step.allows(rel) or (t in seen and t not in entered):
                        continue
                    lands = self._lands(step, t, notes)
                    # A single step never enters a node it can't land on, so only a hub it would enter counts.
                    if (not lands and not step.closure) or self.blocked(t):
                        continue
                    step_path = (*path, (rel, t))
                    if t not in entered:  # walk on from the first way in; the others are evidence only
                        seen.add(t)
                        entered.add(t)
                        nxt_level.append((t, step_path))
                    if lands:
                        found.append((t, step_path))
            if not nxt_level:
                break
            level = nxt_level
        return found


@dataclass(frozen=True)
class Chain:
    start: str
    steps: tuple[Step, ...]


def run_chains(
    graph: ChainGraph,
    chains: Sequence[Chain],
    *,
    max_depth: int = DEFAULT_MAX_DEPTH,
    exclude_hubs: int | bool | None = None,
    statuses: Collection[str] | None = None,
    types: Collection[str] | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """The entities at the end of every chain (an intersection when there are several), with evidence.

    ``hops`` is the most any chain takes (each chain's own count is in ``evidence``), and members sort
    by it, then by the chains' total, then by name. ``limit`` keeps the first ``limit`` members
    (``None`` or 0: all); ``total`` and ``truncated`` say how many there were. Each ``via`` list keeps
    :data:`MAX_VIA` names and ``via_total`` counts them all.

    ``exclude_hubs``: ``True`` drops hubs at :func:`default_hub_cutoff`, an int at that cutoff, ``None``
    or ``False`` keeps them. A hub is a non-project node with typed links to more than the cutoff of open
    projects (usually the vault owner, who connects everything): the walk never passes through one and
    never returns one, and ``hubs.dropped`` lists those it met. ``statuses`` (lower-case; ``open`` for
    any open status) and ``types`` filter the end set. Starts are never members.
    """
    if not chains:
        raise ChainError("no chain given")
    if not 1 <= max_depth <= MAX_DEPTH_LIMIT:
        raise ChainError(f"--max-depth must be between 1 and {MAX_DEPTH_LIMIT}")
    if limit is not None and limit < 0:
        raise ChainError("--limit needs 0 (all) or more")
    cutoff: int | None
    if exclude_hubs is None or exclude_hubs is False:
        cutoff = None
    elif exclude_hubs is True:
        cutoff = default_hub_cutoff(sum(1 for i in graph.projects().values() if is_open(i.status)))
    else:
        if exclude_hubs < 0:
            raise ChainError("--exclude-hubs=N needs N of 0 or more")
        cutoff = int(exclude_hubs)
    walker = _Walker(graph, max_depth=max_depth, hub_cutoff=cutoff)
    starts = [c.start for c in chains]
    want_type = {t.strip().lower() for t in types if t.strip()} if types else None
    reaches = [walker.walk(c.start, c.steps, end_typed=want_type is not None) for c in chains]
    common = set(reaches[0]).intersection(*reaches[1:]) - set(starts)
    walker._load_info(common)
    want_status = {s.strip().lower() for s in statuses if s.strip()} if statuses else None
    members: list[dict[str, Any]] = []
    for name in common:
        info = walker.info(name)
        if info is None:
            continue  # a dangling target: never a member
        if want_type is not None and not info.is_a(want_type):
            continue
        if want_status is not None and not status_matches(info.status, want_status):
            continue
        evidence = [
            {
                "start": c.start,
                "hops": r[name].hops,
                **_capped_via(r[name].via),
                "paths": [list(p) for p in r[name].paths],
                "more_paths": r[name].more,
            }
            for c, r in zip(chains, reaches, strict=True)
        ]
        members.append(
            {
                "entity": name,
                "type": info.type,
                "status": info.status,
                "hops": max(e["hops"] for e in evidence),
                **_capped_via(set[str]().union(*(r[name].via for r in reaches))),
                "evidence": evidence,
                "label": info.label,
            }
        )
    members.sort(key=lambda m: (m["hops"], sum(e["hops"] for e in m["evidence"]), m["entity"]))
    total = len(members)
    if limit:
        members = members[:limit]
    mentioned = (
        {v for m in members for v in m["via"]}
        | {v for m in members for e in m["evidence"] for v in e["via"]}
        | set(walker.dropped)
        | set(starts)
    )
    walker._load_info(mentioned)
    known = graph.rel_types()
    named = {r for c in chains for s in c.steps for r in (s.rels or ())}
    return {
        "starts": starts,
        "chains": [[s.text for s in c.steps] for c in chains],
        "members": members,
        "total": total,
        "truncated": len(members) < total,
        "hubs": None
        if cutoff is None
        else {
            "cutoff": cutoff,
            "open_projects": len(walker.open_projects),
            "dropped": [
                {"entity": h, "open_projects": walker.dropped[h], "label": _label(walker.info(h))}
                for h in sorted(walker.dropped)
            ],
        },
        "unknown_rel_types": sorted(named - known),
        "labels": {n: _label(walker.info(n)) for n in sorted(mentioned)},
    }


def _capped_via(names: Collection[str]) -> dict[str, Any]:
    return {"via": sorted(names)[:MAX_VIA], "via_total": len(names)}


def _label(info: NodeInfo | None) -> Mapping[str, Any] | None:
    return info.label if info is not None else None
