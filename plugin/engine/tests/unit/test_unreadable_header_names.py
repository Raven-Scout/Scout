"""A note whose header can't be loaded is private, and its names and its source are still kept from other notes.

``readable_fields`` reads the plain values such a header holds. What it finds may only hide more: the names other
notes may not mention, and the shared note this one was copied from. The label stays an unparseable header's.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
import yaml

from scout.kb import outbound
from scout.kb.lint_privacy import privacy_staged
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.privacy import classify, load_frontmatter_yaml, load_policy, protective_fields
from scout.kb.shared_reads import SharedRecord, shared_sources, source_note_records, source_values
from scout.yaml_safe import MAX_READABLE_DEPTH, readable_fields

from .privacy_vault_helpers import build_privacy_vault, git
from .test_delegate_mirror import _bare, _commit, _link, _show, vault  # noqa: F401 - a fixture

NAME, ALIAS, TITLE = "Falcon Quartz Deal", "Red Kite Plan", "Harbour Lantern Notes"
SOURCE = "shared:priya@example.com:knowledge-base/topics/plan.md"
FIELDS = f"name: {NAME}\naliases: [{ALIAS}]\ntitle: {TITLE}\nsource: {SOURCE}\nvisibility: private"

# Headers that can't be loaded, each still saying the same name, alias, title and source.
SHAPES = {
    "holds-itself": f"{FIELDS}\nself: &r [*r]",
    "holds-itself-first": f"self: &r [*r]\n{FIELDS}",
    "is-itself": f"&r\n{FIELDS}\nself: *r",
    "list-as-key": f"k: !!pairs [[a]: 1]\n{FIELDS}",
    "map-as-key": f"? {{a: 1}}\n: 2\n{FIELDS}",
    "fifty-levels": f"k: {'[' * 50}{']' * 50}\n{FIELDS}",
    "merge-key": f"b: &b {{x: 1}}\n<<: *b\n{FIELDS}",
    "names-merged-in": f"b: &b {{name: {NAME}, aliases: [{ALIAS}], title: {TITLE}, source: '{SOURCE}'}}\n<<: *b",
    "names-merged-in-from-a-list": (
        f"b: &b {{name: {NAME}, aliases: [{ALIAS}]}}\nc: &c {{<<: *b, title: {TITLE}}}\n"
        f"<<: [*c, {{source: '{SOURCE}'}}]"
    ),
    "names-by-alias": (
        f"x: [&n {NAME}, &t {TITLE}, &s '{SOURCE}']\ny: {{z: &l [{ALIAS}]}}\nself: &r [*r]\n"
        "name: *n\naliases: *l\ntitle: *t\nsource: [*s]"
    ),
    "broken-after": f"{FIELDS}\nx: [1, 2\ny: 'open",
    "never-closed-quote": f'{FIELDS}\nx: "open',
    "colon-in-a-value": f"{FIELDS}\nx: one: two",
    "no-such-anchor": f"{FIELDS}\nx: *gone",
    "control-character": f"{FIELDS}\nx: a\x07b",
    "impossible-date": f"{FIELDS}\nday: 2026-13-45",
}
SHAPED = pytest.mark.parametrize("header", list(SHAPES.values()), ids=list(SHAPES))
REL = "knowledge-base/topics/misc/n1.md"
PATHS = ("knowledge-base/topics/misc/n1", "topics/misc/n1", "misc/n1")  # what a name as short as n1 matches by
OTHER = "knowledge-base/topics/misc/calls.md"


def _note(header: str, body: str = "Body text.\n") -> str:
    return f"---\n{header}\n---\n{body}"


@SHAPED
def test_the_header_cant_be_loaded_and_the_note_is_private(header: str) -> None:
    with pytest.raises(yaml.YAMLError):
        load_frontmatter_yaml(header)
    label = classify(REL, _note(header.replace("visibility: private", "visibility: normal")), load_policy(None))
    assert (label.visibility, label.visibility_source, label.federation_scope) == ("private", "forced", "none")


# ----- outbound ---------------------------------------------------------------------------


@SHAPED
def test_its_names_are_private_terms(header: str) -> None:
    note = outbound.note_from_text(REL, _note(header))
    assert set(note.terms) == {NAME, ALIAS, TITLE, *PATHS}
    terms = outbound.terms_of([note])
    text = f"Call about the {NAME}.\nNothing here.\nthe {ALIAS.upper()}\n[[{TITLE}]]\n"
    assert outbound.find_mentions(text, terms, allow_markers=False) == [1, 3, 4]


@SHAPED
def test_a_send_naming_it_is_refused(tmp_path: Path, header: str) -> None:
    clear_frontmatter_cache()
    outbound.clear_cache()
    root = build_privacy_vault(tmp_path)
    (root / REL).write_text(_note(header), encoding="utf-8")
    terms = outbound.private_terms(root, load_policy(root))
    assert outbound.find_mentions(f"About the {NAME}", terms, allow_markers=False) == [1]


def test_what_a_header_that_loads_would_leave_out_stays_out() -> None:
    loads = (
        "name: null\ntitle:\naliases: [~, true, 2026-01-02, [Deep Name Here], {a: Other Name Here}]\n"
        "x: {name: In X Only}"
    )
    assert outbound.note_from_text(REL, _note(loads)).terms == PATHS
    assert outbound.note_from_text(REL, _note(f"{loads}\nself: &r [*r]")).terms == PATHS


@pytest.mark.parametrize("kind", ["person", "topic"])
def test_a_one_word_name_is_a_term_where_it_is_one_in_a_header_that_loads(kind: str) -> None:
    header = f"name: Harbor\naliases: Plan\ntype: {kind}"
    loaded = outbound.note_from_text(REL, _note(header)).terms
    assert outbound.note_from_text(REL, _note(f"{header}\nself: &r [*r]")).terms == loaded


def test_an_agents_note_names_nothing_until_the_owner_promotes_it() -> None:
    rel = "knowledge-base/from-agents/grok-personal/n1.md"
    for header in ("name: Falcon Quartz Deal", "name: Falcon Quartz Deal\nself: &r [*r]"):
        assert outbound.note_from_text(rel, _note(header)).terms == outbound.note_from_text(rel, _note("x: 1")).terms
        promoted = outbound.note_from_text(rel, _note(f"{header}\npromoted_from: delegate:grok-personal"))
        assert NAME in promoted.terms


def test_a_header_that_never_closes_is_read_as_far_as_it_goes() -> None:
    text = f"---\nname: {NAME}\nsource: {SOURCE}\n\n# Notes\n\nText: with: colons\n"
    assert classify(REL, text, load_policy(None)).visibility == "private"
    assert outbound.note_from_text(REL, text).terms == (NAME, *PATHS)
    assert source_values(text) == [SOURCE]


def test_past_an_error_a_header_that_never_closes_is_read_up_to_a_blank_line() -> None:
    text = f"---\nx: one: two\nname: {NAME}\nsource: {SOURCE}\n\ntitle: Words Of The Body\n"
    terms = outbound.note_from_text(REL, text).terms
    assert NAME in terms and "Words Of The Body" not in terms
    assert source_values(text) == [SOURCE]


@pytest.mark.parametrize("text", [None, "", "# Note\n\nname: Falcon Quartz\n", "---\n---\n", "---\n- a\n- b\n---\n"])
def test_a_note_without_a_header_map_says_nothing(text: str | None) -> None:
    assert protective_fields(text, ("name", "source")) == {"name": [], "source": []}
    assert source_values(text) == []


# ----- a delegate's mirror ----------------------------------------------------------------


@SHAPED
def test_a_mirror_leaves_out_the_lines_that_name_it(vault: Path, tmp_path: Path, header: str) -> None:  # noqa: F811
    _commit(vault, REL, _note(header), "a private note")
    body = f"First line.\nCall about the {NAME}.\nAnd {ALIAS}, and {TITLE}.\nLast line.\n"
    _commit(vault, OTHER, _note("title: Calls", body), "calls")
    bare = _bare(tmp_path, "grok")
    _link(vault, "grok-personal", bare)
    shown = _show(bare, OTHER)
    assert "First line." in shown and "Last line." in shown
    assert not [term for term in (NAME, ALIAS, TITLE) if term in shown]


# ----- where it came from -----------------------------------------------------------------


@SHAPED
def test_it_still_says_which_shared_note_it_came_from(tmp_path: Path, header: str) -> None:
    assert shared_sources(_note(header)) == [SOURCE]
    (tmp_path / "n1.md").write_text(_note(header, "Some words of the shared note.\n"), encoding="utf-8")
    (record,) = source_note_records(tmp_path, ["n1.md"])
    assert isinstance(record, SharedRecord)
    assert (record.owner, record.path) == ("priya@example.com", "knowledge-base/topics/plan.md")


@SHAPED
def test_the_lint_refuses_it_in_a_shared_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, header: str) -> None:
    for name in ("SCOUT_DATA_DIR", "SCOUT_MODE", "SCOUT_READER"):
        monkeypatch.delenv(name, raising=False)
    clear_frontmatter_cache()
    outbound.clear_cache()
    repo = build_privacy_vault(tmp_path)
    rel = "drafts/widget-risks.md"
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(_note(header), encoding="utf-8")
    git(repo, "add", "--", rel)
    found = [(f.path, f.check, f.blocking) for f in privacy_staged(repo, env={})]
    assert (rel, "shared-source-reshared", True) in found


# ----- the reader itself ------------------------------------------------------------------


def test_every_place_that_sets_a_key_counts() -> None:
    text = "name: One\nname: Two\n<<: {name: Three}\n&k title: x\n*k : y\nself: &r [*r]"
    assert readable_fields(text, ("name", "title")) == {"name": ["One", "Two", "Three"], "title": ["x", "y"]}


def test_a_list_with_an_error_in_it_keeps_every_item() -> None:
    found = readable_fields("aliases:\n  - One\n  - @two\n  - 'Three\n  - Four", ("aliases",))["aliases"]
    assert {"One", "@two", "Three", "Four"} <= set(found)
    found = readable_fields("title: Two\naliases: [One, 'Red', Three Four\nname: Five", ("aliases", "name"))
    assert {"One", "Red", "Three Four"} <= set(found["aliases"]) and found["name"] == ["Five"]


# One line that isn't valid YAML, put before, between and after the others below.
BROKEN = [
    "x: one: two",
    "x: @home",
    "x: `code`",
    "x: %a",
    'x: "open',
    "x: 'open",
    "x: [1, 2",
    "x: {a: [}",
    "x: a\n  b: c",
    "x: 1\n    y: 2",
    "just words",
    "x:\ta: b",
    "x: *",
    "]",
]


@pytest.mark.parametrize("broken", BROKEN)
@pytest.mark.parametrize("listed", [f"aliases: [{ALIAS}]", f"aliases:\n- {ALIAS}", f"aliases:\n  - '{ALIAS}'"])
def test_an_error_anywhere_costs_no_other_key(broken: str, listed: str) -> None:
    lines = [f"name: {NAME}", listed, f"title: >-\n  {TITLE}", f"source: {SOURCE}"]
    for at in range(len(lines) + 1):
        text = _note("\n".join([*lines[:at], broken, *lines[at:]]))
        assert {NAME, ALIAS, TITLE} <= set(outbound.note_from_text(REL, text).terms), text
        assert SOURCE in source_values(text), text


@pytest.mark.parametrize(
    ("line", "says"),
    [
        (f"name: Q3: {NAME}", f"Q3: {NAME}"),
        (f'name: "{NAME}', NAME),
        (f"name: '{NAME}", NAME),
        ('name: "Falcon" Quartz Deal', NAME),
        (f"name: @{NAME}", f"@{NAME}"),
        (f"name:{NAME}", NAME),
        (f"name:\t{NAME}", NAME),
        (f"  name: {NAME}", NAME),
        (f"name: [{NAME}, Red", NAME),
        (f"name: {NAME}: # why", f"{NAME}:"),
    ],
)
def test_a_name_on_the_broken_line_itself_is_kept(line: str, says: str) -> None:
    for header in (f"visibility: private\n{line}\ntitle: {TITLE}", f"title: {TITLE}\n{line}", line):
        assert says in outbound.note_from_text(REL, _note(header)).terms, header


def test_a_key_inside_another_is_not_the_notes_own() -> None:
    text = f"x: one: two\nauthor:\n  name: Someone Else Here\nname: {NAME}"
    terms = outbound.note_from_text(REL, _note(text)).terms
    assert NAME in terms and "Someone Else Here" not in terms


def test_an_alias_after_an_error_still_stands_for_its_value() -> None:
    text = f"x: one: two\ny: &n {NAME}\nb: &b {{title: {TITLE}}}\nname: *n\n<<: *b"
    assert readable_fields(text, ("name", "title")) == {"name": [NAME], "title": [TITLE]}


@pytest.mark.parametrize(
    "line",
    ["a" + " " * 60_000, "x: " + "&" * 60_000 + " y", "- " * 30_000, "a: &b c\n" * 7_000, "name: b: c\n" * 5_000],
)
def test_a_broken_header_made_to_be_slow_is_not(line: str) -> None:
    began = time.thread_time()
    readable_fields(f"x: one: two\n{line}\nname: One", ("name",))
    assert time.thread_time() - began < 20


def test_nesting_past_the_interpreters_stack_is_read_up_to_the_limit() -> None:
    inside = f"name: One\nk: {'[' * (MAX_READABLE_DEPTH - 1)}{']' * (MAX_READABLE_DEPTH - 1)}\ntitle: Two"
    assert readable_fields(inside, ("name", "title")) == {"name": ["One"], "title": ["Two"]}
    past = f"name: One\nk: {'[' * 5000}{']' * 5000}\ntitle: Two"
    assert readable_fields(past, ("name", "title")) == {"name": ["One"], "title": ["Two"]}


def test_a_list_repeated_many_times_is_read_once() -> None:
    text = "l: &l [" + "x," * 5000 + "]\n" + "aliases: *l\n" * 3000 + "<<: [" + "{aliases: *l}," * 500 + "]"
    began = time.thread_time()
    found = readable_fields(text, ("aliases",))
    assert len(found["aliases"]) == 5000
    assert time.thread_time() - began < 20  # reading it each time would build 17 million values
