"""``yaml.safe_load`` that only ever raises ``yaml.YAMLError``, for text a person can get wrong.

PyYAML's constructors let plain exceptions out on text it scanned without
complaint: ``ValueError`` (``date: 2026-13-45``, ``n: 0x_``), ``KeyError``
(``!!bool foo``), ``IndexError`` (``!!int ""``), ``AttributeError``
(``!!timestamp foo``), ``OverflowError`` (``"\\U99999999"``) and
``RecursionError`` (deep nesting). Each just means the text doesn't parse, so
the callers' ``except yaml.YAMLError`` handlers cover them all.

Standing alone so ``scout.config`` can use it: ``scout.kb.privacy`` imports
``scout.config`` through ``scout.kb.lint_config``.

Everything here uses PyYAML's pure-Python loader on purpose, never libyaml's C
loader, though that one is about ten times faster (#925). The two do not parse
the same language: a tab after a colon, a comment right after a block-scalar
header and a U+FEFF on its own line load with libyaml and are errors here; a
lone surrogate escape, a U+FEFF opening a line and an empty explicit key in a
flow sequence are the other way round. Privacy labels are defined as what the
pure loader gives (ruling R15c, ``scout.kb.privacy.load_frontmatter_yaml``;
``tests/unit/test_privacy_corpus.py`` refuses any engine module that names a
libyaml loader), and the rest of the engine reads the same files with
``yaml.safe_load``, so a faster default here would make two readers disagree
about whether one file loads. Where parsing costs too much, cache the parse
instead: ``scout.config`` keeps each config file's for the life of the process,
and ``scout.kb.read`` keeps frontmatter in the privacy index.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator
from typing import Any

import yaml
from yaml.reader import Reader

_KEY_TAGS = ("tag:yaml.org,2002:str", "tag:yaml.org,2002:value")  # what safe_load builds to a plain str
_MERGE_TAG = "tag:yaml.org,2002:merge"


class YAMLValueError(yaml.YAMLError):
    """YAML that scans but holds a value PyYAML can't build. Names the cause, never the text."""


class MergeKeyError(yaml.MarkedYAMLError):
    """A YAML merge key (``<<:``) where none is accepted: PyYAML releases resolve some of them differently."""

    def __init__(self, node: yaml.Node, problem: str | None = None) -> None:
        super().__init__(
            problem=problem or "uses a YAML merge key (<<), which YAML versions resolve differently",
            problem_mark=node.start_mark,
        )


def merge_key(root: yaml.Node | None) -> yaml.Node | None:
    """A merge key anywhere under a composed ``root`` (complex keys and aliased nodes included), or None.

    By tag, as the constructor finds one: a plain ``<<`` or an explicit ``!!merge``,
    never a quoted ``"<<"``. Each node is visited once, however many aliases reach it.
    """
    seen: set[int] = set()  # ids of nodes the tree under ``root`` keeps alive
    todo = [root]
    while todo:
        node = todo.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if key.tag == _MERGE_TAG:
                    return key
                todo += (key, value)
        elif isinstance(node, yaml.SequenceNode):
            todo += node.value
    return None


class HeaderShapeError(yaml.MarkedYAMLError):
    """A note's header :class:`HeaderLoader` refuses for how its lists and maps are nested."""

    def __init__(self, problem: str, event: yaml.Event) -> None:
        mark: Any = event.start_mark
        super().__init__(problem=problem, problem_mark=mark)


MAX_HEADER_DEPTH = 49


