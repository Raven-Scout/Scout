"""How a note's header may nest: at most 49 lists or maps deep, never inside itself, and no list or map as a key.

A header that breaks one of these is unparseable, so the note is private. The corpus (``test_privacy_corpus.py``)
pins labels on each side of each limit; here are the counting rule, its cost, and that the answer doesn't depend
on the interpreter's stack.
"""

from __future__ import annotations

import sys
from typing import Any

import pytest
import yaml

from scout.kb.privacy import classify, load_config_yaml, load_frontmatter_yaml, load_policy
from scout.yaml_safe import MAX_HEADER_DEPTH, HeaderLoader, HeaderShapeError, load_yaml

NOTE = "knowledge-base/topics/misc/plain.md"


def _flow(lists: int, inner: str = "x") -> str:
    return f"k: {'[' * lists}{inner}{']' * lists}"


def _flow_maps(maps: int, inner: str = "x") -> str:
    return f"k: {'{a: ' * maps}{inner}{'}' * maps}"


def _block_maps(maps: int, inner: str = "x") -> str:
    return "k:" + "".join(f"\n{' ' * i}a:" for i in range(1, maps + 1)) + f" {inner}"


def _block_lists(lists: int, inner: str = "x") -> str:
    return "k:\n " + "- " * lists + inner


def _mixed(levels: int, inner: str = "x") -> str:
    """Block maps and lists in turn, flow maps and lists below them."""
    outer, flow = levels // 2, levels - levels // 2
    text = "k:"
    for i in range(outer):
        text += f"\n{'  ' * (i + 1)}" + ("a:" if i % 2 else "-")
    opened = ["[" if i % 2 else "{a: " for i in range(flow)]
    closed = "".join("]" if o == "[" else "}" for o in reversed(opened))
    return f"{text} {''.join(opened)}{inner}{closed}"


STYLES = [_flow, _flow_maps, _block_maps, _block_lists, _mixed]


def _visibility(body: str) -> tuple[str, tuple[str, ...]]:
    text = f"---\nname: Widget\nvisibility: normal\n{body}\n---\n# Note\n"
    label = classify(NOTE, text, load_policy(None))
    return label.visibility, label.warnings


READS = ("normal", ())
REFUSED = ("private", ("frontmatter-unparseable",))


def _depth(value: Any) -> int:
    """Levels of a built value, the header's own map being 1."""
    if isinstance(value, dict):
        return 1 + max((_depth(v) for v in value.values()), default=0)
    if isinstance(value, list):
        return 1 + max((_depth(v) for v in value), default=0)
    return 0


@pytest.mark.parametrize("style", STYLES)
def test_49_levels_read_and_50_do_not_in_any_style(style: Any) -> None:
    under = MAX_HEADER_DEPTH - 1  # the header's own map is a level too
    at_limit = load_frontmatter_yaml(style(under))
    assert _depth(at_limit) == MAX_HEADER_DEPTH == 49
    assert at_limit == yaml.safe_load(style(under))
    assert _visibility(style(under)) == READS
    assert yaml.safe_load(style(under + 1))  # PyYAML itself still reads it
    with pytest.raises(HeaderShapeError, match="more than 49 deep"):
        load_frontmatter_yaml(style(under + 1))
    assert _visibility(style(under + 1)) == REFUSED


def test_an_empty_list_or_map_is_a_level_and_siblings_are_not() -> None:
    assert _visibility(_flow(48, "")) == READS and _visibility(_flow(49, "")) == REFUSED
    assert _visibility(_flow_maps(47, "{}")) == READS and _visibility(_flow_maps(48, "{}")) == REFUSED
    wide = "k: [" + ", ".join(["[[x]]"] * 200) + "]\n" + "\n".join(f"k{i}: {{a: [x]}}" for i in range(200))
    assert _visibility(wide) == READS
    # Back up and down again: the level counts from where a list is, not from the deepest one before it.
    assert _visibility(f"{_flow(48)}\nj: [{'[' * 47}x{']' * 47}, {'[' * 47}x{']' * 47}]") == READS


def test_an_alias_counts_as_what_it_repeats_where_it_is_used() -> None:
    assert _visibility("a: &a x\n" + _flow(48, "*a")) == READS  # a plain value adds nothing
    assert _visibility("a: &a [x]\n" + _flow(47, "*a")) == READS
    assert _visibility("a: &a [x]\n" + _flow(48, "*a")) == REFUSED
    assert _visibility("a: &a [[x], {b: [x]}]\n" + _flow(45, "*a")) == READS
    assert _visibility("a: &a [[x], {b: [x]}]\n" + _flow(46, "*a")) == REFUSED
    # The anchor sits deep, and spans only what is inside it.
    deep = "a: " + "[" * 40 + "&a [x]" + "]" * 40
    assert _visibility(f"{deep}\n{_flow(47, '*a')}") == READS and _visibility(f"{deep}\n{_flow(48, '*a')}") == REFUSED


def _chain(links: int) -> str:
    return "a0: &a0 [x]\n" + "\n".join(f"a{i}: &a{i} [*a{i - 1}]" for i in range(1, links))


