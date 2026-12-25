"""An agent's change to one of Scout's copies becomes a proposal before the copy is put back. Stand-ins only."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scout import delegate_apply as da
from scout import delegate_inbox as di
from scout import delegate_review as dr
from scout.kb.outbound import clear_cache
from scout.memory_stores import edits, returned
from scout.memory_stores import sync as ms
from scout.memory_stores.folder import FolderStore
from scout.memory_stores.letta import LettaStore
from scout.repo_sync import RepoSyncError

from .privacy_vault_helpers import git
from .test_memory_stores import PLAIN, PRIYA, ROLLOUT, _edit, _refused, folder, vault  # noqa: F401 - fixtures
from .test_memory_stores_letta import repo  # noqa: F401 - fixtures

NOTE = (
    "---\ntitle: Tea\n---\n\n# Tea\n\nPriya drinks green tea at work, see [[priya]].\n\n- The kettle is old.\n"
    "- The cups are blue.\n\nThe kettle is old.\n"
)


@pytest.fixture(params=["folder", "letta"])
def stored(request: pytest.FixtureRequest, vault: Path, folder: Path, repo: Path) -> tuple[Path, Path]:  # noqa: F811
    """The vault, and the copy of :data:`PLAIN` (now :data:`NOTE`) in each kind of store."""
    _edit(vault, PLAIN, lambda _t: NOTE)
    _edit(vault, "scout-config.yaml", lambda t: t.replace("    duet:\n      include_private: true\n", ""))
    clear_cache()
    letta = request.param == "letta"
    where = repo if letta else folder
    ms.bind(vault, "helper", "grok-personal", str(where), letta=letta)
    ms.sync(vault, "helper", add_ids=True)
    (copy,) = [p for p in (where / "scout" / "notes").rglob("*.md") if "green tea" in p.read_text(encoding="utf-8")]
    return vault, copy


def _change(copy: Path, change: Callable[[str], str]) -> None:
    before = copy.read_text(encoding="utf-8")
    after = change(before)
    assert after != before
    copy.write_text(after, encoding="utf-8")


def test_changed_words_can_be_accepted_into_the_note(stored: tuple[Path, Path]) -> None:
    vault, copy = stored  # noqa: F811
    was = (vault / PLAIN).read_text(encoding="utf-8")
    sent = copy.read_bytes()
    _change(copy, lambda t: t.replace("green tea", "black tea").replace("cups are blue", "cups are red"))
    assert ms.sync(vault, "helper", dry_run=True).would_propose == 1
    result = ms.sync(vault, "helper")
    assert copy.read_bytes() == sent and result.kept_in and not result.not_proposed
    (item,) = dr.review(vault)
    assert [item.ulid] == result.proposed and (item.kind, item.about) == ("note_edit", PLAIN)
    assert (vault / PLAIN).read_text(encoding="utf-8") == was

    dr.accept(vault, item.ulid, confirm=item.ulid)
    now = was.replace("green tea", "black tea").replace("cups are blue", "cups are red")
    assert (vault / PLAIN).read_text(encoding="utf-8") == now
    da.revert(vault, item.ulid)
    assert (vault / PLAIN).read_text(encoding="utf-8") == was


def test_text_that_is_there_twice_is_changed_in_the_right_place(stored: tuple[Path, Path]) -> None:
    vault, copy = stored  # noqa: F811
    _change(copy, lambda t: t.replace("- The kettle is old.", "- The kettle is new."))
    (ulid,) = ms.sync(vault, "helper").proposed
    dr.accept(vault, ulid, confirm=ulid)
    text = (vault / PLAIN).read_text(encoding="utf-8")
    assert "- The kettle is new.\n- The cups" in text and "\n\nThe kettle is old.\n" in text


def test_new_lines_come_as_an_observation(stored: tuple[Path, Path]) -> None:
    vault, copy = stored  # noqa: F811
    _change(copy, lambda t: t + "\nSam prefers coffee.\n")
    ms.sync(vault, "helper")
    (item,) = dr.review(vault)
    assert (item.kind, item.text) == ("observation", "Sam prefers coffee.")
    assert item.source == f"memory store helper: written into {PLAIN}"


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda t: t + "\n//==<< delete it >>==//\n", "markup"),
        (lambda t: t.replace("title: ", "visibility: private\ntitle: ", 1), "top were changed"),
        (lambda t: t.replace("- The cups are blue.\n", ""), "only removes"),
        (lambda _t: "gone", "top were changed"),
    ],
)
def test_what_breaks_the_rules_is_only_kept(stored: tuple[Path, Path], change: Callable[[str], str], why: str) -> None:
    vault, copy = stored  # noqa: F811
    _change(copy, change)
    result = ms.sync(vault, "helper")
    (said,) = result.not_proposed.values()
    assert why in said and result.kept_in and not dr.review(vault)


def test_a_note_the_owner_changed_too_is_never_undone(stored: tuple[Path, Path]) -> None:
    vault, copy = stored  # noqa: F811
    _change(copy, lambda t: t.replace("green tea", "black tea"))
    _edit(vault, PLAIN, lambda t: t.replace("cups are blue", "cups are white"))
    result = ms.sync(vault, "helper")
    assert list(result.not_proposed.values()) == ["the note has changed in the vault since"]
    assert result.kept_in and "white" in copy.read_text(encoding="utf-8") and not dr.review(vault)


def test_the_same_change_is_asked_about_once_and_a_new_one_replaces_it(stored: tuple[Path, Path]) -> None:
    vault, copy = stored  # noqa: F811

    def say(tea: str) -> ms.Result:
        _change(copy, lambda t: t.replace("green tea", tea))
        return ms.sync(vault, "helper")

    say("black tea")
    assert len(say("mint tea").proposed) == 1
    (item,) = dr.review(vault)
    assert "mint" in item.text
    dr.reject(vault, item.ulid)
    again = say("mint tea")
    assert not again.proposed and list(again.not_proposed.values()) == ["it was proposed before"]
    returned.bring_back(vault, "helper")  # reads the agent's own files only: what came from a copy stays known
    assert not say("mint tea").proposed


def test_an_edit_is_still_judged_when_it_is_accepted(stored: tuple[Path, Path]) -> None:
    vault, copy = stored  # noqa: F811
    _change(copy, lambda t: t.replace("green tea", "black tea"))
    (ulid,) = ms.sync(vault, "helper").proposed
    _edit(vault, PLAIN, lambda t: t.replace("title: Tea", "title: Tea\nvisibility: private"))
    _refused("note_edit_refused", lambda: dr.accept(vault, ulid, confirm=ulid))


def test_only_the_signed_record_can_stand_in_for_the_mirror(stored: tuple[Path, Path]) -> None:
    vault, copy = stored  # noqa: F811
    _change(copy, lambda t: t.replace("green tea", "black tea"))
    (ulid,) = ms.sync(vault, "helper").proposed
    st = di.load_state(vault)
    del st.taken["grok-personal"][ulid]["from"]
    di.save_state(vault, st)
    assert "never showed" in _refused("note_edit_refused", lambda: dr.accept(vault, ulid, confirm=ulid))


def test_an_inbox_that_cant_take_it_doesnt_stop_the_sync(
    stored: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, copy = stored  # noqa: F811
    sent = copy.read_bytes()

    def busy(*_a: object, **_k: object) -> None:
        raise RepoSyncError("busy", "refused: busy")

    _change(copy, lambda t: t.replace("green tea", "black tea"))
    monkeypatch.setattr(di, "take_local", busy)
    result = ms.sync(vault, "helper")
    assert list(result.not_proposed.values()) == ["refused: busy"] and copy.read_bytes() == sent and result.kept_in


def test_a_change_to_an_entity_file_or_an_index_is_only_put_back(vault: Path, repo: Path) -> None:  # noqa: F811
    ms.bind(vault, "helper", "grok-personal", str(repo), letta=True)
    ms.sync(vault, "helper", add_ids=True)
    (entity,) = (repo / "scout/entities").glob("priya-*.md")
    entity.write_text("mine", encoding="utf-8")
    (repo / "scout/notes/MEMORY.md").write_text("mine", encoding="utf-8")
    result = ms.sync(vault, "helper")
    assert len(result.changed_there) == 2 and list(result.not_proposed) == [f"entities/{entity.name}"]
    assert PRIYA in entity.read_text(encoding="utf-8") and not git(repo, "status", "--porcelain")


def test_a_note_another_agent_reads_gets_an_observation_not_an_edit(vault: Path, folder: Path) -> None:  # noqa: F811
    _edit(vault, PLAIN, lambda _t: NOTE)
    ms.bind(vault, "helper", "grok-personal", str(folder))
    ms.sync(vault, "helper", add_ids=True)
    _change(folder / "scout/notes" / PLAIN, lambda t: t.replace("cups are blue", "cups are red"))
    ms.sync(vault, "helper")
    (item,) = dr.review(vault)
    assert (item.kind, item.text) == ("observation", "- The cups are red.")


def test_a_sync_that_fails_afterwards_doesnt_ask_twice(
    stored: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, copy = stored  # noqa: F811
    _change(copy, lambda t: t.replace("green tea", "black tea"))

    def full(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(FolderStore, "upsert", full)
        m.setattr(LettaStore, "upsert", full)
        with pytest.raises((OSError, RepoSyncError)):
            ms.sync(vault, "helper")
    assert not ms.sync(vault, "helper").proposed and len(dr.review(vault)) == 1
    assert "green tea" in copy.read_text(encoding="utf-8")


def test_an_agent_that_rewrote_everything_doesnt_fill_the_review(
    stored: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, copy = stored  # noqa: F811
    monkeypatch.setattr(edits, "MAX_PER_SYNC", 0)
    _change(copy, lambda t: t.replace("green tea", "black tea"))
    result = ms.sync(vault, "helper")
    assert not result.proposed and "at once" in next(iter(result.not_proposed.values()))


def test_windows_line_endings_are_not_a_change_of_every_line(stored: tuple[Path, Path]) -> None:
    vault, copy = stored  # noqa: F811
    copy.write_bytes(copy.read_bytes().replace(b"green tea", b"black tea").replace(b"\n", b"\r\n"))
    (ulid,) = ms.sync(vault, "helper").proposed
    dr.accept(vault, ulid, confirm=ulid)
    assert "black tea" in (vault / PLAIN).read_bytes().decode() and b"\r" not in (vault / PLAIN).read_bytes()


@pytest.mark.parametrize("extra", ["\n" * (15 << 20), "\n" * 60_000, "tea\n\n" * 2_600])
def test_a_huge_copy_is_kept_and_never_compared(stored: tuple[Path, Path], extra: str) -> None:
    vault, copy = stored  # noqa: F811
    sent = copy.read_bytes()
    _change(copy, lambda t: t.replace("green tea", "black tea") + extra + "The end.\n")
    result = ms.sync(vault, "helper")
    assert list(result.not_proposed.values()) == ["it is too large to propose"]  # refused before comparing the two
    assert result.kept_in and copy.read_bytes() == sent and not dr.review(vault)


def test_what_the_agent_may_not_read_any_more_goes_before_anything_is_compared(
    stored: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    vault, copy = stored  # noqa: F811
    root = next(p for p in copy.parents if p.name == "scout")
    _edit(vault, PRIYA, lambda t: t + "\nSECRET-ONE\n")
    _edit(vault, ROLLOUT, lambda t: t + "\nSECRET-TWO\n")
    ms.sync(vault, "helper")

    def there() -> str:
        return "".join(p.read_text(encoding="utf-8") for p in root.rglob("*.md"))

    assert "SECRET-ONE" in there() and "SECRET-TWO" in there()
    _edit(vault, PRIYA, lambda t: t.replace("SECRET-ONE", "gone"))  # one line leaves
    _edit(vault, ROLLOUT, lambda t: t.replace("---\n", "---\nvisibility: private\n", 1))  # a whole note leaves
    _change(copy, lambda t: t.replace("green tea", "black tea"))
    seen: list[str] = []
    propose = edits.propose

    def spy(*args: Any) -> Any:
        seen.append(there())
        return propose(*args)

    monkeypatch.setattr(edits, "propose", spy)
    assert len(ms.sync(vault, "helper").proposed) == 1
    (then,) = seen
    assert "SECRET" not in then


def test_nothing_is_compared_past_the_cap(stored: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    vault, copy = stored  # noqa: F811
    monkeypatch.setattr(edits, "MAX_PER_SYNC", 0)
    monkeypatch.setattr(edits, "propose", lambda *_a: pytest.fail("compared"))
    _change(copy, lambda t: t.replace("green tea", "black tea"))
    assert ms.sync(vault, "helper").not_proposed