class HeaderLoader(yaml.SafeLoader):
    """``SafeLoader`` for a note's header. Before it builds anything it refuses one that holds a merge key, is
    nested more than :data:`MAX_HEADER_DEPTH` levels deep, contains itself, or uses a list or map as a key.

    The depth of a header, so that another reader can count it alike:

    - The header's own map is level 1. Each list or map inside another is one level deeper than the one it is
      in, in block or flow style, empty or not. A plain value adds no level.
    - An alias counts, at the place where it is used, as what it repeats: a list of plain values repeated inside
      level 5 reaches level 6. A long chain of anchors, each wrapping an alias to the one before, is that deep.
    - The header's depth is the deepest level reached.

    A list or map that holds an alias to itself, directly or through others, is refused at any depth. So is a map
    with a key that is a list or map, or an alias to one, wherever the map is (inside ``!!pairs``, ``!!omap`` and
    ``!!set`` too).

    Counted while composing, so nesting is refused before it can use up the interpreter's stack, and each
    anchor's depth is kept: an alias costs the same however much it repeats.
    """

    def __init__(self, stream: Any) -> None:
        super().__init__(stream)
        self._level = 0  # of the list or map being composed
        self._deepest = 0  # level reached inside it so far
        self._anchored: dict[str, int | None] = {}  # levels a finished list or map spans; None while it is open

    def _check_depth(self, level: int, event: yaml.Event) -> None:
        if level > MAX_HEADER_DEPTH:
            raise HeaderShapeError(f"nests lists or maps more than {MAX_HEADER_DEPTH} deep", event)

    def compose_node(self, parent: yaml.Node | None, index: Any) -> yaml.Node:
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent):
            node = super().compose_node(parent, index)  # refuses an anchor that isn't there
            if event.anchor not in self._anchored:  # it repeats a plain value
                return node
            spans = self._anchored[event.anchor]
            if spans is None:
                raise HeaderShapeError("contains itself through an alias", event)
            self._refuse_as_key(parent, index, event)
            self._check_depth(self._level + spans, event)
            self._deepest = max(self._deepest, self._level + spans)
            return node
        if not isinstance(event, yaml.CollectionStartEvent):
            return super().compose_node(parent, index)
        self._refuse_as_key(parent, index, event)
        level, outer = self._level + 1, self._deepest
        self._check_depth(level, event)
        self._level = self._deepest = level
        if event.anchor is not None:
            self._anchored[event.anchor] = None
        node = super().compose_node(parent, index)
        if event.anchor is not None:
            self._anchored[event.anchor] = self._deepest - level + 1
        self._level, self._deepest = level - 1, max(outer, self._deepest)
        return node

    @staticmethod
    def _refuse_as_key(parent: yaml.Node | None, index: Any, event: yaml.Event) -> None:
        if isinstance(parent, yaml.MappingNode) and index is None:  # a value comes with its key as ``index``
            raise HeaderShapeError("uses a list or map as a key", event)

    def get_single_node(self) -> yaml.Node | None:
        root = super().get_single_node()
        if (key := merge_key(root)) is not None:
            raise MergeKeyError(key)
        return root


class _Map:
    """One map of a header :func:`readable_fields` walks: the wanted keys' values, and what it merges in."""

    def __init__(self) -> None:
        self.fields: list[tuple[str, _Node]] = []
        self.merged: list[_Node] = []


class _List:
    def __init__(self) -> None:
        self.items: list[_Node] = []


_Node = _Map | _List | yaml.ScalarEvent | None  # None: an alias to an anchor that isn't there

MAX_READABLE_DEPTH = 500  # where readable_fields stops: PyYAML's scanner slows down with each open flow list


def readable_fields(text: str, keys: Collection[str], *, recover_lines: int | None = None) -> dict[str, list[Any]]:
    """The plain values the top-level ``keys`` of ``text`` hold, for a header that :class:`HeaderLoader` refuses or
    that isn't valid YAML: for each key, its value or the values of its list, from every place that sets it.

    **Only for hiding more**: what must not be named elsewhere, or where a note came from. It says less, and
    sometimes more, than the header would if it loaded, so nothing that lets a note out may read it.

    It walks the parser's events and builds nothing, so nesting, cycles and odd keys don't matter. An alias stands
    for the value, list or map it repeats, and a merge key (``<<``) brings in the merged map's keys. Lists and maps
    inside a value are left out. Where that reading stops, at the first error or :data:`MAX_READABLE_DEPTH` levels
    down, the rest is read one top-level key at a time (:func:`_key_chunks`), so an error costs no other key. A
    wanted key whose own value is what's wrong gives its text (:func:`_raw_values`). Only the first
    ``recover_lines`` lines (all by default) are read that way.
    """
    text = Reader.NON_PRINTABLE.sub("", text)  # one of these would refuse the whole text before the first event
    roots: list[_Node] = []
    anchors: dict[str, _Node] = {}
    stopped = _walk(text, keys, roots, anchors)
    found = _wanted(roots, keys)
    if stopped is None:
        if not roots or any(isinstance(root, _Map) for root in roots):
            return found
        stopped = 0  # it loads, but not as a map: ``name:Falcon`` is one plain value
    have = {name: {(type(v), str(v)) for v in values} for name, values in found.items()}
    for key, chunk in _key_chunks(text.split("\n")[:recover_lines], keys, stopped):
        if key not in keys and key != "<<" and "&" not in chunk:
            continue
        part: list[_Node] = []
        failed = _walk(chunk, keys, part, anchors) is not None
        more = _wanted(part, keys)
        if failed and key in keys:
            more[key] += _raw_values(chunk)
        for name, values in more.items():
            for value in values:
                if (type(value), str(value)) not in have[name]:
                    have[name].add((type(value), str(value)))
                    found[name].append(value)
    return found


