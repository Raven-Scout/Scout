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

from typing import Any

import yaml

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


class NoMergeLoader(yaml.SafeLoader):
    """``SafeLoader`` that refuses a document holding a merge key, before it builds anything."""

    def get_single_node(self) -> yaml.Node | None:
        root = super().get_single_node()
        if (key := merge_key(root)) is not None:
            raise MergeKeyError(key)
        return root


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
