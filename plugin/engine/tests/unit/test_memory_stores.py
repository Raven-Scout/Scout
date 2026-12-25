"""``scout.memory_stores``: one delegate's notes as files in its agent's folder. Stand-ins only."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from scout import delegate_apply as da
from scout import repo_sync as rs
from scout.kb.outbound import clear_cache
from scout.memory_stores import build, ids, state
from scout.memory_stores import sync as ms
from scout.memory_stores.folder import GUIDE, MARKER, FolderStore
from scout.memory_stores.record import MemoryRecord, fact_id
from scout.memory_stores.store import Binding, Capabilities, StoreError, StoreWrite
from scout.scripts import privacy_migrate

from .memory_store_contract import BINDING, ENTITY, MARK, NOTE, MemoryStoreContract
from .privacy_vault_helpers import CANARIES, build_privacy_vault, commit_files, git, git_env

DELEGATES = """\
  delegates:
    grok-personal: {}
    duet:
      include_private: true
"""
PRIYA = "knowledge-base/people/priya.md"
WIDGET = "knowledge-base/projects/widget/widget.md"
ROLLOUT = "knowledge-base/topics/billing/rollout.md"
PLAIN = "knowledge-base/topics/misc/plain.md"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    clear_cache()
    home = tmp_path / "home"  # the state-signing key goes here, never to the real home
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    v = build_privacy_vault(tmp_path / "v").resolve()
    for key, value in git_env().items():
        if key.startswith("GIT_"):
            monkeypatch.setenv(key, value)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    monkeypatch.setenv(rs.TEST_VAULT_ENV, str(v))
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    monkeypatch.delenv("SCOUT_READER", raising=False)
    config = v / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + DELEGATES, encoding="utf-8")
    commit_files(v, "list delegates")
    privacy_migrate.accept(v)

    def commit(vault: Path, message: str, rels: object) -> str:  # the vault's own helper isn't in the fixture
        commit_files(vault, message, *(str(r) for r in rels))  # type: ignore[attr-defined]
        return git(vault, "rev-parse", "HEAD").strip()

    monkeypatch.setattr(da, "_default_commit", commit)
    return v


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "agent"
    path.mkdir()
    return path.resolve()


@pytest.fixture
def bound(vault: Path, folder: Path) -> Path:
    """``vault`` with every note given an id and ``helper`` synced for grok-personal, who sees no private note."""
    ms.bind(vault, "helper", "grok-personal", str(folder))
    ms.sync(vault, "helper", add_ids=True)
    return vault


def _files(folder: Path) -> dict[str, str]:
    root = folder / "scout"
    return {
        str(p.relative_to(root)): p.read_bytes().decode("utf-8", "surrogateescape")
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


def _edit(vault: Path, rel: str, change: Callable[[str], str]) -> None:
    path = vault / rel
    path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8")
    commit_files(vault, f"edit {path.name}", rel)


def _fields(text: str) -> dict[str, object]:
    loaded = yaml.safe_load(text.split("\n---", 1)[0].removeprefix("---"))
    assert isinstance(loaded, dict)
    return loaded


def _refused(code: str, call: Callable[[], object]) -> str:
    with pytest.raises(rs.RepoSyncError) as e:
        call()
    assert e.value.code == code, e.value.message
    return e.value.message


def _id(vault: Path, rel: str) -> str:
    fm = ids.frontmatter((vault / rel).read_text(encoding="utf-8"))
    assert fm is not None
    found = ids.id_of(fm)
    assert found is not None
    return found


# ----- the store contract -----------------------------------------------------------------------------


class _Memory:
    """A store that keeps facts, in memory: the shape a graph store has."""

    capabilities = Capabilities(facts=True)

    def __init__(self) -> None:
        self.held: dict[str, bytes] = {}
        self.log: list[tuple[str, str]] = []

    def check(self, binding: Binding, mark: str) -> None: ...

    def prepare(self, binding: Binding, mark: str) -> None: ...

    def from_record(self, record: MemoryRecord) -> StoreWrite:
        data = json.dumps(record.to_json(), ensure_ascii=False).encode()
        if record.kind == "note":
            data += b"\n" + record.text.encode("utf-8", "surrogateescape")
        return StoreWrite(record.key, data, hashlib.sha256(data).hexdigest())

    def index(self, held: object) -> list[StoreWrite]:
        return []

    def finish(self, refs: object) -> None: ...

    def digest(self, ref: str) -> str | None:
        return hashlib.sha256(self.held[ref]).hexdigest() if ref in self.held else None

    def read(self, ref: str) -> bytes | None:
        return self.held.get(ref)

    def upsert(self, write: StoreWrite) -> None:
        self.log.append(("upsert", write.ref))
        self.held[write.ref] = write.data

    def delete(self, ref: str) -> None:
        self.log.append(("delete", ref))
        self.held.pop(ref, None)


class TestFolderStore(MemoryStoreContract):
    @pytest.fixture
    def store(self, folder: Path) -> FolderStore:
        return FolderStore(folder)


class TestMemoryStandIn(MemoryStoreContract):
    @pytest.fixture
    def store(self) -> _Memory:
        return _Memory()


# ----- records ----------------------------------------------------------------------------------------


def test_a_record_survives_json_and_its_hash_ignores_when_it_was_written() -> None:
    for record in (NOTE, ENTITY):
        assert MemoryRecord.from_json(json.loads(json.dumps(record.to_json()))) == record
    later = dataclasses.replace(NOTE, version=9, recorded_at="2030-01-01", commit="def")
    assert later.content_hash == NOTE.content_hash
    assert dataclasses.replace(NOTE, text=NOTE.text + "x").content_hash != NOTE.content_hash


def test_a_fact_keeps_its_id_and_two_facts_never_share_one() -> None:
    assert fact_id("a", "works_on", "b") == fact_id("a", "works_on", "b") != fact_id("b", "works_on", "a")


def test_a_note_is_word_for_word_under_the_stores_lines(folder: Path) -> None:
    text = FolderStore(folder).from_record(NOTE).data.decode()
    assert text.startswith("---\r\n") and text.endswith("---\r\n\r\n# Plan\r\n\r\nShip it — on time.\r\n")
    fields = _fields(text)
    assert fields["title"] == "Plan" and fields["scout_version"] == 3  # its own scout_version line gave way
    assert fields["scout_sources"] == ["notes/knowledge-base/people/priya.md"]


def test_text_that_yaml_reads_as_syntax_stays_one_field(folder: Path) -> None:
    title = 'a: "b"\n---\n# c \u2028 \x85 é'
    fields = _fields(
        FolderStore(folder).from_record(dataclasses.replace(ENTITY, title=title, aliases=("-", "no"))).data.decode()
    )
    assert fields["name"] == title and fields["aliases"] == ["-", "no"]


@pytest.mark.parametrize("wrong", [{"schema": "scout.memory/v9"}, {"kind": "thought"}])
def test_another_kind_of_document_is_not_a_record(wrong: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        MemoryRecord.from_json({**NOTE.to_json(), **wrong})


# ----- ids --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("---\ntitle: A\n---\n\nBody\n", "---\ntitle: A\nscout_id: X\n---\n\nBody\n"),
        ("---\r\ntitle: A\r\n---\r\nBody", "---\r\ntitle: A\r\nscout_id: X\r\n---\r\nBody"),
        ("Body\n", "---\nscout_id: X\n---\n\nBody\n"),
        ("---\n---\nBody\n", "---\nscout_id: X\n---\nBody\n"),
        ("---\nscout_id: old\n---\n", None),
        ("---\n[broken\n---\n", None),
        ("---\ntitle: A\n", None),
        ("\ufeff---\ntitle: A\n---\n", None),
    ],
)
def test_an_id_is_one_line_and_changes_nothing_else(text: str, expected: str | None) -> None:
    assert ids.with_id(text, "X") == expected


@pytest.mark.parametrize("value", ["", "abc", "01HZZZZZZZZZZZZZZZZZZZZZZ", "8" + "0" * 25, 7, None, ["x"]])
def test_only_an_id_scout_could_have_made_counts(value: object) -> None:
    assert ids.id_of({"scout_id": value}) is None
    assert ids.id_of({"scout_id": NOTE.scout_id}) == NOTE.scout_id


def test_ids_are_added_only_when_asked_and_once(vault: Path, folder: Path) -> None:
    ms.bind(vault, "helper", "grok-personal", str(folder))
    head = git(vault, "rev-parse", "HEAD")
    first = ms.sync(vault, "helper")
    assert first.notes == 0 and PRIYA in first.needs_id
    assert not first.ids_added and git(vault, "rev-parse", "HEAD") == head
    before = (vault / PRIYA).read_text(encoding="utf-8")

    second = ms.sync(vault, "helper", add_ids=True)
    assert second.ids_added == len(first.needs_id) == second.notes and not second.needs_id
    after = (vault / PRIYA).read_text(encoding="utf-8")
    assert after == before.replace("\n---\n", f"\nscout_id: {_id(vault, PRIYA)}\n---\n", 1)
    assert not git(vault, "status", "--porcelain", "--untracked-files=no")
    head = git(vault, "rev-parse", "HEAD")
    assert ms.sync(vault, "helper", add_ids=True).ids_added == 0 and git(vault, "rev-parse", "HEAD") == head


def test_a_note_the_delegate_cant_see_gets_no_id(bound: Path) -> None:
    for rel in CANARIES:
        assert "scout_id" not in (bound / rel).read_text(encoding="utf-8")


def test_a_note_with_an_uncommitted_edit_gets_no_id(vault: Path, folder: Path) -> None:
    ms.bind(vault, "helper", "grok-personal", str(folder))
    path = vault / PRIYA
    path.write_text(path.read_text(encoding="utf-8") + "\nHalf a thought\n", encoding="utf-8")
    result = ms.sync(vault, "helper", add_ids=True)
    assert result.skipped[PRIYA] == "has edits that aren't committed" and result.notes
    assert "scout_id" not in path.read_text(encoding="utf-8")


def test_a_note_ids_cant_change_safely_is_named_and_left(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    head = git(vault, "rev-parse", "HEAD")
    (vault / "knowledge-base/latin.md").write_bytes(b"caf\xe9\n")
    changed, skipped = ids.add(vault, ["knowledge-base/gone.md", "knowledge-base/latin.md"])
    assert not changed and skipped == {
        "knowledge-base/gone.md": "not a plain file",
        "knowledge-base/latin.md": "its frontmatter can't take a scout_id line",
    }
    before = (vault / PRIYA).read_bytes()
    monkeypatch.setattr(ids, "_still", lambda *_a: False)  # somebody saved it in between
    assert ids.add(vault, [PRIYA]) == ([], {PRIYA: "was edited just now"})
    assert (vault / PRIYA).read_bytes() == before and git(vault, "rev-parse", "HEAD") == head


# ----- what the folder holds --------------------------------------------------------------------------


def test_the_folder_holds_the_delegates_notes_and_nothing_it_cant_read(bound: Path, folder: Path) -> None:
    files = _files(folder)
    assert f"notes/{PRIYA}" in files and f"notes/{ROLLOUT}" in files and {GUIDE, MARKER} <= set(files)
    whole = "\n".join([*files, *files.values()])
    for rel, canary in CANARIES.items():
        assert canary not in whole and f"notes/{rel}" not in files
    assert "[[sam]]" not in whole and "sam" not in files[f"notes/{PRIYA}"].lower()
    assert not [f for f in files if f.startswith("notes/") and not f.startswith("notes/knowledge-base/")]


def test_an_entity_is_a_short_file_with_its_relationships(bound: Path, folder: Path) -> None:
    (rel,) = [f for f in _files(folder) if f.startswith("entities/priya-")]
    text = _files(folder)[rel]
    fields = _fields(text)
    assert fields["type"] == "person" and fields["scout_id"] == _id(bound, PRIYA)
    assert "- priya works on widget." in text and f"Full note: notes/{PRIYA}" in text


def test_a_private_note_is_there_for_a_delegate_with_private(vault: Path, folder: Path) -> None:
    ms.bind(vault, "own", "duet", str(folder))
    ms.sync(vault, "own", add_ids=True)
    whole = "\n".join(_files(folder).values())
    assert CANARIES["knowledge-base/people/sam.md"] in whole
    for rel in ("trading/positions.md", ".scout-inbox/phone-notifications-2026-10-01.jsonl"):
        assert CANARIES[rel] not in whole


def test_a_store_that_keeps_facts_gets_each_once_without_its_inverse(bound: Path) -> None:
    store = _Memory()
    ms.sync(bound, "helper", store=store)
    facts = [json.loads(d.split(b"\n")[0]) for ref, d in store.held.items() if ref.startswith("fact:")]
    assert facts and {f["audience"] for f in facts} == {"delegate:grok-personal"}
    said = [(f["subject"], f["predicate"], f["object"]) for f in facts]
    assert (_id(bound, PRIYA), "works_on", _id(bound, WIDGET)) in said
    pairs = [frozenset((s, o)) for s, _p, o in said]
    assert len(pairs) == len(set(pairs))


def test_addresses_and_cited_notes_become_sources() -> None:
    text = "See [it](https://example.com/a_(b)) and <https://example.com/c>, https://example.com/c."
    assert build._urls(text) == ["https://example.com/a_(b)", "https://example.com/c"]


def test_a_note_names_the_sources_it_cites_and_its_entity_says_who_it_is(vault: Path, folder: Path) -> None:
    source = "knowledge-base/sources/interview.md"
    (vault / source).parent.mkdir()
    (vault / source).write_text("---\ntitle: Interview\n---\n\nWhat was said.\n", encoding="utf-8")
    commit_files(vault, "source", source)
    says = "aliases: P. Example\nsummary: Leads the widget work.\n"
    _edit(vault, PRIYA, lambda t: t.replace("role: ", f"{says}role: ") + "\nFrom [[interview]].\n")
    ms.bind(vault, "helper", "grok-personal", str(folder))
    ms.sync(vault, "helper", add_ids=True)
    files = _files(folder)
    assert _fields(files[f"notes/{PRIYA}"])["scout_sources"] == [f"notes/{source}"]
    (entity,) = [text for ref, text in files.items() if ref.startswith("entities/priya-")]
    assert "priya is a person. Also called P. Example. Leads the widget work." in entity


def test_frontmatter_that_cant_be_read_leaves_the_note_out() -> None:
    built = build.Built()
    assert not build._identified({"a.md": "---\n[broken\n---\n", "b.md": "\ufeff---\ntitle: B\n---\n"}, {}, built)
    assert set(built.skipped.values()) == {"its frontmatter can't be read"} and len(built.skipped) == 2


# ----- keeping up -------------------------------------------------------------------------------------


def test_a_second_sync_with_nothing_new_writes_nothing(bound: Path, folder: Path) -> None:
    before = {p: p.stat().st_mtime_ns for p in (folder / "scout").rglob("*") if p.is_file()}
    result = ms.sync(bound, "helper")
    assert (result.added, result.updated, result.deleted, result.changed_there) == (0, 0, 0, [])
    assert {p: p.stat().st_mtime_ns for p in (folder / "scout").rglob("*") if p.is_file()} == before


def test_an_edit_updates_one_file_and_counts_up(bound: Path, folder: Path) -> None:
    before = _files(folder)
    _edit(bound, PLAIN, lambda t: t + "\nOne more line.\n")
    result = ms.sync(bound, "helper")
    after = _files(folder)
    assert (result.added, result.updated, result.deleted) == (0, 1, 0)
    assert [f for f in after if after[f] != before.get(f)] == [f"notes/{PLAIN}"]
    assert _fields(after[f"notes/{PLAIN}"])["scout_version"] == 2


def test_an_uncommitted_edit_isnt_sent(bound: Path, folder: Path) -> None:
    before = _files(folder)
    (bound / PLAIN).write_text("half done", encoding="utf-8")
    ms.sync(bound, "helper")
    assert _files(folder) == before


def test_a_dry_run_says_what_would_change_and_writes_nothing(vault: Path, folder: Path) -> None:
    ms.bind(vault, "helper", "grok-personal", str(folder))
    ms.sync(vault, "helper", add_ids=True)
    _edit(vault, PLAIN, lambda t: t + "\nOne more line.\n")
    (folder / "scout" / "notes" / ROLLOUT).write_text("mine", encoding="utf-8")
    before, ledger = _files(folder), (vault / state.STATE_DIR / "helper.json").read_bytes()
    result = ms.sync(vault, "helper", dry_run=True)
    assert result.updated == 1 and result.changed_there == [f"notes/{ROLLOUT}"] and result.kept_in is None
    assert _files(folder) == before and (vault / state.STATE_DIR / "helper.json").read_bytes() == ledger


def test_a_renamed_note_keeps_its_id_and_moves(bound: Path, folder: Path) -> None:
    new = "knowledge-base/topics/renamed/simple.md"
    (bound / new).parent.mkdir()
    was = _id(bound, PLAIN)
    git(bound, "mv", PLAIN, new)
    git(bound, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "rename")
    result = ms.sync(bound, "helper")
    files = _files(folder)
    assert f"notes/{PLAIN}" not in files and _fields(files[f"notes/{new}"])["scout_id"] == was
    assert (result.added, result.updated, result.deleted) == (0, 1, 1) and not result.needs_id


def test_a_note_made_private_leaves_with_its_folder_and_every_line_that_named_it(bound: Path, folder: Path) -> None:
    _edit(bound, WIDGET, lambda t: t.replace("---\n", "---\nvisibility: private\n", 1))
    ms.sync(bound, "helper")
    files = _files(folder)
    assert f"notes/{WIDGET}" not in files and not [f for f in files if "widget-" in f]
    assert "[[widget]]" not in "\n".join(files.values())
    assert "works on widget" not in "\n".join(files.values())


def test_deletes_go_first(bound: Path) -> None:
    store = _Memory()
    ms.sync(bound, "helper", store=store)
    _edit(bound, PLAIN, lambda t: t + "\nOne more line.\n")
    git(bound, "rm", "-q", ROLLOUT)
    git(bound, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "drop")
    store.log.clear()
    ms.sync(bound, "helper", store=store)
    kinds = [kind for kind, _ref in store.log]
    assert kinds[0] == "delete" and kinds == sorted(kinds)


def test_a_deleted_folder_doesnt_stay_behind_empty(bound: Path, folder: Path) -> None:
    git(bound, "rm", "-q", "-r", "knowledge-base/topics/billing")
    git(bound, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "drop")
    ms.sync(bound, "helper")
    assert not (folder / "scout/notes/knowledge-base/topics/billing").exists()
    assert (folder / "scout/notes/knowledge-base/topics").is_dir()


def test_a_delegate_taken_out_of_the_config_loses_everything(bound: Path, folder: Path) -> None:
    _edit(bound, "scout-config.yaml", lambda t: t.replace("    grok-personal: {}\n", ""))
    clear_cache()
    result = ms.sync(bound, "helper")
    assert result.delegate_removed and result.deleted
    assert set(_files(folder)) == {GUIDE, MARKER}


def test_a_config_that_cant_be_read_changes_nothing(bound: Path, folder: Path) -> None:
    before = _files(folder)
    (bound / "scout-config.yaml").write_text("privacy: [broken\n", encoding="utf-8")
    clear_cache()
    with pytest.raises(rs.RepoSyncError):
        ms.sync(bound, "helper")
    (bound / "scout-config.yaml").unlink()
    clear_cache()
    with pytest.raises(rs.RepoSyncError):
        ms.sync(bound, "helper")
    assert _files(folder) == before


def test_two_notes_with_one_id_keep_the_one_the_store_knows(bound: Path, folder: Path) -> None:
    copy = "knowledge-base/people/a-copy.md"  # sorts first
    (bound / copy).write_text((bound / PRIYA).read_text(encoding="utf-8"), encoding="utf-8")
    commit_files(bound, "copy", copy)
    result = ms.sync(bound, "helper")
    assert PRIYA in result.skipped[copy]
    assert f"notes/{PRIYA}" in _files(folder) and f"notes/{copy}" not in _files(folder)


def test_notes_whose_id_or_frontmatter_is_wrong_are_named(bound: Path, folder: Path) -> None:
    _edit(bound, PLAIN, lambda t: "---\nscout_id: mine\n---\n" + t.split("---\n", 2)[-1])
    result = ms.sync(bound, "helper")
    assert "isn't one Scout made" in result.skipped[PLAIN] and f"notes/{PLAIN}" not in _files(folder)


# ----- what somebody else does in the folder ----------------------------------------------------------


def test_a_changed_file_is_put_back_and_their_version_kept(bound: Path, folder: Path) -> None:
    before = _files(folder)
    (folder / "scout/notes" / PLAIN).write_text("what the agent thinks", encoding="utf-8")
    (folder / "scout/notes" / ROLLOUT).unlink()
    (folder / "own.md").write_text("its own", encoding="utf-8")
    result = ms.sync(bound, "helper")
    assert _files(folder) == before and (folder / "own.md").read_text(encoding="utf-8") == "its own"
    assert sorted(result.changed_there) == sorted([f"notes/{PLAIN}", f"notes/{ROLLOUT}"])
    assert result.kept_in is not None
    kept = Path(result.kept_in) / "notes" / PLAIN
    assert kept.read_text(encoding="utf-8") == "what the agent thinks" and kept.is_relative_to(bound / ".git")


def test_a_changed_file_is_kept_when_its_note_is_gone(bound: Path, folder: Path) -> None:
    (folder / "scout/notes" / PLAIN).write_text("what the agent thinks", encoding="utf-8")
    git(bound, "rm", "-q", PLAIN)
    git(bound, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "drop")
    result = ms.sync(bound, "helper")
    assert not (folder / "scout/notes" / PLAIN).exists() and result.kept_in is not None
    assert (Path(result.kept_in) / "notes" / PLAIN).is_file()


def test_nothing_is_replaced_when_the_other_version_cant_be_kept(bound: Path, folder: Path) -> None:
    note = folder / "scout/notes" / PLAIN
    note.write_text("what the agent thinks", encoding="utf-8")
    (bound / ".git" / ms.EDITS_DIR).write_text("in the way", encoding="utf-8")
    _refused("cannot_keep", lambda: ms.sync(bound, "helper"))
    assert note.read_text(encoding="utf-8") == "what the agent thinks"


def test_only_the_newest_kept_versions_stay(bound: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ms, "EDITS_KEPT", 2)
    for n in range(4):
        (folder / "scout/notes" / PLAIN).write_text(f"edit {n}", encoding="utf-8")
        result = ms.sync(bound, "helper")
    assert result.kept_in is not None
    kept = sorted(Path(result.kept_in).parent.iterdir())
    assert [(p / "notes" / PLAIN).read_text(encoding="utf-8") for p in kept] == ["edit 2", "edit 3"]


def test_a_link_in_the_folder_is_never_followed(bound: Path, folder: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "plain.md").write_text("not Scout's", encoding="utf-8")
    note = folder / "scout/notes" / PLAIN
    note.unlink()
    note.symlink_to(outside / "plain.md")
    ms.sync(bound, "helper")  # a link in a file's place is replaced
    assert not note.is_symlink() and note.is_file()

    for p in note.parent.iterdir():
        p.unlink()
    note.parent.rmdir()
    note.parent.symlink_to(outside)
    _refused("store_unsafe", lambda: ms.sync(bound, "helper"))
    _refused("store_unsafe", lambda: ms.unbind(bound, "helper"))
    assert (outside / "plain.md").read_text(encoding="utf-8") == "not Scout's"
    assert [p.name for p in outside.iterdir()] == ["plain.md"]


def test_a_folder_put_at_a_files_name_stops_the_sync(bound: Path, folder: Path) -> None:
    note = folder / "scout/notes" / PLAIN
    note.unlink()
    note.mkdir()
    (note / "x").write_text("x", encoding="utf-8")
    _refused("store_unwritable", lambda: ms.sync(bound, "helper"))
    git(bound, "rm", "-q", PLAIN)
    git(bound, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "drop")
    _refused("store_unsafe", lambda: ms.sync(bound, "helper"))
    assert (note / "x").is_file()


def test_a_missing_marker_is_written_again_and_anothers_is_refused(bound: Path, folder: Path) -> None:
    marker = folder / "scout" / MARKER
    said = marker.read_bytes()
    marker.unlink()
    ms.sync(bound, "helper")
    assert marker.read_bytes() == said
    for wrong in ("{", "[]", json.dumps({**json.loads(said), "delegate": "duet"})):
        marker.write_text(wrong, encoding="utf-8")
        _refused("store_unbound", lambda: ms.sync(bound, "helper"))
        _refused("store_unbound", lambda: ms.unbind(bound, "helper"))
        assert marker.read_text(encoding="utf-8") == wrong


def test_a_folder_that_isnt_there_is_refused_not_made(bound: Path, folder: Path) -> None:
    folder.rename(folder.with_name("moved"))
    _refused("store_missing", lambda: ms.sync(bound, "helper"))
    assert not folder.exists()


# ----- dying, locking, the ledger ---------------------------------------------------------------------


def test_a_sync_that_died_is_finished_by_the_next(vault: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ms.bind(vault, "helper", "grok-personal", str(folder))
    whole = FolderStore.upsert
    wrote: list[str] = []

    def dies(self: FolderStore, write: StoreWrite) -> None:
        if len(wrote) == 2:
            raise KeyboardInterrupt
        wrote.append(write.ref)
        whole(self, write)

    monkeypatch.setattr(FolderStore, "upsert", dies)
    with pytest.raises(KeyboardInterrupt):
        ms.sync(vault, "helper", add_ids=True)
    monkeypatch.setattr(FolderStore, "upsert", whole)
    assert ms.status(vault)[0]["unfinished"]
    # The note already copied is dropped before the next sync: its file still goes.
    gone = next(ref for ref in wrote if ref.startswith("notes/"))
    git(vault, "rm", "-q", gone.removeprefix("notes/"))
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "drop")
    result = ms.sync(vault, "helper")
    assert not result.changed_there and result.kept_in is None and gone not in _files(folder)
    status = ms.status(vault)[0]
    assert not status["unfinished"] and not status["behind"] and status["notes"] == result.notes


def test_two_commands_dont_run_at_once(bound: Path) -> None:
    with state.locked(bound):
        _refused("busy", lambda: ms.sync(bound, "helper"))


def test_a_ledger_scout_didnt_sign_is_refused(bound: Path, folder: Path, tmp_path: Path) -> None:
    path = bound / state.STATE_DIR / "helper.json"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    doc = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**doc, "folder": str(elsewhere)}), encoding="utf-8")
    before = _files(folder)
    _refused("state_unverified", lambda: ms.sync(bound, "helper"))
    _refused("state_unverified", lambda: ms.unbind(bound, "helper"))
    assert ms.status(bound)[0]["error"] == "state_unverified"
    path.write_text("{", encoding="utf-8")
    _refused("state_unreadable", lambda: ms.sync(bound, "helper"))
    assert _files(folder) == before and not list(elsewhere.iterdir())
    # The way out: the folder still carries this store's mark, so it is cleared and started over.
    ms.bind(bound, "helper", "grok-personal", str(folder), replace=True)
    assert set(_files(folder)) == {GUIDE, MARKER}
    ms.sync(bound, "helper")
    assert set(_files(folder)) == set(before)


def test_a_lock_that_cant_be_opened_is_a_refusal(bound: Path) -> None:
    lock = bound / state.LOCK_REL
    lock.unlink()
    lock.mkdir()
    (lock / "x").write_text("x", encoding="utf-8")
    _refused("state_unsafe", lambda: ms.sync(bound, "helper"))


def test_the_state_stays_out_of_the_vaults_commits(bound: Path) -> None:
    out = git(bound, "status", "--porcelain", "--untracked-files=all")
    assert "memory-stores" not in out
    assert not state.ensure_ignored(bound)


# ----- bind and unbind --------------------------------------------------------------------------------


def test_bind_refuses_what_it_cant_use(vault: Path, folder: Path, tmp_path: Path) -> None:
    def bind(name: str = "helper", delegate: str = "grok-personal", at: object = folder, **kw: bool) -> object:
        return ms.bind(vault, name, delegate, str(at), **kw)

    _refused("bad_name", lambda: bind(name="../x"))
    _refused("delegate_not_listed", lambda: bind(delegate="nobody"))
    _refused("delegate_not_listed", lambda: bind(delegate="../x"))
    for at in ("relative", tmp_path / "missing", vault, vault / "knowledge-base", vault.parent):
        _refused("bad_folder", lambda at=at: bind(at=at))  # type: ignore[misc]
    (folder / "scout").mkdir()
    (folder / "scout" / "theirs.md").write_text("theirs", encoding="utf-8")
    _refused("folder_in_use", bind)
    _refused("folder_in_use", lambda: bind(replace=True))
    assert _files(folder) == {"theirs.md": "theirs"} and ms.status(vault) == []


def test_each_store_has_a_folder_of_its_own(bound: Path, folder: Path, tmp_path: Path) -> None:
    (folder / "sub").mkdir()
    other = tmp_path / "other"
    other.mkdir()
    for at in (folder, folder / "sub"):
        _refused("folder_taken", lambda at=at: ms.bind(bound, "second", "duet", str(at)))  # type: ignore[misc]
    _refused("already_bound", lambda: ms.bind(bound, "helper", "grok-personal", str(folder)))
    _refused("already_bound", lambda: ms.bind(bound, "helper", "grok-personal", str(other), replace=True))
    ms.bind(bound, "second", "duet", str(other))
    assert [s["name"] for s in ms.status(bound)] == ["helper", "second"]


def test_replace_starts_a_store_over_in_its_folder(bound: Path, folder: Path) -> None:
    (folder / "scout" / MARKER).unlink()  # the signed state still says whose it is
    ms.bind(bound, "helper", "duet", str(folder), replace=True)
    assert set(_files(folder)) == {GUIDE, MARKER} and ms.status(bound)[0]["last_sync"] is None
    ms.bind(bound, "helper", "duet", str(folder), replace=True)  # nothing there to clear
    (folder / "scout/notes").symlink_to(folder)
    _refused("store_unsafe", lambda: ms.bind(bound, "helper", "duet", str(folder), replace=True))


def test_unbind_deletes_what_scout_put_there_and_only_that(bound: Path, folder: Path) -> None:
    (folder / "scout" / "extra.md").write_text("the agent's", encoding="utf-8")
    result = ms.unbind(bound, "helper")
    assert result.deleted and _files(folder) == {"extra.md": "the agent's"}
    assert ms.status(bound) == []
    _refused("not_bound", lambda: ms.sync(bound, "helper"))


def test_unbind_can_leave_the_files(bound: Path, folder: Path) -> None:
    before = _files(folder)
    ms.unbind(bound, "helper", keep_files=True)
    assert _files(folder) == before and ms.status(bound) == []
    ms.bind(bound, "helper", "grok-personal", str(folder), replace=True)  # still marked as this vault's helper
    assert set(_files(folder)) == {GUIDE, MARKER}


def test_only_the_owner_between_runs(bound: Path, folder: Path) -> None:
    before = _files(folder)
    for env in ({"SCOUT_MODE": "briefing"}, {"SCOUT_READER": "delegate:grok-personal"}):
        for call in (
            lambda env=env: ms.bind(bound, "x", "duet", str(folder), env=env),
            lambda env=env: ms.sync(bound, "helper", env=env),
            lambda env=env: ms.unbind(bound, "helper", env=env),
        ):
            with pytest.raises(rs.RepoSyncError):
                call()
    assert _files(folder) == before


def test_status_says_when_the_vault_has_moved_on(bound: Path) -> None:
    assert not ms.status(bound)[0]["behind"]
    _edit(bound, PLAIN, lambda t: t + "\nOne more line.\n")
    assert ms.status(bound)[0]["behind"]


def test_the_folder_store_refuses_records_it_has_no_place_for(folder: Path) -> None:
    with pytest.raises(StoreError):
        FolderStore(folder).from_record(dataclasses.replace(ENTITY, kind="fact"))
    assert FolderStore(folder).empty()
    for call in (lambda s: s.check(BINDING, MARK), lambda s: s.prepare(BINDING, MARK)):
        with pytest.raises(StoreError):
            call(FolderStore(folder / "missing"))
    assert not (folder / "missing").exists()
