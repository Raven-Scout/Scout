"""One delegate's view of the vault as memory records.

Everything comes from :func:`scout.delegate_view.view`: the folder ``delegate:<id>``'s own reads are served from,
built from the vault's last commit by the same plan as its mirror. So a store can't hold more than that delegate may
already read: hidden notes and local-only paths aren't in it, the lines that name one are gone, and nothing here
decides a label. The entities and links come from the same property graph as ``scoutctl kb export``
(:func:`scout.kb.export_jsonl.build_property_graph`), run over that folder.

Only notes under ``knowledge-base/`` become records: daily lists, run logs and drafts aren't memory.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from scout.delegate_view import View
from scout.kb.frontmatter import frontmatter_block
from scout.memory_stores.ids import KEY, frontmatter, id_of
from scout.memory_stores.record import MemoryRecord, Source, fact_id

SCOPE = "knowledge-base/"
_URL = re.compile(r"https?://[^\s<>\[\]\"'`|\\]+")


@dataclass
class Built:
    records: list[MemoryRecord] = field(default_factory=list)
    needs_id: list[str] = field(default_factory=list)  # notes with no scout_id yet
    skipped: dict[str, str] = field(default_factory=dict)  # notes left out, and why


def _urls(text: str) -> list[str]:
    """The addresses ``text`` cites, in order, once each."""
    out: dict[str, None] = {}
    for m in _URL.finditer(text):
        url = m[0].rstrip(".,;:!?*_~")
        while url.endswith(")") and url.count(")") > url.count("("):  # the bracket of a markdown link
            url = url[:-1].rstrip(".,;:!?*_~")
        out[url] = None
    return list(out)


def _strings(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    return tuple(str(v) for v in value if isinstance(v, (str, int, float))) if isinstance(value, list) else ()


def _title(fm: Mapping[str, Any], text: str, rel: str) -> str:
    from scout.kb.agent_query import _title as note_title

    return note_title(fm, text, rel)


def _identified(
    texts: Mapping[str, str], known: Mapping[str, str], built: Built
) -> dict[str, tuple[str, dict[str, Any]]]:
    """``path -> (scout_id, frontmatter)`` of the notes that can be exported. When two notes hold one id (a copied
    note), the path the store already knows keeps it, else the first; the other is left out and named."""
    found: dict[str, tuple[str, dict[str, Any]]] = {}
    holders: dict[str, list[str]] = {}
    for rel, text in sorted(texts.items()):
        fm = frontmatter(text)
        if fm is None or text.startswith("\ufeff") or (fm and frontmatter_block(text.split("\n")) is None):
            built.skipped[rel] = "its frontmatter can't be read"
        elif KEY not in fm:
            built.needs_id.append(rel)
        elif (scout_id := id_of(fm)) is None:
            built.skipped[rel] = f"its {KEY} isn't one Scout made: remove the line"
        else:
            found[rel] = (scout_id, fm)
            holders.setdefault(scout_id, []).append(rel)
    for scout_id, rels in holders.items():
        keeper = known.get(scout_id) if known.get(scout_id) in rels else rels[0]
        for rel in rels:
            if rel != keeper:
                built.skipped[rel] = f"has the same {KEY} as {keeper}: remove the line from the copy"
                del found[rel]
    return found


def build(view: View, delegate: str, *, known: Mapping[str, str] | None = None) -> Built:
    """The records of ``view``: its notes, and the entities and facts among them. ``known`` is ``scout_id -> path``
    of the notes the store already holds."""
    from scout.kb.export_jsonl import build_property_graph
    from scout.kb.read import load_graph

    built = Built()
    reader = f"delegate:{delegate}"
    texts = {
        rel: (view.root / rel).read_bytes().decode("utf-8", "surrogateescape")
        for rel in view.paths
        if rel.startswith(SCOPE) and rel.lower().endswith(".md")
    }
    notes = _identified(texts, known or {}, built)
    graph = load_graph(view.root, reader)
    exported = build_property_graph(view.root, reader, graph=graph)
    names = {rel: name for name, rel in exported.entity_keys.items() if rel in notes}

    linked: dict[str, dict[str, None]] = {}
    cited: dict[str, dict[str, None]] = {}
    for edge in exported.edges:
        src, dst = edge["src"], edge["dst"]
        if src in notes and dst in notes and src != dst:
            if edge["type"] == "CITES":
                cited.setdefault(src, {})[dst] = None
            elif edge["type"] == "LINKS_TO" and dst in names:
                linked.setdefault(src, {})[dst] = None

    # A note whose label wasn't read is marked with the stricter word.
    labels = {rel: str((exported.nodes.get(rel, {}).get("_label") or {}).get("visibility", "private")) for rel in notes}
    for rel, (scout_id, fm) in notes.items():
        common: dict[str, Any] = {
            "scout_id": scout_id,
            "title": _title(fm, texts[rel], rel),
            "path": rel,
            "audience": reader,
            "visibility": labels[rel],
        }
        verified = fm.get("last_verified")
        built.records.append(
            MemoryRecord(
                kind="note",
                text=texts[rel],
                entities=tuple(notes[r][0] for r in linked.get(rel, ())),
                sources=(
                    *(Source("note", notes[r][0], r) for r in cited.get(rel, ())),
                    *(Source("url", u) for u in _urls(texts[rel])),
                ),
                last_verified="" if verified is None else str(verified),
                **common,
            )
        )
        if rel in names:
            built.records.append(_entity(names[rel], fm, {**common, "title": names[rel]}))
    built.records += _facts(graph.relationships, graph.schema, exported.entity_keys, notes, labels, reader)
    return built


def _entity(name: str, fm: Mapping[str, Any], common: Mapping[str, Any]) -> MemoryRecord:
    kind = str(fm.get("type", "")).strip()
    aliases = tuple(a for a in _strings(fm.get("aliases")) if a != name)
    said = [f"{name} is a {kind.replace('_', ' ')}." if kind else f"{name}."]
    if aliases:
        said.append(f"Also called {', '.join(aliases)}.")
    if isinstance(fm.get("summary"), str) and fm["summary"].strip():
        said.append(fm["summary"].strip())
    return MemoryRecord(kind="entity", text=" ".join(said), entity_type=kind, aliases=aliases, **common)


def _facts(
    relationships: Iterable[Mapping[str, str]],
    schema: Mapping[str, Any],
    entity_keys: Mapping[str, str],
    notes: Mapping[str, tuple[str, dict[str, Any]]],
    labels: Mapping[str, str],
    reader: str,
) -> list[MemoryRecord]:
    """One fact per relationship between two exported entities. The graph also holds each one's inverse, right after
    it: the same fact said backwards, so it is left out."""
    types = schema.get("relationship_types") or {}
    said: set[tuple[str, str, str]] = set()
    out: list[MemoryRecord] = []
    for r in relationships:
        a, predicate, b = r["source"], r["type"], r["target"]
        src, dst = entity_keys.get(a), entity_keys.get(b)
        if src is None or dst is None or src not in notes or dst not in notes or (a, predicate, b) in said:
            continue
        said.add((a, predicate, b))
        inverse = (types.get(predicate) or {}).get("inverse")
        if inverse:
            said.add((b, inverse, a))
        subject, obj = notes[src][0], notes[dst][0]
        text = f"{a} {predicate.replace('_', ' ')} {b}."
        out.append(
            MemoryRecord(
                scout_id=fact_id(subject, predicate, obj),
                kind="fact",
                title=text.rstrip("."),
                text=text,
                path=src,
                audience=reader,
                visibility="private" if "private" in (labels[src], labels[dst]) else "normal",
                subject=subject,
                predicate=predicate,
                object=obj,
                entities=(subject, obj),
            )
        )
    return out


def fold_facts(records: Collection[MemoryRecord]) -> list[MemoryRecord]:
    """``records`` for a store that keeps no facts of their own: each fact is a line in both its entities' text."""
    lines: dict[str, list[str]] = {}
    for f in records:
        if f.kind == "fact":
            for end in dict.fromkeys((f.subject, f.object)):
                lines.setdefault(end, []).append(f"- {f.text}")
    return [
        replace(r, text="\n".join([r.text, "", *sorted(lines[r.scout_id])]))
        if r.kind == "entity" and r.scout_id in lines
        else r
        for r in records
        if r.kind != "fact"
    ]
