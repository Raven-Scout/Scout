"""The Lab's one resolver from note names to notes (:mod:`scout.lab.refs`)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.lab.model import EvidenceRef, Thread
from scout.lab.refs import NoteRef, Notes, evidence_names, link_plain_names, refs_in

DRIFT = "knowledge-base/topics/drift-notes.md"
COST = "knowledge-base/topics/cost-notes.md"
NAMES = {"drift-notes": DRIFT}


def _note(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    _note(tmp_path, DRIFT, "---\nlast_verified: 2026-11-20\n---\n# Drift, explained\n")
    _note(tmp_path, COST, "# What it costs\n")
    _note(tmp_path, "knowledge-base/topics/costs.md", "# Costs\n")
    _note(tmp_path, "knowledge-base/topics/same-name.md", "# One\n")
    _note(tmp_path, "knowledge-base/people/same-name.md", "# Two\n")
    return tmp_path


@pytest.fixture
def notes(vault: Path) -> Notes:
    return Notes(vault, lambda rel: True)


def _thread(*targets: str) -> Thread:
    return Thread(
        slug="summary-drift",
        frontmatter={},
        title="Summary drift",
        question="",
        understanding="",
        open=[],
        answered=[],
        experiments=[],
        evidence=[EvidenceRef(t, "why", i) for i, t in enumerate(targets, 1)],
        comments=[],
    )


@pytest.fixture
def thread_whose_evidence_is_costs() -> Thread:
    return _thread("costs")


@pytest.mark.parametrize(
    "target",
    [
        "drift-notes",
        "topics/drift-notes",
        "Drift-Notes.md",
        "drift-notes#Why",
        "drift-notes|see",
        "drift-notes\\|see",
        "knowledge-base/topics/drift-notes.md",
    ],
)
def test_ref_by_stem_path_anchor_and_alias(notes: Notes, target: str) -> None:
    assert notes.ref(target) == NoteRef(DRIFT, "Drift, explained")


def test_ref_as_json(notes: Notes) -> None:
    ref = notes.ref("drift-notes")
    assert ref is not None
    assert ref.as_json() == {"path": DRIFT, "title": "Drift, explained"}


def test_ambiguous_and_missing_names_give_nothing(notes: Notes) -> None:
    assert notes.resolve("same-name") is None and len(notes.candidates("same-name")) == 2
    assert notes.candidates("same-name") == sorted(notes.candidates("same-name"))
    assert notes.ref("no-such-note") is None


def test_a_folder_picks_between_two_notes_of_one_name(notes: Notes) -> None:
    assert notes.resolve("people/same-name") == "knowledge-base/people/same-name.md"
    assert notes.resolve("other/same-name") is None
    # the folder is a folder, not the start of a longer file name
    assert notes.resolve("pics/drift-notes") is None


def test_a_folder_target_is_not_a_hyphenated_file_name(vault: Path) -> None:
    _note(vault, "knowledge-base/topics-drift-notes.md", "# Other\n")
    assert Notes(vault, lambda rel: True).resolve("topics/drift-notes") == DRIFT


def test_two_spellings_of_one_normalized_stem_are_ambiguous(vault: Path) -> None:
    _note(vault, "knowledge-base/drift_notes.md", "# Underscored\n")
    notes = Notes(vault, lambda rel: True)
    assert notes.resolve("drift-notes") is None
    assert notes.candidates("drift-notes") == ["knowledge-base/drift_notes.md", DRIFT]


@pytest.mark.parametrize("target", ["", "   ", "#Heading", "|alias", "topics/", "/", "../drift-notes", "a\0b"])
def test_odd_targets_give_nothing(notes: Notes, target: str) -> None:
    assert notes.resolve(target) is None and notes.ref(target) is None


def test_a_vault_without_a_knowledge_base(tmp_path: Path) -> None:
    notes = Notes(tmp_path, lambda rel: True)
    assert notes.resolve("drift-notes") is None and notes.as_of(DRIFT) is None


def test_symlinks_dot_folders_dot_files_and_folders_named_like_notes_are_not_notes(vault: Path) -> None:
    kb = vault / "knowledge-base"
    _note(vault, "elsewhere/linked-note.md", "# Outside\n")
    _note(vault, "elsewhere/inside/deep-note.md", "# Outside too\n")
    (kb / "linked-note.md").symlink_to(vault / "elsewhere/linked-note.md")
    (kb / "linked-folder").symlink_to(vault / "elsewhere/inside", target_is_directory=True)
    _note(vault, "knowledge-base/.trash/trashed-note.md", "# Gone\n")
    _note(vault, "knowledge-base/topics/._drift-notes.md", "junk")
    (kb / "folder-note.md").mkdir()
    notes = Notes(vault, lambda rel: True)
    for target in ("linked-note", "deep-note", "trashed-note", "folder-note"):
        assert notes.resolve(target) is None
    assert notes.resolve("drift-notes") == DRIFT


def test_an_unreadable_note_is_titled_by_its_stem(vault: Path) -> None:
    (vault / DRIFT).chmod(0)
    notes = Notes(vault, lambda rel: True)
    assert notes.ref("drift-notes") == NoteRef(DRIFT, "drift-notes")
    assert notes.as_of(DRIFT) is None


def test_a_comment_in_the_frontmatter_is_not_the_title(vault: Path) -> None:
    _note(vault, "knowledge-base/plain-note.md", "---\n# a yaml comment\nstatus: open\n---\nbody\n")
    assert Notes(vault, lambda rel: True).ref("plain-note") == NoteRef("knowledge-base/plain-note.md", "plain-note")


def test_a_hidden_note_resolves_but_has_no_ref(vault: Path) -> None:
    notes = Notes(vault, lambda rel: False)
    assert notes.resolve("drift-notes") and notes.ref("drift-notes") is None
    assert notes.as_of(DRIFT) is None


def test_a_hidden_namesake_keeps_a_name_ambiguous(vault: Path) -> None:
    notes = Notes(vault, lambda rel: "people/" not in rel)
    assert notes.ref("same-name") is None
    assert refs_in("[[same-name]]", notes, {}) == []


def test_as_of_is_the_verified_date(notes: Notes) -> None:
    assert notes.as_of(DRIFT) == "2026-11-20"
    assert notes.as_of(COST) is None


@pytest.mark.parametrize(
    ("frontmatter", "expected"),
    [
        ("as_of: 2026-10-01", "2026-10-01"),
        ("last_verified: 2026-10-02 (by alex)\nas_of: 2026-10-01", "2026-10-02"),
        ("last_verified: '2026-10-03T09:00:00+02:00'", "2026-10-03"),
        ("last_verified: never\nas_of: 2026-10-01", "2026-10-01"),
        ("last_verified: 2026-13-40", None),
        ("last_verified: last week", None),
    ],
)
def test_as_of_takes_only_a_real_date(vault: Path, frontmatter: str, expected: str | None) -> None:
    _note(vault, "knowledge-base/dated.md", f"---\n{frontmatter}\n---\n# Dated\n")
    assert Notes(vault, lambda rel: True).as_of("knowledge-base/dated.md") == expected


def test_refs_in_reads_links_and_plain_names_without_duplicates(notes: Notes) -> None:
    got = refs_in("See [[cost-notes]], drift-notes and [[drift-notes]].", notes, NAMES)
    assert [r.title for r in got] == ["What it costs", "Drift, explained"]


def test_refs_in_keeps_reading_order_and_skips_code(notes: Notes) -> None:
    got = refs_in("drift-notes then [[cost-notes]] not `[[costs]]`\n```\n[[costs]]\n```\n", notes, NAMES)
    assert [r.path for r in got] == [DRIFT, COST]


def test_bare_reads_a_comma_list_of_names(notes: Notes) -> None:
    assert len(refs_in("drift-notes, cost-notes", notes, {}, bare=True)) == 2
    assert refs_in("drift-notes, cost-notes", notes, {}) == []


def test_bare_mixes_names_and_links_in_reading_order(notes: Notes) -> None:
    got = refs_in("costs, [[drift-notes|a, b]], cost-notes, `same-name`, no-such-note", notes, {}, bare=True)
    assert [r.title for r in got] == ["Costs", "Drift, explained", "What it costs"]
    assert refs_in("`drift-notes`, https://a.example/drift-notes", notes, {}, bare=True) == []


def test_refs_in_never_names_a_hidden_note(vault: Path) -> None:
    notes = Notes(vault, lambda rel: False)
    assert refs_in("[[cost-notes]], drift-notes", notes, NAMES, bare=True) == []


@pytest.mark.parametrize(
    "text",
    [
        "`drift-notes`",
        "[[drift-notes]]",
        "[x](https://a.example/drift-notes)",
        "https://a.example/drift-notes",
        "drift-notes-two",
        "my-drift-notes",
        "topics/drift-notes.md",
        "```\ndrift-notes\n```",
        "~~~\ndrift-notes\n~~~",
        "```\ndrift-notes",
        "``a ` drift-notes``",
        "`a\ndrift-notes`",
        "[[cost-notes|drift-notes]]",
        "[drift-notes](topics/x)",
        "[x](<a b drift-notes>)",
        "[drift-notes][1]",
        "[1]: drift-notes",
        "[drift-notes]",
        "[[drift-notes",
        "www.a.example?q=drift-notes",
        "<!-- drift-notes -->",
        '<a title="drift-notes">',
        "drift-notes.md",
        "drift-notes/more",
        "drift-notes#Why",
        "#drift-notes",
        "drift-notes_old",
        "Drift-Notes",
    ],
)
def test_plain_names_leave_code_urls_links_and_longer_words_alone(text: str) -> None:
    assert link_plain_names(text, NAMES) == text


def test_plain_name_becomes_a_link_before_punctuation() -> None:
    assert link_plain_names("See drift-notes.", NAMES) == "See [[drift-notes]]."


def test_every_plain_mention_is_linked_and_the_rest_is_untouched() -> None:
    text = "drift-notes: `drift-notes`, (drift-notes) **drift-notes**"
    linked = "[[drift-notes]]: `drift-notes`, ([[drift-notes]]) **[[drift-notes]]**"
    assert link_plain_names(text, NAMES) == linked
    assert link_plain_names(linked, NAMES) == linked
    assert link_plain_names("drift-notes", {}) == "drift-notes"


@pytest.mark.parametrize(
    "text",
    ["````\n```\ndrift-notes\n````", "```\n~~~\n``` x\ndrift-notes\n```", "> ```\n> a\n>\n> drift-notes\n> ```"],
)
def test_a_fence_closes_only_on_its_own_kind(text: str) -> None:
    assert link_plain_names(text, NAMES) == text


def test_backticks_around_text_on_one_line_do_not_open_a_fence() -> None:
    assert link_plain_names("```x``` then\ndrift-notes", NAMES) == "```x``` then\n[[drift-notes]]"


@pytest.mark.parametrize(
    "block",
    [
        "- ~~~\n  drift-notes\n  ~~~",
        "1. ```sh\n   a\n\n   drift-notes\n   ```",
        "- ```\n  a\n\n  drift-notes\n  ```",
        "* + 2) ```\n        drift-notes\n        ```",
        "> - ```\n>   drift-notes\n>   ```",
    ],
)
def test_a_fence_on_a_list_line_is_a_fence(block: str) -> None:
    text = f"{block}\n\ndrift-notes"
    assert link_plain_names(text, NAMES) == f"{block}\n\n[[drift-notes]]"


@pytest.mark.parametrize(
    "text",
    [
        "```\n> ```\ndrift-notes\n```",
        "> ```\n> > ```\n> drift-notes\n> ```",
        "```\n    ```\ndrift-notes\n```",
        "```\n- ```\ndrift-notes\n```",
    ],
)
def test_a_line_inside_a_fence_that_only_looks_like_its_closer(text: str) -> None:
    assert link_plain_names(text, NAMES) == text


@pytest.mark.parametrize(
    "text",
    [
        "> ```\n> a\n\ndrift-notes",
        "- ```\n  a\ndrift-notes",
        "```\na\n   ```\ndrift-notes",
    ],
)
def test_a_fence_ends_with_its_block(text: str) -> None:
    assert link_plain_names(text, NAMES) == text.replace("drift-notes", "[[drift-notes]]")


def test_a_fence_after_a_list_fence_that_ran_out_is_its_own_fence() -> None:
    text = "- ~~~\n  a\n~~~\ndrift-notes\n~~~"
    assert link_plain_names(text, NAMES) == text


@pytest.mark.parametrize(
    "text",
    [
        "a \\` mark, then `drift-notes`",
        "- a ` mark\n- run `drift-notes`",
        "1. a ` mark\n2) run `drift-notes`",
        "# a ` mark\nrun `drift-notes`",
        "a ` mark\n## run `drift-notes`",
        "a ` mark\n> run `drift-notes`",
        "> a ` mark\nrun `drift-notes`",
        "> a ` mark\n>\n> run `drift-notes`",
        "\\`` x ` then `drift-notes`",
        "`a\\` then `drift-notes`",
    ],
)
def test_a_stray_backtick_does_not_mispair_a_code_span(text: str) -> None:
    assert link_plain_names(text, NAMES) == text


def test_an_escaped_backslash_leaves_the_backtick_to_open_a_span() -> None:
    assert link_plain_names("\\\\`drift-notes`", NAMES) == "\\\\`drift-notes`"
    assert link_plain_names("\\`a drift-notes b`", NAMES) == "\\`a [[drift-notes]] b`"


@pytest.mark.parametrize("text", ["!drift-notes", "see [drift-notes", "drift-notes@a.example"])
def test_embeds_open_brackets_and_addresses_are_left_alone(text: str) -> None:
    assert link_plain_names(text, NAMES) == text


def test_a_symlinked_knowledge_base_is_not_read(vault: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    (other / "knowledge-base").symlink_to(vault / "knowledge-base", target_is_directory=True)
    assert Notes(other, lambda rel: True).resolve("drift-notes") is None


def test_unclosed_frontmatter_still_has_a_title(vault: Path) -> None:
    _note(vault, "knowledge-base/open-note.md", "---\nstatus: open\n# Still titled\n")
    assert Notes(vault, lambda rel: True).ref("open-note") == NoteRef("knowledge-base/open-note.md", "Still titled")


def test_evidence_names_are_the_visible_hyphenated_stems(notes: Notes) -> None:
    thread = _thread("topics/drift-notes", "cost-notes#Why|see", "no-such-note", "same-name")
    assert evidence_names(thread, notes) == {"drift-notes": DRIFT, "cost-notes": COST}


def test_evidence_names_leave_out_hidden_notes(vault: Path) -> None:
    notes = Notes(vault, lambda rel: rel == COST)
    assert evidence_names(_thread("drift-notes", "cost-notes"), notes) == {"cost-notes": COST}


def test_evidence_names_leave_out_a_stem_two_notes_share(notes: Notes) -> None:
    # the folder names one note, but the bare word could mean either
    assert evidence_names(_thread("people/same-name"), notes) == {}


def test_a_name_without_a_hyphen_is_never_matched(thread_whose_evidence_is_costs: Thread, notes: Notes) -> None:
    assert evidence_names(thread_whose_evidence_is_costs, notes) == {}
