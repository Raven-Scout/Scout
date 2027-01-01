"""The suite every memory store passes (:class:`scout.memory_stores.store.MemoryStore`).

Subclass :class:`MemoryStoreContract` in a test file and give it a ``store`` fixture.
"""

from __future__ import annotations

import hashlib

from scout.memory_stores.record import MemoryRecord, Source
from scout.memory_stores.store import Binding, MemoryStore

BINDING = Binding(name="helper", delegate="duet", folder="/nowhere", bound_at="2026-01-02T03:04:05+00:00")
MARK = "vault-mark"
NOTE = MemoryRecord(
    scout_id="01HZZZZZZZZZZZZZZZZZZZZZZA",
    kind="note",
    title="Plan",
    text='---\r\ntitle: "Plan"\r\nscout_version: 99\r\n---\r\n\r\n# Plan\r\n\r\nShip it — on time.\r\n',
    path="knowledge-base/topics/plan.md",
    audience="delegate:duet",
    visibility="normal",
    sources=(Source("note", "01HZZZZZZZZZZZZZZZZZZZZZZB", "knowledge-base/people/priya.md"),),
    version=3,
    recorded_at="2026-01-02T03:04:05+00:00",
    commit="abc",
)
ENTITY = MemoryRecord(
    scout_id="01HZZZZZZZZZZZZZZZZZZZZZZB",
    kind="entity",
    title="Priya",
    text="Priya is a person.",
    path="knowledge-base/people/priya.md",
    audience="delegate:duet",
    visibility="normal",
    entity_type="person",
    version=1,
)


class MemoryStoreContract:
    def test_a_record_is_kept_as_written_and_gone_once_deleted(self, store: MemoryStore) -> None:
        store.prepare(BINDING, MARK)
        for record in (NOTE, ENTITY):
            write = store.from_record(record)
            assert store.digest(write.ref) is None and store.read(write.ref) is None
            store.upsert(write)
            store.upsert(write)  # writing it again changes nothing
            assert store.digest(write.ref) == write.digest == hashlib.sha256(write.data).hexdigest()
            assert store.read(write.ref) == write.data
            store.delete(write.ref)
            store.delete(write.ref)  # already gone is fine
            assert store.digest(write.ref) is None

    def test_a_record_always_makes_the_same_write_and_two_records_never_share_a_place(self, store: MemoryStore) -> None:
        assert store.from_record(NOTE) == store.from_record(NOTE)
        assert store.from_record(NOTE).ref != store.from_record(ENTITY).ref

    def test_the_stores_text_holds_the_notes_own_words_and_where_they_are_from(self, store: MemoryStore) -> None:
        text = store.from_record(NOTE).data.decode()
        assert "# Plan\r\n\r\nShip it — on time.\r\n" in text
        assert NOTE.path in text and "knowledge-base/people/priya.md" in text

    def test_check_passes_once_prepared_for_this_binding(self, store: MemoryStore) -> None:
        store.prepare(BINDING, MARK)
        store.check(BINDING, MARK)
