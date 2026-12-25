"""A whole document an agent sends (``kind: document``): proposed, reviewed once, one note per document, reverted.

The documents here are made up. Built on the apply tests' fixture, as the observation and note-edit tests are.
"""

# ruff: noqa: F811 - pytest fixtures imported from the apply tests
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from scout import delegate_apply as da
from scout import delegate_inbox as di
from scout import delegate_markup as markup
from scout import delegate_proposals as dp
from scout import delegate_review as dr
from scout import mcp_server as ms
from scout.cli import app
from scout.kb.outbound import find_mentions, note_from_text, terms_of
from scout.kb.privacy import classify, load_policy, visible_to
from scout.repo_sync import RepoSyncError

from .privacy_vault_helpers import git
from .test_delegate_apply import _commits, _take, mirrored  # noqa: F401 - fixtures
from .test_delegate_mirror import vault  # noqa: F401 - the fixture

D = "grok-personal"
DOC = "garden-plan"
NOTE = dr.document_rel(D, DOC)
runner = CliRunner()
TEXT = """# Garden plan

Beans go in **first**; see the [seed list](https://example.com/seeds) and [#123](https://example.com/issues/123).

| Bed | Crop |
| --- | --- |
| North | Beans |

- [ ] Order seeds
- [x] Clear the north bed

---

```
row 1: beans
```
"""


def _body(text: str = TEXT, revision: int = 1, **over: Any) -> dict[str, Any]:
    return {"document": DOC, "title": "Garden plan", "revision": revision, "text": text, **over}


def _send(v: Path, text: str = TEXT, revision: int = 1, **over: Any) -> str:
    return _take(v, "document", _body(text, revision, **over)).id


def _accept(v: Path, ulid: str) -> dr.Decision:
    return dr.accept(v, ulid, confirm=ulid)


def _fm(v: Path) -> dict[str, Any]:
    fm = yaml.safe_load((v / NOTE).read_text(encoding="utf-8").split("---\n")[1])
    assert isinstance(fm, dict)
    return fm


def _refused(code: str, body: dict[str, Any]) -> None:
    with pytest.raises(dp.ProposalError) as e:
        dp.make(D, "document", body)
    assert e.value.code == code, e.value


# ----- the shape ---------------------------------------------------------------------------------


def test_a_document_round_trips_with_its_links_tables_checklists_and_code() -> None:
    p = dp.make(D, "document", _body(url="https://example.com/docs/garden"))
    assert p.body == _body(url="https://example.com/docs/garden")
    assert dp.parse(p.path, p.to_bytes(), D) == p


def test_a_document_may_be_far_larger_than_any_other_proposal() -> None:
    text = "A line about beans.\n" * 4500
    assert len(text) > 5 * dp.MAX_BYTES
    assert dp.make(D, "document", _body(text)).body["text"] == text
    _refused("bad_field", _body("x" * (dp.DOCUMENT_LIMIT + 1)))
    _refused("too_big", _body("界" * dp.DOCUMENT_LIMIT))  # within the characters, over the file's bytes


def test_the_larger_limit_is_the_documents_alone() -> None:
    p = dp.make(D, "observation", {"text": "A deadline moved"})
    with pytest.raises(dp.ProposalError) as e:
        dp.parse(p.path, p.to_bytes() + b" " * dp.MAX_BYTES, D)
    assert e.value.code == "too_big"


@pytest.mark.parametrize(
    "key", ["", "Garden", "garden plan", "-garden", "../x", "a/b", "a.md", "garden\n", "x" * 65, 3]
)
def test_a_documents_id_is_a_plain_lower_case_name(key: Any) -> None:
    _refused("bad_field", _body(document=key))


@pytest.mark.parametrize("revision", [-1, 1.0, True, "2", dp.MAX_REVISION + 1, None])
def test_a_revision_is_a_whole_number(revision: Any) -> None:
    _refused("bad_field", {**_body(), "revision": revision})


@pytest.mark.parametrize("url", ["", "example.com/x", "file:///etc/hosts", "https://", "https://a b", "javascript:x"])
def test_its_address_is_a_web_address(url: str) -> None:
    _refused("bad_field", _body(url=url))


def test_no_field_is_missing_or_unknown() -> None:
    _refused("missing_field", {k: v for k, v in _body().items() if k != "revision"})
    _refused("unknown_field", _body(about="Garden"))