def _walk(text: str, keys: Collection[str], roots: list[_Node], anchors: dict[str, _Node]) -> int | None:
    """Add the nodes of ``text`` to ``roots`` and its anchors to ``anchors``. None when all of it was read, else the
    0-based line of the last top-level key read: everything lost is there or after it."""
    reached = 0
    open_nodes: list[_Map | _List] = []
    waiting: list[tuple[_Node] | None] = []  # for each open node, the key read and not yet given its value

    def place(node: _Node) -> None:
        if not open_nodes:
            roots.append(node)
            return
        parent = open_nodes[-1]
        if isinstance(parent, _List):
            parent.items.append(node)
            return
        held = waiting[-1]
        if held is None:
            waiting[-1] = (node,)
            return
        waiting[-1] = None
        (key,) = held
        if isinstance(key, yaml.ScalarEvent):
            if key.value in keys:
                parent.fields.append((key.value, node))
            if key.value == "<<" or key.tag == _MERGE_TAG:
                parent.merged.append(node)

    try:
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if len(open_nodes) == 1 and waiting[-1] is None:
                mark: Any = event.start_mark
                reached = mark.line
            if isinstance(event, yaml.AliasEvent):
                place(anchors.get(event.anchor or ""))
            elif isinstance(event, yaml.CollectionEndEvent):
                open_nodes.pop()
                waiting.pop()
            elif isinstance(event, (yaml.ScalarEvent, yaml.CollectionStartEvent)):
                node: _Node
                if isinstance(event, yaml.ScalarEvent):
                    node = event
                else:
                    node = _Map() if isinstance(event, yaml.MappingStartEvent) else _List()
                if event.anchor is not None:
                    anchors[event.anchor] = node
                place(node)
                if isinstance(node, (_Map, _List)):
                    if len(open_nodes) >= MAX_READABLE_DEPTH:
                        return reached
                    open_nodes.append(node)
                    waiting.append(None)
    except Exception:  # noqa: BLE001 - whatever is wrong with the rest, what was read is kept
        return reached
    return None


def _wanted(roots: list[_Node], keys: Collection[str]) -> dict[str, list[Any]]:
    """The plain values ``keys`` hold in the maps of ``roots`` and in what those merge in."""
    loader = yaml.SafeLoader("")
    found: dict[str, list[Any]] = {key: [] for key in keys}
    seen: set[tuple[str, int]] = set()  # each list or map is read once per key, however many aliases reach it
    todo = roots[::-1]
    while todo:
        top = todo.pop()
        if not isinstance(top, _Map) or ("", id(top)) in seen:
            continue
        seen.add(("", id(top)))
        for key, value in top.fields:
            if (key, id(value)) in seen:
                continue
            seen.add((key, id(value)))
            items = value.items if isinstance(value, _List) else [value]
            found[key] += [_scalar(loader, item) for item in items if isinstance(item, yaml.ScalarEvent)]
        for merged in top.merged:
            if isinstance(merged, _List) and ("<<", id(merged)) not in seen:
                seen.add(("<<", id(merged)))
                todo += merged.items
            else:
                todo.append(merged)
    return found


# A key of at most 200 characters, so a long line can't make the match slow.
_KEY_LINE = re.compile(r"""(\s*)(?![-?]\s)(["']?)([^\s"'#\[\]{},][^"'#\[\]{},]{0,199}?)\2\s*:(.*)""")
_OPENS = re.compile(r"\s*(?:[&!]\S*(?:\s+|$))*(?:[\[{|>].*|#.*)?")  # a value that goes on, indented, on the next lines


def _key_chunks(lines: list[str], keys: Collection[str], first: int) -> Iterator[tuple[str, str]]:
    """``(key, its lines)`` for each top-level key of a broken header that reaches line ``first`` or a later one.

    By looking at the lines alone. A key indented under a key that already has a value is taken as a top-level one
    written too far in; under a key without one, as part of its value. ``name:Falcon``, without the space, counts as
    a key only for the wanted ``keys``.
    """
    key, indent, opens = "", 0, False
    chunk: list[str] = []
    for n, line in enumerate(lines):
        match = _KEY_LINE.match(line)
        if match is not None:
            space, _, name, rest = match.groups()
            named = name in keys or not rest or rest[0].isspace()
            if named and (not chunk or len(space) <= indent or not opens):
                if chunk and n > first:
                    yield key, "\n".join(chunk)
                key, indent, opens = name, len(space), _OPENS.fullmatch(rest) is not None
                chunk = [f"{name}: {rest.strip()}"]
                continue
        if chunk:
            chunk.append(line)
    if chunk:
        yield key, "\n".join(chunk)


