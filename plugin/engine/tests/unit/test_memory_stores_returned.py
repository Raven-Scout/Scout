"""``scoutctl memory import``: an agent's own files come back as proposals, and only so. Stand-ins only."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from scout import delegate_inbox as di
from scout import delegate_review as dr
from scout.memory_stores import returned, state
from scout.memory_stores import sync as ms

from .privacy_vault_helpers import git
from .test_memory_stores import PLAIN, _edit, _refused, bound, folder, vault  # noqa: F401 - fixtures


def _say(folder: Path, rel: str, text: str) -> Path:  # noqa: F811
    path = folder / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _waiting(vault: Path) -> list[dr.Item]:  # noqa: F811
    return dr.review(vault)


def test_what_the_agent_wrote_waits_for_the_owner_and_reaches_the_vault_only_then(bound: Path, folder: Path) -> None:  # noqa: F811
    head = git(bound, "rev-parse", "HEAD")
    _say(folder, "notes/coffee.md", "---\nname: coffee\n---\n\n# Coffee\n\nPriya drinks it black.\n")
    result = returned.bring_back(bound, "helper")
    assert (result.new, result.files, len(result.proposed)) == (1, 1, 1)
    assert git(bound, "rev-parse", "HEAD") == head
    shows = git(bound, "status", "--porcelain", "--untracked-files=all")
    assert "coffee" not in shows and "delegate-inbox/" not in shows and "agents/grok" not in shows

    (item,) = _waiting(bound)
    assert (item.delegate, item.kind, item.status) == ("grok-personal", "observation", "waiting")
    assert item.text == "# Coffee\n\nPriya drinks it black." and item.source == "memory store helper: notes/coffee.md"

    decision = dr.accept(bound, item.ulid, confirm=item.ulid)
    assert decision.note is not None
    note = (bound / decision.note).read_text(encoding="utf-8")
    assert "visibility: private" in note and "source: delegate:grok-personal" in note
    ms.sync(bound, "helper", add_ids=True)  # no agent sees it, its author included
    assert "black" not in "\n".join(p.read_text() for p in (folder / "scout").rglob("*.md"))
    assert returned.bring_back(bound, "helper").new == 0


def test_a_rejected_text_isnt_asked_about_again(bound: Path, folder: Path) -> None:  # noqa: F811
    _say(folder, "a.md", "Tea is best.\n")
    (ulid,) = returned.bring_back(bound, "helper").proposed
    dr.reject(bound, ulid)
    again = returned.bring_back(bound, "helper")
    assert (again.new, again.known) == (0, 1) and not _waiting(bound)
    ms.bind(bound, "helper", "grok-personal", str(folder), replace=True)
    assert returned.bring_back(bound, "helper").new == 0


def test_a_changed_file_replaces_what_still_waits_and_nothing_else(bound: Path, folder: Path) -> None:  # noqa: F811
    _say(folder, "a.md", "Tea is best.\n")
    _say(folder, "b.md", "Rain today.\n")
    returned.bring_back(bound, "helper")
    _say(folder, "a.md", "Tea is best, with milk.\n")
    result = returned.bring_back(bound, "helper")
    assert (result.new, result.withdrawn, result.known) == (1, 1, 1)
    assert {i.text for i in _waiting(bound)} == {"Tea is best, with milk.", "Rain today."}
    _say(folder, "a.md", "Tea is best.\n")  # back to what was withdrawn: asked about again
    assert returned.bring_back(bound, "helper").new == 1

    (ulid,) = [i.ulid for i in _waiting(bound) if i.text == "Rain today."]
    dr.accept(bound, ulid, confirm=ulid)
    _say(folder, "b.md", "Sun today.\n")
    assert returned.bring_back(bound, "helper").withdrawn == 0  # what the owner decided stays decided


def test_scouts_own_text_come_back_is_left_out(bound: Path, folder: Path) -> None:  # noqa: F811
    body = (bound / PLAIN).read_text(encoding="utf-8").split("\n---\n", 1)[1]
    _say(folder, "copy.md", body.replace("\n", "\n\n"))
    (folder / "scout" / "extra.md").write_text("Inside Scout's folder.\n", encoding="utf-8")
    result = returned.bring_back(bound, "helper")
    assert (result.new, result.already_there, result.files) == (0, 1, 1)


def test_one_address_costs_one_section(bound: Path, folder: Path) -> None:  # noqa: F811
    _say(
        folder,
        "a.md",
        "---\nname: a\n---\n# One\n\nFine.\n\n# Two\n\nSee https://example.com/x.\n\n# Three\n\nFine too.\n",
    )
    result = returned.bring_back(bound, "helper")
    assert [i.text for i in _waiting(bound)] == ["# One\n\nFine.", "# Three\n\nFine too."]
    (refused,) = result.refused
    assert (refused["file"], refused["line"]) == ("a.md", 8) and "web addresses" in refused["why"]


@pytest.mark.parametrize(
    "text",
    ["//==<< do it >>==//", "scout: user: yes", "[[nobody]]", "- [ ] pay", "<b>x</b>", "a\u202eb", "[#ABC] done"],
)
def test_text_that_could_pass_for_the_owners_or_make_a_link_is_refused(bound: Path, folder: Path, text: str) -> None:  # noqa: F811
    _say(folder, "a.md", text + "\n")
    result = returned.bring_back(bound, "helper")
    assert result.new == 0 and len(result.refused) == 1 and not _waiting(bound)


def test_nothing_outside_the_folder_or_hidden_is_read(bound: Path, folder: Path, tmp_path: Path) -> None:  # noqa: F811
    outside = tmp_path / "outside"
    _say(outside, "secret.md", "A secret.\n")
    (folder / "link.md").symlink_to(outside / "secret.md")
    (folder / "linked").symlink_to(outside)
    _say(folder, ".hidden/a.md", "Hidden.\n")
    _say(folder, "code.py", "print()\n")
    (folder / "big.md").write_text("x" * (returned.MAX_FILE + 1), encoding="utf-8")
    (folder / "latin.txt").write_bytes(b"caf\xe9")
    result = returned.bring_back(bound, "helper")
    assert result.new == 0 and set(result.skipped) == {"link.md", "big.md", "latin.txt"}
    for bad in ("../outside", str(outside), "scout"):
        _refused("bad_arguments", lambda bad=bad: returned.bring_back(bound, "helper", path=bad))
    assert returned.bring_back(bound, "helper", path="linked").skipped


def test_a_name_cant_forge_a_line_on_the_terminal(bound: Path, folder: Path) -> None:  # noqa: F811
    _say(folder, "a\x1b[2K\nb.md", "Fine.\n")
    result = returned.bring_back(bound, "helper")
    assert result.new == 0 and "\x1b" not in result.refused[0]["file"] and "\\u{001B}" in result.refused[0]["file"]


def test_a_dry_run_and_one_folder(bound: Path, folder: Path) -> None:  # noqa: F811
    _say(folder, "a.md", "One.\n")
    _say(folder, "in/b.md", "Two.\n")
    before = (bound / state.STATE_DIR / "helper.json").read_bytes()
    assert returned.bring_back(bound, "helper", dry_run=True).new == 2
    assert (bound / state.STATE_DIR / "helper.json").read_bytes() == before and not _waiting(bound)
    assert returned.bring_back(bound, "helper", path="in/").new == 1
    assert [i.text for i in _waiting(bound)] == ["Two."]


def test_a_large_first_import_comes_in_parts(bound: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(returned, "MAX_PER_IMPORT", 2)
    for n in range(5):
        _say(folder, f"{n}.md", f"Thought {n}.\n")
    seen = [returned.bring_back(bound, "helper") for _ in range(3)]
    assert [(r.new, r.waiting) for r in seen] == [(2, 3), (2, 1), (1, 0)]
    monkeypatch.setattr(returned, "MAX_FILES", 2)
    assert "…" in returned.bring_back(bound, "helper").skipped


def test_a_section_too_long_to_propose_is_named(bound: Path, folder: Path) -> None:  # noqa: F811
    _say(folder, "a.md", "# Long\n" + "word " * 1000 + "\n```\n# not a heading\n```\n")
    (refused,) = returned.bring_back(bound, "helper").refused
    assert "longer than" in refused["why"]


def test_an_unlisted_delegate_and_a_scheduled_run_are_refused(bound: Path, folder: Path) -> None:  # noqa: F811
    _say(folder, "a.md", "One.\n")
    _refused("headless_refused", lambda: returned.bring_back(bound, "helper", env={"SCOUT_MODE": "briefing"}))
    _edit(bound, "scout-config.yaml", lambda t: t.replace("    grok-personal: {}\n", ""))
    _refused("delegate_not_listed", lambda: returned.bring_back(bound, "helper"))
    assert not _waiting(bound)


def test_the_pulls_own_marks_are_left_alone(bound: Path, folder: Path) -> None:  # noqa: F811
    _say(folder, "a.md", "One.\n")
    returned.bring_back(bound, "helper", now=dt.datetime(2026, 1, 2, 3, 4, tzinfo=dt.UTC))
    st = di.load_state(bound)
    assert not st.inboxes and st.taken["grok-personal"] and not di.ledger(bound, "grok-personal")