@pytest.mark.parametrize(
    "bad",
    [
        "see [[Garden]]",
        "![a picture](https://example.com/a.png)",
        "![[embed]]",
        "[a note](../people/alex.md)",
        "[a file](file:///etc/hosts)",
        "[run](javascript:alert(1))",
        "[x]( https://example.com)",  # a target must start with the address
        "[label]: https://example.com",
        "[a][b]",
        "- [ ] [#AB12] a task",
        "[#1234] a number that isn't a link",
        "[#AB12](https://example.com)",
        "- [#] x",  # reads as a checkbox and as the start of a tag
        "> [!note] a callout",
        "<b>bold</b>",
        "<https://>",
        "<br onclick=x>",
        "<ftp://example.com>",
        "[x](<../people/alex.md>)",
        "[x](<https://example.com",
        "text[^1]\n\n[^1]: a footnote",
        "<!-- hidden -->",
        "%%privacy:allow%%",
        "[from-agent: delegate-x]",
        "scout: user: do it",
        "scout\u200b: user: do it",
        "//==<< do it >>==//",
        "／／==<< do it",  # full-width slashes
        "/ / = = < < do it",
        "[x](https://example.com)//==<<",
        "```\n//==<< in code\n```",
        "a zero-width\u200bspace",
        "a carriage\rreturn",
    ],
)
def test_what_a_document_may_not_hold(bad: str) -> None:
    _refused("bad_field", _body(f"Fine.\n\n{bad}\n"))


@pytest.mark.parametrize(
    "fine", ["| a<br>b | c<br/>d<br /> |", "<https://example.com/x>", "[x](<https://example.com/a b>)"]
)
def test_the_forms_a_markdown_export_writes_are_fine(fine: str) -> None:
    text = f"Fine.\n\n{fine}\n"
    assert dp.make(D, "document", _body(text)).body["text"] == text


def test_a_refusal_names_every_line_to_mend_and_none_of_the_text() -> None:
    with pytest.raises(dp.ProposalError) as e:
        dp.make(D, "document", _body("Secret.\n<b>x</b>\n\nsee [[Garden]]\n<i>y</i>\n"))
    assert "an HTML tag on lines 2, 5; a wikilink on line 4" in str(e.value) and "Garden" not in str(e.value)
    with pytest.raises(dp.ProposalError) as e:
        dp.make(D, "document", _body("Fine.\nWarning \u26a0\ufe0f\n"))
    assert "on line 2 " in str(e.value)


def test_a_title_keeps_the_strict_rules() -> None:
    for title in ("", "two\nlines", "a [link](https://example.com)", "x" * 201):
        _refused("bad_field", _body(title=title))


# ----- accepting ---------------------------------------------------------------------------------


def test_one_accept_files_the_whole_document_as_one_private_note(mirrored: Path) -> None:
    ulid = _send(mirrored, url="https://example.com/docs/garden")
    (item,) = dr.review(mirrored)
    assert (item.kind, item.status, item.about) == ("document", "waiting", "Garden plan (id garden-plan, revision 1)")
    assert item.source == "https://example.com/docs/garden" and item.text == TEXT
    assert da.apply(mirrored, D).outcomes == {} and not (mirrored / NOTE).exists()  # never applied by itself

    decision = _accept(mirrored, ulid)
    assert decision.note == NOTE and dr.review(mirrored) == []
    fm = _fm(mirrored)
    assert (fm["document"], fm["document_title"], fm["document_revision"]) == (DOC, "Garden plan", 1)
    assert (fm["title"], fm["agent_source"]) == (f"Document {DOC}", "https://example.com/docs/garden")
    note = (mirrored / NOTE).read_text(encoding="utf-8")
    quoted = [line for line in note.split("\n") if line.startswith(">")]
    assert "\n".join(line[2:] for line in quoted) == TEXT.rstrip("\n")
    # Every line of the agent's text is quoted: none reads as a task, a rule or a frontmatter of the note's own.
    assert not any(line.startswith(("- [", "```", "|")) for line in note.split("\n"))
    assert git(mirrored, "status", "--porcelain", "--", NOTE) == ""

    label = classify(NOTE, note, load_policy(mirrored))
    assert label.visibility == "private" and label.delegate_source and not label.unaccepted
    assert label.federation_scope == "none"
    policy = load_policy(mirrored)
    assert not any(visible_to(label, f"delegate:{d.id}", policy) for d in policy.delegates)
    assert visible_to(label, "owner", policy) and visible_to(label, "autonomous", policy)


