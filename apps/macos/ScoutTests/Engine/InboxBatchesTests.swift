import Foundation
import Testing
@testable import Scout

/// Reviewing agents' proposals in batches: the `scoutctl inbox review` documents for it, decoded from the engine's
/// generated `plugin/engine/tests/fixtures/contract/inbox-review.json`. When it is regenerated, update the pins here.
@Suite("Inbox batches")
@MainActor
struct InboxBatchesTests {
    static let fact = "01M7SQD7W00000000000000B00"
    static let other = "01M7SQF2F00000000000000B01"
    static let comment = "01M7SQGX200000000000000B02"
    static let op = "01M7SQJQN00000000000000B03"
    static let batch = "01M7STWY300000000000000E01"

    private static func part(_ key: String) throws -> Data { try InboxReviewTests.part(key) }

    @Test func theDigestSaysWhatEachItemWouldDo() throws {
        let digest = try #require(InboxBatches.digest(try Self.part("digest")))
        #expect(digest.items.count == 19 && digest.counts.waiting == 19 && digest.counts.bulkReady == 4)
        #expect(digest.items.filter(\.ready).map(\.ulid) == [Self.fact, Self.other, Self.comment, Self.op])
        #expect(digest.counts.landing == ["private_note": 11, "comment": 2, "op": 1, "edit": 4, "document": 1])
        #expect(Set(digest.items.flatMap(\.holds)) == ["look_alikes", "escaped", "long", "secret_like", "claim_marks",
                                                       "angle_bracket", "duplicate", "burst", "warm_up"])
        let fact = digest.items[0], op = digest.items[3]
        #expect(fact.firstLine == "The office moves in March." && fact.moreText && fact.about == "Office")
        #expect(op.landing == "op" && op.task == "Book the room" && op.tag == "EF56" && op.status == "limited")
        #expect(digest.items.filter { ["edit", "document"].contains($0.landing) }.allSatisfy { !$0.bulk && !$0.ready })
        #expect(digest.items.allSatisfy { $0.subject == nil } && digest.research == 0)
    }

    @Test func aNoteEditShowsItsExactChangeInEachState() throws {
        let clean = try #require(InboxBatches.shown(try Self.part("show")))
        #expect(clean.state == "clean" && clean.refusal == nil && clean.warnings == ["[verified]"])
        #expect(InboxReview.isSHA256(try #require(clean.resultSHA256)))
        let diff = try #require(clean.diff)
        #expect(diff.contains("-The part ships in March.") && diff.contains("+The part ships in April [verified]."))
        #expect(diff.allSatisfy { [" ", "-", "+", "@"].contains($0.first) })
        for (key, state) in [("show_dirty", "dirty"), ("show_conflict", "conflict"), ("show_missing", "missing")] {
            let shown = try #require(InboxBatches.shown(try Self.part(key)))
            #expect(shown.state == state && shown.refusal != nil && shown.diff == nil && shown.resultSHA256 == nil)
        }
    }

    @Test func aDocumentShowsTheNoteItWouldFile() throws {
        let shown = try #require(InboxBatches.shown(try Self.part("show_document")))
        #expect(shown.landing == "document" && shown.state == nil && shown.refusal == nil && shown.resultSHA256 == nil)
        let diff = try #require(shown.diff)
        #expect(diff.contains("+> - [ ] Order the seeds") && diff.allSatisfy { $0.first == "+" })
    }

    @Test func aBatchIsPreviewedThenDone() throws {
        let preview = try #require(InboxBatches.preview(try Self.part("batch_preview")))
        #expect(preview.action == "accept" && preview.more == 0 && preview.excluded.count == 15)
        #expect(preview.included.map(\.ulid) == [Self.fact, Self.other, Self.comment, Self.op])
        #expect(preview.excluded.allSatisfy { $0.bulk == false || $0.holds?.isEmpty == false })
        #expect(preview.code == preview.digest.prefix(8).uppercased())
        let accept = try #require(InboxBatches.result(try Self.part("batch_accept")))
        #expect(accept.batch == Self.batch && accept.status == "done" && accept.counts == ["accepted": 3, "applied": 1])
        #expect(accept.outcomes[Self.op] == "applied")
        let reject = try #require(InboxBatches.result(try Self.part("batch_reject")))
        #expect(reject.action == "reject" && reject.counts == ["rejected": 2])
    }

    @Test func anUndoLeavesWhatChangedSince() throws {
        let preview = try #require(InboxBatches.undoPreview(try Self.part("undo_preview")))
        #expect(preview.batch == Self.batch && preview.counts == .init(undo: 3, skip: 1))
        #expect(preview.items.map(\.ulid) == [Self.op, Self.comment, Self.other, Self.fact])   // newest first
        #expect(preview.items.filter { $0.code != nil }.map(\.ulid) == [Self.other])
        let undo = try #require(InboxBatches.result(try Self.part("undo")))
        #expect(undo.action == "undo" && undo.counts == ["reverted": 3, "revert_conflict": 1])
    }

    @Test func theHistoryListsBatchesAndSingleItems() throws {
        let history = try #require(InboxBatches.history(try Self.part("batches")))
        #expect(history.batches.map(\.status) == ["interrupted", "done", "done"])
        #expect(history.batches.map(\.action) == ["accept", "reject", "accept"])
        let last = history.batches[2]
        #expect(last.id == Self.batch && last.by == "terminal" && last.undoneAt != nil && last.canUndo)
        #expect(last.items.filter(\.canUndo).map(\.ulid) == [Self.other])
        #expect(history.single.count == 1 && history.single[0].canUndo)
    }

    @Test func aRefusalIsNoneOfThem() throws {
        let refusal = try Self.part("refusal")
        #expect(InboxBatches.digest(refusal) == nil && InboxBatches.shown(refusal) == nil)
        #expect(InboxBatches.preview(refusal) == nil && InboxBatches.result(refusal) == nil)
        #expect(InboxBatches.history(refusal) == nil && InboxBatches.undoPreview(refusal) == nil)
        var obj = try #require(try InboxReviewTests.fixture()["batch_preview"] as? [String: Any])
        obj["digest"] = "abc"
        #expect(InboxBatches.preview(try JSONSerialization.data(withJSONObject: obj)) == nil)
    }
}
