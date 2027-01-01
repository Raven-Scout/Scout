"""Typed relationships read from the properties notes already have.

An entity file (``name`` and ``type`` in its frontmatter) declares its relationships in a
``relationships:`` list. Most of a vault is not entity files: meeting and source notes, topic notes and
research say who took part and what they are about in plain properties (``participants:``, ``project:``,
``parent:``), as the write protocol tells runs to. The graph used to skip every such note.

:class:`~scout.kb.ontology.KnowledgeGraph` now also keeps them, apart from the entities:

- ``graph.notes``: each note with frontmatter that is not an entity, by vault-relative path, with its
  type (``kind``, else ``type``), its status and its privacy label;
- ``graph.note_relationships``: what the mapped properties of notes *and* entities say, with inverses,
  in the shape of ``graph.relationships``. An end is an entity's name or a note's path. A relationship
  the entity declares itself is not repeated.

``kb via``, the ranked walk and the property-graph export read them. Entity lookups (``kb entity``,
``query``, ``name-lookup``), ``kb related``, ``traverse``, ``path`` and ``kb validate`` do not: a note is
not an entity, and a participant nobody has a note for is not an error.

**The mapping** is the schema's ``graph.note_properties`` (property: relationship type), else
:data:`DEFAULT_NOTE_PROPERTIES`; ``{}`` turns this off. A value is a wikilink, several, or a bare name,
alone or in a list. It counts only when it names exactly one entity or note the reader sees: a
file name two notes share links nothing.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from scout.errors import KBSchemaError
from scout.kb.chain import status_text

DEFAULT_NOTE_PROPERTIES: Mapping[str, str] = {
    "participants": "attended_by",
    "attendees": "attended_by",
    "project": "about",
    "parent": "part_of",
    "related": "relates_to",
}
#: For a vault whose own ``schema.yaml`` predates these types; its schema's inverse wins.
DEFAULT_INVERSES: Mapping[str, str] = {
    "attended_by": "attends",
    "about": "referenced_by",
    "part_of": "has_part",
    "relates_to": "relates_to",
}
#: The packaged schema's entity types: a note is never one of them, whatever its vault's schema lists.
ENTITY_TYPES = frozenset(
    {
        "person",
        "pet",
        "project",
        "task",
        "recurring_task",
        "organization",
        "technology",
        "event",
        "design",
        "invoice-review",
        "invoice-line-item-review",
    }
)
#: The type of a note that says none of its own. In a ``kb via`` step it matches every note.
NOTE_TYPE = "note"
#: A parsed note that isn't an entity is this one key, holding what :func:`note_record` kept of it.
RECORD_KEY = "__scout_note__"

_LINK = re.compile(r"\[\[(.+?)]]")


def property_map(schema: Any, schema_path: str) -> dict[str, str]:
    """The schema's ``graph.note_properties``, else :data:`DEFAULT_NOTE_PROPERTIES`."""
    graph = schema.get("graph") if isinstance(schema, Mapping) else None
    if not isinstance(graph, Mapping) or graph.get("note_properties") is None:
        return dict(DEFAULT_NOTE_PROPERTIES)
    raw = graph["note_properties"]
    if not isinstance(raw, Mapping) or not all(
        isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip() for k, v in raw.items()
    ):
        raise KBSchemaError(
            f"KB schema at {schema_path}: graph.note_properties must map a property to a relationship type"
        )
    return {k.strip(): v.strip() for k, v in raw.items()}


def link_texts(value: Any) -> list[str]:
    """What a property's value names: the inside of each ``[[...]]``, else the text itself.

    An unquoted ``[[Ana Reyes]]`` is a list in a list to YAML, and reads as the link it was meant as.
    """
    out: list[str] = []
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, list):
            parts = [p for p in item if isinstance(p, str)]
            text = ", ".join(parts) if len(parts) == len(item) else ""
        else:
            text = item if isinstance(item, str) else ""
        found = _LINK.findall(text) or [text]
        out += [t.strip() for t in found if t.strip()]
    return out