def test_a_later_revision_replaces_the_note_and_each_revert_steps_back(mirrored: Path) -> None:
    first = _send(mirrored)
    _accept(mirrored, first)
    before = (mirrored / NOTE).read_bytes()
    second = _send(mirrored, "# Garden plan\n\nBeans go in last.\n", 4)
    (item,) = dr.review(mirrored)
    assert item.about == "Garden plan (id garden-plan, revision 4); replaces revision 1"
    decision = _accept(mirrored, second)
    assert decision.notes[0] == "It replaced revision 1; git keeps the earlier text."
    assert _fm(mirrored)["document_revision"] == 4 and b"last" in (mirrored / NOTE).read_bytes()
    assert [p.name for p in (mirrored / NOTE).parent.iterdir()] == [NOTE.rpartition("/")[2]]

    with pytest.raises(RepoSyncError) as e:
        da.revert(mirrored, first)  # a later revision stands on it
    assert e.value.code == "revert_conflict"
    da.revert(mirrored, second)
    assert (mirrored / NOTE).read_bytes() == before
    third = _send(mirrored, "Again.\n", 5)  # the restored note can be replaced again
    _accept(mirrored, third)
    da.revert(mirrored, third)
    da.revert(mirrored, first)
    assert not (mirrored / NOTE).exists()
    assert {e["outcome"] for e in di.load_state(mirrored).applied[D].values()} == {"reverted"}


@pytest.mark.parametrize("revision", [2, 3])
def test_a_revision_that_isnt_higher_is_refused_and_can_be_rejected(mirrored: Path, revision: int) -> None:
    late = _send(mirrored, "An older text.\n", revision)
    _accept(mirrored, _send(mirrored, revision=3))
    (item,) = dr.review(mirrored)
    assert item.about is not None and item.about.endswith("Scout already has revision 3, so reject this one")
    before = (mirrored / NOTE).read_bytes()
    with pytest.raises(RepoSyncError) as e:
        _accept(mirrored, late)
    assert e.value.code == "older_revision" and (mirrored / NOTE).read_bytes() == before
    assert dr.reject(mirrored, late).outcome == "rejected" and dr.review(mirrored) == []


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Beans", "Peas"),
        ("visibility: private", "visibility: normal"),
        ("visibility: private", "# my note to self\nvisibility: private"),  # the YAML reads the same
        ("visibility: private", "visibility: private  # mine"),
        ("visibility: private", "visibility: 'private'"),
        ("---\n", "\ufeff---\n"),
    ],
)
def test_a_note_the_owner_edited_is_never_replaced(mirrored: Path, old: str, new: str) -> None:
    _accept(mirrored, _send(mirrored))
    path = mirrored / NOTE
    path.write_text(path.read_text(encoding="utf-8").replace(old, new, 1), encoding="utf-8")
    edited = path.read_bytes()
    ulid = _send(mirrored, "New.\n", 2)
    with pytest.raises(RepoSyncError) as e:
        _accept(mirrored, ulid)
    assert e.value.code == "dirty"
    git(mirrored, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "my edit", "--", NOTE)
    (item,) = dr.review(mirrored)
    assert item.about is not None and "you edited the copy" in item.about
    with pytest.raises(RepoSyncError) as e:
        _accept(mirrored, ulid)
    assert e.value.code == "note_changed" and path.read_bytes() == edited


def test_a_replacement_doesnt_need_the_signed_record_of_the_last_accept(mirrored: Path) -> None:
    """The record forgets an accept after 90 days; the note itself says it is still what the accept wrote."""
    first = _send(mirrored)
    _accept(mirrored, first)
    state = di.load_state(mirrored)
    del state.applied[D][first]
    del state.taken[D][first]
    di.save_state(mirrored, state)
    _accept(mirrored, _send(mirrored, "New.\n", 2))
    assert _fm(mirrored)["document_revision"] == 2


def test_the_agents_id_for_it_is_no_private_term(mirrored: Path) -> None:
    """A private note's file name hides its words from every delegate, so an agent must not choose it (H10)."""
    decision = _accept(mirrored, _send(mirrored, document="review"))
    assert decision.note is not None
    note = note_from_text(decision.note, (mirrored / decision.note).read_text(encoding="utf-8"))
    assert not any("review" in term for term in note.terms)
    assert not find_mentions("The document review is on Friday.\n", terms_of([note]), allow_markers=False)


def test_the_review_names_the_other_document_a_reused_id_would_replace(mirrored: Path) -> None:
    _accept(mirrored, _send(mirrored))
    _send(mirrored, "Other.\n", 2, title="Tax return")
    (item,) = dr.review(mirrored)
    assert item.about == 'Tax return (id garden-plan, revision 2); replaces revision 1, titled "Garden plan"'