def test_a_chain_of_aliases_is_as_deep_as_it_unfolds() -> None:
    assert _visibility(_chain(48)) == READS and _visibility(_chain(49)) == REFUSED
    assert _visibility(_chain(5000)) == REFUSED


@pytest.mark.parametrize(
    "body",
    [
        "k: &a [*a]",
        "k: &a {b: *a}",
        "k: &a\n  - b: [1, *a]",
        "k: &a [1, &b {c: [*b]}]",
        "k: &a [1, &b [2], *b, {c: *a}]",
    ],
)
def test_a_header_that_contains_itself_is_refused(body: str) -> None:
    assert yaml.safe_load(body)
    with pytest.raises(HeaderShapeError, match="contains itself"):
        load_frontmatter_yaml(body)
    assert _visibility(body) == REFUSED


def test_an_anchor_on_the_whole_header_is_no_way_round() -> None:
    label = classify(NOTE, "---\n&a\nvisibility: normal\nk: *a\n---\n", load_policy(None))
    assert (label.visibility, label.warnings) == REFUSED
    assert classify(NOTE, "---\n&a\nvisibility: normal\nk: 1\n---\n", load_policy(None)).visibility == "normal"


@pytest.mark.parametrize(
    "body",
    [
        "a: &a [1, 2]\nb: *a\nc: [*a, *a, {d: *a}]",
        "a: &a {x: &b [1]}\nb: *b\nc: *a",
        "a: &a x\n*a : 1\nb: {*a : [*a]}",
        "a: &a [1]\nb: [" + ", ".join(["*a"] * 500) + "]",
        "k: !!omap [a: 1, b: [2]]",
        "k: !!pairs [a: 1, a: {b: 2}]",
        "k: !!set {a, b}",
    ],
)
def test_aliases_and_tagged_lists_with_plain_keys_read_as_before(body: str) -> None:
    assert load_frontmatter_yaml(body) == yaml.safe_load(body)
    assert _visibility(body) == READS


@pytest.mark.parametrize(
    "body",
    [
        "? [a, b]\n: 1",
        "{a: 1}: 2",
        "k: {[]: 1}",
        "k: [{{}: 1}]",
        "k: !!pairs [[a]: 1]",
        "k: !!omap [{a: 1}: 1]",
        "k: !!set {? [a]}",
        "a: &a [1]\n*a : 2",
        "a: &a [1]\nk: !!pairs [*a : 1]",
    ],
)
def test_a_list_or_map_as_a_key_is_refused(body: str) -> None:
    with pytest.raises(HeaderShapeError, match="as a key"):
        load_frontmatter_yaml(body)
    assert _visibility(body) == REFUSED


def test_an_anchor_defined_twice_is_refused() -> None:
    assert _visibility("a: &x 1\nb: &x 2") == REFUSED
    assert _visibility("a: &x [1]\nb: &x [2]\nc: *x") == REFUSED


def test_doubling_aliases_cost_one_step_each(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each alias pair repeats the one before twice, 2**45 values unfolded. Counted in nodes composed, not seconds."""
    steps = 0
    compose = HeaderLoader.compose_node

    def counted(self: HeaderLoader, parent: Any, index: Any) -> Any:
        nonlocal steps
        steps += 1
        return compose(self, parent, index)

    monkeypatch.setattr(HeaderLoader, "compose_node", counted)

    def work(levels: int) -> int:
        nonlocal steps
        steps = 0
        body = "a0: &a0 [x]\n" + "\n".join(f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]" for i in range(1, levels))
        assert _visibility(body) == READS
        return steps

    twenty, forty = work(20), work(40)
    assert forty - twenty == 20 * 4  # a key, a list and two aliases a level
    assert work(48) - forty == 8 * 4


@pytest.mark.parametrize("style", [_flow, _flow_maps, _block_lists])
def test_the_answer_does_not_depend_on_the_recursion_limit(style: Any) -> None:
    """A header at the limit reads and any deeper one is refused for its depth, on a short stack and a long one."""
    before = sys.getrecursionlimit()
    try:
        for limit in (before, 50_000):
            sys.setrecursionlimit(limit)
            assert _visibility(style(48)) == READS
            for levels in (49, 300, 5000):
                with pytest.raises(HeaderShapeError, match="more than 49 deep"):
                    load_frontmatter_yaml(style(levels))
    finally:
        sys.setrecursionlimit(before)


def test_other_files_are_read_as_before() -> None:
    """Only a note's header is held to this: ``scout-config.yaml`` and the rest keep their loaders."""
    for load in (load_yaml, load_config_yaml):
        assert _depth(load(_flow(60))) == 61
        assert load("k: &a [*a]")["k"]
        assert load("k: !!pairs [[a]: 1]")["k"] == [(["a"], 1)]


def test_the_message_names_the_place_and_not_the_text() -> None:
    with pytest.raises(HeaderShapeError) as e:
        load_frontmatter_yaml("name: Widget\nk: &CANARY [*CANARY]")
    assert e.value.problem_mark is not None and e.value.problem_mark.line == 1
    assert "CANARY" not in str(e.value.problem)