def linked_values(frontmatter: Mapping[str, Any], props: Iterable[str]) -> dict[str, list[str]]:
    """``{property: what it names}`` for each of ``props`` that names something."""
    values = {p: link_texts(frontmatter.get(p)) for p in props}
    return {p: v for p, v in values.items() if v}


def note_record(frontmatter: Mapping[str, Any], props: Iterable[str]) -> dict[str, Any]:
    """All the graph keeps of a note that isn't an entity, under :data:`RECORD_KEY` (plain JSON values).

    ``props`` is recorded too, so a cached record made for another mapping is known to be stale.
    """
    wanted = sorted(props)
    kind = next((v for v in (frontmatter.get("kind"), frontmatter.get("type")) if isinstance(v, str) and v.strip()), "")
    return {
        RECORD_KEY: {
            "props": wanted,
            "type": kind.strip(),
            "status": status_text(frontmatter.get("status")),
            "values": linked_values(frontmatter, wanted),
        }
    }


def note_type(kind: str, entity_types: Iterable[Any]) -> str:
    """A note's type: its ``kind``, unless it has none or that is an entity type, in any case.

    Only an entity file makes an entity, so a note's ``type: Project`` doesn't pass for a project.
    """
    taken = ENTITY_TYPES | {str(t).lower() for t in entity_types}
    return NOTE_TYPE if not kind or kind.lower() in taken else kind


def is_record(parsed: Any) -> bool:
    return isinstance(parsed, dict) and isinstance(parsed.get(RECORD_KEY), dict)


def is_stale(parsed: Any, props: Iterable[str]) -> bool:
    """Whether a cached parse is a note record made for another mapping."""
    return is_record(parsed) and parsed[RECORD_KEY].get("props") != sorted(props)


class NoteLinks:
    """Which entity or note a property's link names, among those one reader's graph holds.

    ``entities`` maps each entity file's vault-relative path to the entity's name, and ``named`` gives the
    entity whose name or declared alias is exactly some text.
    """

    def __init__(
        self,
        notes: Iterable[str],
        entities: Mapping[str, str],
        kb_rel: str,
        entity_of: Callable[[str], str | None],
        named: Callable[[str], str | None],
    ) -> None:
        self._entity_of = entity_of
        self._named = named
        self._paths: dict[str, str] = {}
        stems: dict[str, set[str]] = {}
        prefix = f"{kb_rel}/"
        for rel, node in [*entities.items(), *((n, n) for n in notes)]:
            path = rel.removesuffix(".md")
            self._paths[path] = node
            self._paths[path.removeprefix(prefix)] = node
        for rel in notes:
            path = rel.removesuffix(".md")
            stems.setdefault(path.rsplit("/", 1)[-1], set()).add(rel)
        self._stems = {stem: next(iter(rels)) for stem, rels in stems.items() if len(rels) == 1}

    def resolve(self, text: str) -> str | None:
        """The entity name or note path ``text`` (a link's inside, or a bare name) names; None when none.

        An entity's exact name or alias comes first, so one with a ``/`` or ``#`` in it (``CI/CD``) is not
        cut up. Any other ``/`` makes it a path, from the vault or the KB root (not a part of one), that names
        the file there and nothing else: when the graph holds none (it has no frontmatter, or this reader
        can't see it), a namesake elsewhere would be a guess. Otherwise what the link
        points at wins over the words it shows: an entity as the graph resolves one, a note by its file
        name, and only then the shown words, as an entity's name.
        """
        link = text.partition("|")[0].strip()
        target = link.partition("#")[0].strip().removesuffix(".md")
        if not target:
            return None
        for exact in (text, link, target):
            if (name := self._named(exact)) is not None:
                return name
        if "/" in target:
            return self._paths.get(target)
        return self._entity_of(target) or self._stems.get(target) or self._entity_of(text)
