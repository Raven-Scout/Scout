"""Canonical privacy-filtered property-graph export (``scoutctl kb export --format jsonl``).

Compiles the markdown vault and its frontmatter ontology into a single
newline-delimited JSON property graph that every pluggable :class:`~scout.kb.backend.KBBackend`
can load without re-implementing Scout's privacy classifier, ontology inverse
expansion, or convention-aware ``[[wikilink]]`` resolution:

- ``{"kind": "meta", ...}`` — vault HEAD SHA (when available), reader, entity and
  edge counts, and body-link classification buckets.
- ``{"kind": "node", "key", "labels", "props"}`` — every visible ``.md`` note
  (``Note``, plus ``Entity`` and PascalCase schema type for ontology entities),
  plus explicit placeholder nodes (``Attachment``, ``Unresolved``, ``IssueRef``,
  ``MemorySlug``) for non-note link targets.
- ``{"kind": "edge", "src", "dst", "type", "props"}`` — ontology edges with
  ``props.origin == "frontmatter"`` (inverses materialised by
  :class:`~scout.kb.ontology.KnowledgeGraph`), the relationships note properties
  say (:mod:`scout.kb.note_properties`) with ``props.origin == "property"``, and
  body wikilinks aggregated per
  ``(src, dst)`` as ``LINKS_TO`` (plus ``CITES`` when ``dst`` is under
  ``knowledge-base/sources/``) with ``props.origin == "body"``.

**Privacy invariants:**

1. A reader for which :func:`~scout.kb.privacy.reads_any` is false (``agent:*``)
   touches no vault file and gets an empty graph.
2. The visible file set comes from :func:`~scout.kb.read.all_labels` (ruling R13),
   so engine plumbing (``.scout-state/``, ``.scout-logs/``, ``.claude/`` ...) is
   never exported.
3. Files the reader can't see are absent as nodes *and* any body link or
   ontology relationship targeting one is dropped rather than turned into an
   ``Unresolved`` placeholder (which would leak the hidden note's name or slug).
   That is most of a vault for the narrowed readers (``elsewhere``,
   ``delegate:<id>``), and an agent's unaccepted notes for ``autonomous``.
   Ambiguity flags count visible candidate notes only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.kb.ontology import KnowledgeGraph
from scout.kb.privacy import FULL_READERS, Label, load_policy, reads_any, visible_to
from scout.kb.unaccepted import names_one, unaccepted_keys
from scout.kb.wikilinks import (  # noqa: F401 (re-exported: the export's callers import them from here)
    HEADING_RE,
    ISSUE_ID_RE,
    MEMORY_SLUG_RE,
    WIKILINK_RE,
    LinkAggregate,
    body_links,
    is_ambiguous,
    norm_target,
    path_keys_for_attachment,
    path_keys_for_md,
    resolve_target,
    split_target,
    stem_keys,
    strip_code,
)
from scout.kb.wikilinks import frontmatter_head_info as _frontmatter_head_info

_REL_TYPE_RE = re.compile(r"[^A-Za-z0-9]+")


@dataclass
class PropertyGraph:
    """In-memory representation of the exported property graph."""

    meta: dict[str, Any]
    nodes: dict[str, dict[str, Any]]
    edges: list[dict[str, Any]]
    labels: list[Mapping[str, Any]]
    entity_keys: dict[str, str]


def layer_of(rel: str) -> str:
    """Classify a vault-relative note path into its architectural layer."""
    parts = rel.split("/")
    if parts[0] != "knowledge-base":
        base = parts[0][:-3] if len(parts) == 1 and parts[0].endswith(".md") else parts[0]
        return f"vault:{base}"
    if len(parts) == 2:
        return "kb-root"
    if "/knowledge/" in rel:
        return "knowledge"
    stem = parts[-1][:-3] if parts[-1].endswith(".md") else parts[-1]
    if len(parts) >= 3 and stem == parts[-2]:
        return "front-page"
    return parts[1]


def _git_head_sha(vault: Path) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(vault), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except OSError:
        return ""


def _cypher_type(rel_type: str) -> str:
    return _REL_TYPE_RE.sub("_", rel_type).strip("_").upper() or "RELATED_TO"


def _pascal_label(entity_type: str) -> str:
    parts = [p.capitalize() for p in _REL_TYPE_RE.split(entity_type.strip()) if p]
    return "".join(parts) or "Untyped"


def build_property_graph(
    vault: Path,
    reader: str,
    *,
    graph: KnowledgeGraph | None = None,
    kb_root: str | None = None,
    schema: str | None = None,
    include_body: bool = False,
    body_scope: str = "knowledge-base/",
) -> PropertyGraph:
    """Compile ``vault`` as seen by ``reader`` into a :class:`PropertyGraph`."""
    from scout.kb.read import all_labels, load_graph

    if not reads_any(reader):
        empty_meta = {
            "kind": "meta",
            "reader": reader,
            "sha": "",
            "nodes": 0,
            "notes": 0,
            "entities": 0,
            "edges": 0,
            "ontology_edges": 0,
            "property_edges": 0,
            "body_edges": 0,
            "buckets": {},
        }
        return PropertyGraph(meta=empty_meta, nodes={}, edges=[], labels=[], entity_keys={})

    root = vault.resolve()
    ont_graph = graph if graph is not None else load_graph(root, reader, kb_root, schema)
    policy = load_policy(root)
    file_labels: dict[str, Label] = all_labels(root, policy)

    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    returned_labels: list[Mapping[str, Any]] = []
    texts: dict[str, str] = {}

    visible_md_index: dict[str, str] = {}
    visible_att_index: dict[str, str] = {}
    hidden_keys: set[str] = set(unaccepted_keys(root, reader, policy))
    stem_candidates: dict[str, set[str]] = defaultdict(set)

    for rel, lbl in sorted(file_labels.items()):
        is_vis = visible_to(lbl, reader, policy)
        full_path = root / rel
        if rel.endswith(".md"):
            try:
                raw_bytes = full_path.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw_bytes:
                continue
            raw_text = raw_bytes.decode("utf-8", errors="replace")
            fm_props, fm_names = _frontmatter_head_info(raw_text)
            if not is_vis:
                hidden_keys.update(path_keys_for_md(rel, fm_names))
                continue

            texts[rel] = raw_text
            lbl_json = lbl.to_json()
            returned_labels.append(lbl_json)
            stem = os.path.basename(rel)[:-3]
            props: dict[str, Any] = {
                "path": rel,
                "stem": stem,
                "layer": layer_of(rel),
                "bytes": len(raw_bytes),
                "sha": hashlib.sha256(raw_bytes).hexdigest()[:16],
                **fm_props,
            }
            if include_body and (not body_scope or rel.startswith(body_scope)):
                props["body"] = raw_text
            nodes[rel] = {
                "kind": "node",
                "key": rel,
                "labels": ["Note"],
                "props": props,
                "_label": lbl_json,
            }
            for k in path_keys_for_md(rel, fm_names):
                visible_md_index.setdefault(k, rel)
            for sk in stem_keys(rel):
                stem_candidates[sk].add(rel)
        else:
            if not is_vis:
                hidden_keys.update(path_keys_for_attachment(rel))
            else:
                for k in path_keys_for_attachment(rel):
                    visible_att_index.setdefault(k, rel)

    # Enrich Note nodes with KnowledgeGraph entities
    entity_keys: dict[str, str] = {}
    for ename, ent in sorted(ont_graph.entities.items()):
        src_path = ent.get("_source_path", "")
        rel_key = (ent.get("_label") or {}).get("path") or (
            os.path.relpath(src_path, root).replace(os.sep, "/") if src_path else ""
        )
        node = nodes.get(rel_key)
        if node is None:
            continue
        etype = str(ent.get("type", "")).strip()
        type_label = _pascal_label(etype)
        node["labels"] = sorted(set(node["labels"]) | {"Entity", type_label})
        node["props"]["name"] = ename
        node["props"]["entity_type"] = etype
        for prop_key in ("status", "domain", "deadline", "priority"):
            if prop_key in ent and ent[prop_key] is not None and not isinstance(ent[prop_key], (dict, list)):
                node["props"][prop_key] = str(ent[prop_key])
        node["_entity"] = dict(ent)
        entity_keys[ename] = rel_key

    for rel, note in ont_graph.notes.items():
        if rel in nodes:
            nodes[rel]["props"]["note_type"] = note["type"]
            nodes[rel]["props"]["status"] = note["status"]

    def placeholder(label: str, target: str) -> str:
        pkey = f"{label.lower()}:{target}"
        if pkey not in nodes:
            nodes[pkey] = {
                "kind": "node",
                "key": pkey,
                "labels": [label],
                "props": {"target": target},
            }
        return pkey

    # Ontology edges (inverses already expanded by KnowledgeGraph.load)
    ont_edge_count = 0
    for r in ont_graph.relationships:
        src_name, dst_name, rel_type = r["source"], r["target"], r["type"]
        src_key = entity_keys.get(src_name)
        dst_key = entity_keys.get(dst_name)
        if reader not in FULL_READERS and (src_key is None or dst_key is None):
            continue
        if any(
            key is None and names_one(name, hidden_keys) for key, name in ((src_key, src_name), (dst_key, dst_name))
        ):
            continue
        resolved_src = src_key if src_key is not None else placeholder("Unresolved", src_name)
        resolved_dst = dst_key if dst_key is not None else placeholder("Unresolved", dst_name)
        edges.append(
            {
                "kind": "edge",
                "src": resolved_src,
                "dst": resolved_dst,
                "type": _cypher_type(rel_type),
                "props": {"origin": "frontmatter", "ontology_type": rel_type},
            }
        )
        ont_edge_count += 1

    # Relationships from note properties: both ends are entities or notes of this reader's graph
    property_edge_count = 0
    for r in ont_graph.note_relationships:
        ends = [entity_keys.get(r[end], r[end]) for end in ("source", "target")]
        if any(end not in nodes for end in ends):
            continue
        edges.append(
            {
                "kind": "edge",
                "src": ends[0],
                "dst": ends[1],
                "type": _cypher_type(r["type"]),
                "props": {"origin": "property", "ontology_type": r["type"]},
            }
        )
        property_edge_count += 1

    # Body wikilink edges
    buckets: Counter[str] = Counter()
    agg: dict[tuple[str, str], LinkAggregate] = {}

    def md_owner(key: str) -> str | None:
        return visible_md_index.get(key)

    def att_owner(key: str) -> str | None:
        return visible_att_index.get(key)

    def stems(key: str) -> set[str]:
        return stem_candidates.get(key, set())

    for rel, raw_text in texts.items():
        for link in body_links(raw_text):
            target = link.target
            if not target:
                buckets["anchor-only"] += 1
                continue

            norm_t = norm_target(target)
            md_hit = resolve_target(target, md_owner)
            att_hit = None if md_hit else resolve_target(target, att_owner)

            ambiguous = False
            if md_hit is not None:
                buckets["resolved"] += 1
                dst_key = md_hit
                ambiguous = is_ambiguous(target, stems)
            elif att_hit is not None:
                buckets["resolved"] += 1
                dst_key = placeholder("Attachment", att_hit)
            elif target in hidden_keys or (norm_t and norm_t in hidden_keys):
                # Dropped without a trace: not even a count, which would tell a restricted
                # reader how much of the vault is hidden from it.
                continue
            elif ISSUE_ID_RE.match(target):
                buckets["issue-id-convention"] += 1
                dst_key = placeholder("IssueRef", target)
            elif MEMORY_SLUG_RE.match(target):
                buckets["memory-slug"] += 1
                dst_key = placeholder("MemorySlug", target)
            else:
                buckets["real"] += 1
                dst_key = placeholder("Unresolved", target)

            agg.setdefault((rel, dst_key), LinkAggregate()).add(link.line, link.section, ambiguous)

    body_edge_count = 0
    for (src_rel, dst_key), link_agg in sorted(agg.items(), key=lambda kv: kv[0]):
        rec = link_agg.to_json()
        edges.append(
            {
                "kind": "edge",
                "src": src_rel,
                "dst": dst_key,
                "type": "LINKS_TO",
                "props": {"origin": "body", **rec},
            }
        )
        body_edge_count += 1
        if dst_key.startswith("knowledge-base/sources/"):
            edges.append(
                {
                    "kind": "edge",
                    "src": src_rel,
                    "dst": dst_key,
                    "type": "CITES",
                    "props": {"origin": "body", "count": rec["count"]},
                }
            )
            body_edge_count += 1

    meta: dict[str, Any] = {
        "kind": "meta",
        "reader": reader,
        "sha": _git_head_sha(root),
        "nodes": len(nodes),
        "notes": len(texts),
        "entities": len(entity_keys),
        "edges": len(edges),
        "ontology_edges": ont_edge_count,
        "property_edges": property_edge_count,
        "body_edges": body_edge_count,
        "buckets": dict(buckets),
    }
    return PropertyGraph(
        meta=meta,
        nodes=nodes,
        edges=edges,
        labels=returned_labels,
        entity_keys=entity_keys,
    )


def format_jsonl(pg: PropertyGraph) -> str:
    """Serialize a :class:`PropertyGraph` as canonical newline-delimited JSON."""
    lines: list[str] = [json.dumps(pg.meta, ensure_ascii=False, default=str)]
    for node in pg.nodes.values():
        pub_node = {k: v for k, v in node.items() if not k.startswith("_") or k == "_label"}
        lines.append(json.dumps(pub_node, ensure_ascii=False, default=str))
    for edge in pg.edges:
        lines.append(json.dumps(edge, ensure_ascii=False, default=str))
    return "\n".join(lines)