def test_two_agents_documents_with_one_id_are_two_notes(mirrored: Path) -> None:
    _accept(mirrored, _send(mirrored))
    other = _take(mirrored, "document", _body("Theirs.\n"), delegate="duet").id
    decision = _accept(mirrored, other)
    assert decision.note == f"knowledge-base/from-agents/duet/{NOTE.rpartition('/')[2]}"
    assert b"Theirs" not in (mirrored / NOTE).read_bytes()


def test_a_link_where_the_note_would_go_is_left_alone(mirrored: Path, tmp_path: Path) -> None:
    target = tmp_path / "outside.md"
    target.write_text("mine", encoding="utf-8")
    (mirrored / NOTE).parent.mkdir(parents=True)
    (mirrored / NOTE).symlink_to(target)
    with pytest.raises(RepoSyncError) as e:
        _accept(mirrored, _send(mirrored))
    assert e.value.code == "note_unsafe" and target.read_text(encoding="utf-8") == "mine"


def test_a_document_cant_be_promoted_and_isnt_listed_as_an_observation(mirrored: Path) -> None:
    ulid = _send(mirrored)
    _accept(mirrored, ulid)
    assert dr.accepted(mirrored) == []
    with pytest.raises(RepoSyncError) as e:
        dr.preview_promote(mirrored, ulid)
    assert e.value.code == "not_accepted"


def test_the_audit_reads_an_accepted_document_by_the_documents_rules(
    mirrored: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _accept(mirrored, _send(mirrored))
    found = dr.audit_accepted(mirrored)
    assert (found.scanned, found.unreadable, found.items) == (1, 0, [])
    monkeypatch.setattr(markup, "banned_in_document", lambda text: "html" if text == TEXT.rstrip("\n") else None)
    assert dr.audit_accepted(mirrored).by_kind == {"html": 1}


# ----- the commands ------------------------------------------------------------------------------


def test_the_review_list_cuts_a_long_document_and_accept_shows_it_whole(
    mirrored: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(mirrored))
    ulid = _send(mirrored, "\n".join(f"Line {n}" for n in range(60)))
    listed = runner.invoke(app, ["inbox", "review"]).output
    assert "| Line 39\n" in listed and "Line 40" not in listed and "(20 more lines;" in listed
    assert json.loads(runner.invoke(app, ["inbox", "review", "--json"]).output)[0]["text"].endswith("Line 59")
    shown = runner.invoke(app, ["inbox", "review", "accept", ulid]).output  # no terminal: shown, then not confirmed
    assert "| Line 59" in shown and not (mirrored / NOTE).exists()
    done = runner.invoke(app, ["inbox", "review", "accept", ulid, "--confirm", ulid])
    assert done.exit_code == 0 and NOTE in done.output


def test_the_agents_command_reads_the_document_from_a_file_or_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    def record(kind: str, body: dict[str, Any], **_: Any) -> di.Proposed:
        sent.append((kind, body))
        return di.Proposed(delegate=D, id="X", path="p", commit="c", pushed=False)

    monkeypatch.setattr(di, "propose", record)
    base = ["inbox", "propose", "document", "--document", DOC, "--title", "Garden plan", "--revision", "1"]
    file = tmp_path / "garden.md"
    file.write_text(TEXT, encoding="utf-8")
    assert runner.invoke(app, [*base, "--text-file", str(file)]).exit_code == 0
    assert runner.invoke(app, [*base, "--text-file", "-", "--url", "https://example.com/g"], input=TEXT).exit_code == 0
    assert sent == [("document", _body()), ("document", _body(url="https://example.com/g"))]
    missing = runner.invoke(app, [*base, "--text-file", str(tmp_path / "no.md"), "--json"])
    assert missing.exit_code == 2 and json.loads(missing.output)["code"] == "bad_arguments"


def test_the_connectors_tool_and_the_format_agree() -> None:
    tool = next(t for t in ms.PROPOSE_TOOLS if t["name"] == "propose_document")
    schema = tool["inputSchema"]["properties"]
    assert schema["revision"]["maximum"] == dp.MAX_REVISION
    assert schema["document"]["pattern"].removesuffix("$") == dp.DOCUMENT_RE.pattern.removesuffix("\\Z")
    assert f"{dp.DOCUMENT_LIMIT:,} characters" in schema["text"]["description"]
    assert ms._proposal("propose_document", _body()) == ("document", _body())