def _raw_values(chunk: str) -> list[str]:
    """The text of one key's value that isn't valid YAML, cut into the values it was probably meant to hold."""
    head, *rest = chunk.split("\n")
    head = head.partition(":")[2].strip()
    body = [line.strip() for line in rest]
    if head.startswith("["):
        parts = " ".join([head, *body]).split(",")
    elif _OPENS.fullmatch(head):
        parts = [re.sub(r"^-\s+", "", line) for line in body]
        if parts == body:  # no list: one value over several lines
            parts.append(" ".join(body))
    else:
        parts = [head, " ".join([head, *body])]
    out: list[str] = []
    for part in parts:
        plain = re.sub(r"^(?:[&!]\S*\s+)+", "", part.strip().strip("[]").strip())
        if plain[:1] not in ("'", '"'):
            plain = re.split(r"(?:^|\s)#", plain)[0].strip()
        unquoted = plain.replace('"', "").strip(" '")
        out += [v for v in (plain, unquoted) if v and v not in out]
    return out


def _scalar(loader: yaml.SafeLoader, event: yaml.ScalarEvent) -> Any:
    """The value ``safe_load`` gives a plain value, or its text when it can't be built."""
    try:
        tag = event.tag
        if tag is None or tag == "!":
            tag = loader.resolve(yaml.ScalarNode, event.value, event.implicit)
        return loader.construct_object(yaml.ScalarNode(tag, event.value), deep=True)
    except Exception:  # noqa: BLE001 - as in load_yaml
        return event.value


def load_yaml(stream: Any, *, loader: type[yaml.SafeLoader] = yaml.SafeLoader) -> Any:
    """``yaml.safe_load`` (or ``loader``, a stricter ``SafeLoader``) raising only ``yaml.YAMLError``."""
    try:
        return yaml.load(stream, Loader=loader)  # noqa: S506 - SafeLoader or a subclass
    except yaml.YAMLError:
        raise
    except Exception as e:  # the list above is what PyYAML does today; callers must not depend on it staying complete
        raise YAMLValueError(type(e).__name__) from e


def load_yaml_key(text: str, key: str) -> Any:
    """One top-level key's value, built alone, so a bad value elsewhere in ``text`` doesn't take it down.

    None when ``text`` is empty or has no such key. Raises ``yaml.YAMLError`` when
    ``text`` doesn't scan or isn't a mapping, when that value can't be built, and
    when a merge key (``<<:``) could be supplying it.
    """
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
        if root is None:
            return None
        if not isinstance(root, yaml.MappingNode):
            raise YAMLValueError("not a mapping")
        found: yaml.Node | None = None
        for key_node, value_node in root.value:
            if key_node.tag == _MERGE_TAG:
                raise YAMLValueError("merge key")
            # A key tagged anything else (``!!null privacy:``) builds to something other than ``key``.
            if isinstance(key_node, yaml.ScalarNode) and key_node.value == key and key_node.tag in _KEY_TAGS:
                found = value_node  # the last one wins, as in safe_load
        return None if found is None else yaml.SafeLoader("").construct_document(found)
    except yaml.YAMLError:
        raise
    except Exception as e:  # as in load_yaml
        raise YAMLValueError(type(e).__name__) from e


def error_line(text: str) -> int | None:
    """The 1-based line of what keeps ``text`` from loading, or None when that can't be told.

    For a value that can't be built, the line its top-level key's value starts on.
    """
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.MarkedYAMLError as e:
        return e.problem_mark.line + 1 if e.problem_mark else None
    except Exception:  # noqa: BLE001 - a line number is a nicety; the caller has the error itself
        return None
    if not isinstance(root, yaml.MappingNode):
        return None
    for _key, value_node in root.value:
        try:
            yaml.SafeLoader("").construct_document(value_node)
        except Exception:  # noqa: BLE001 - this one is the value that can't be built
            return int(value_node.start_mark.line) + 1
    return None


def yaml_problem(error: yaml.YAMLError, text: str) -> str:
    """``error`` for a message: its cause and line, never the text, which YAML errors can quote."""
    if isinstance(error, MergeKeyError) and error.problem_mark:
        return f"line {error.problem_mark.line + 1}: {error.problem}"
    name = str(error) if isinstance(error, YAMLValueError) else type(error).__name__
    line = error_line(text)
    return f"{name} at line {line}" if line else name
