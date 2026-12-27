import Foundation
import Testing
@testable import Scout

/// The `scoutctl questions list --json` contract.
///
/// `questions.json` is the engine's generated `plugin/engine/tests/fixtures/contract/questions.json`, which the
/// test target bundles (root CLAUDE.md). When it is regenerated, update the pins here.
@Suite("Questions contract")
struct QuestionsContractTests {
    private final class FixtureAnchor {}

    static func sharedFixture() throws -> Data {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "questions", withExtension: "json"))
        return try Data(contentsOf: url)
    }

    static func fixture() throws -> QuestionsDocument { try QuestionsDocument.parse(try sharedFixture()) }

    private func question(_ text: String, in doc: QuestionsDocument) throws -> Question {
        try #require(doc.questions.first { $0.question.hasPrefix(text) })
    }

    @Test func decodesTheCountsAndTheKindsTable() throws {
        let doc = try Self.fixture()
        #expect(doc.schemaVersion == 1)
        #expect(doc.counts == .init(open: 5, snoozed: 1, waiting: 3))
        #expect(doc.questions.count == 9)
        #expect(doc.kinds.map(\.key) == ["gap", "decision", "unsorted"])
        #expect(doc.kinds[0].label == "Knowledge gap")
        #expect(doc.kinds[0].reasons.map(\.key) == ["in-person", "head-only", "private-channel", "pre-scout", "ambiguous-record"])
        #expect(doc.kinds[0].reasons[2] == QuestionReason(key: "private-channel", label: "Outside Scout's reach"))
        #expect(doc.kinds[1].reasons.map(\.key) == ["go-ahead", "pick-one", "keep-or-drop", "standing-rule"])
        #expect(doc.kinds[2].reasons == [QuestionReason(key: "digest", label: "From the digest")])
    }

    @Test func decodesOneQuestionInEveryState() throws {
        let doc = try Self.fixture()
        #expect(Set(doc.questions.map(\.state)) == [.open, .snoozed, .answered, .deciding, .dismissed])

        let answered = try question("Is Priya still", in: doc)
        #expect(answered.state == .answered)
        #expect(answered.answer == .init(text: "Priya, until the end of January.", at: "2026-12-14 10:07"))
        #expect(answered.reason == "in-person" && answered.kind == "gap")

        let deciding = try question("Which bank", in: doc)
        #expect(deciding.state == .deciding && deciding.answer?.text == nil && deciding.answer?.at == "2026-12-14 10:14")

        let dismissed = try question("Did you already pay", in: doc)
        #expect(dismissed.state == .dismissed && dismissed.answer?.text == nil)

        let snoozed = try question("Which vendor", in: doc)
        #expect(snoozed.state == .snoozed && snoozed.snoozedUntil == "2026-12-16" && snoozed.answer == nil)
    }

    @Test func decodesAnOpenQuestionWithADueDateAndWhoAskedIt() throws {
        let q = try question("Should Scout reply", in: try Self.fixture())
        #expect(q.state == .open && q.source == "marker" && q.kind == "decision" && q.reason == "go-ahead")
        #expect(q.due == "2026-12-18" && !q.stale)
        #expect(q.askedAt == "2026-12-13T11:00:00+01:00" && q.askedBy == "consolidation")
        #expect(q.file == "knowledge-base/work/projects/client-renewals.md" && q.line == 9)
        #expect(q.heading == "Open threads" && q.space == "work" && q.about == nil)
        #expect(q.passage == "The audit of PROJ-1234 lands on Friday.")
    }

    @Test func decodesTheStaleQuestionTheContextNoteAndThePrivateSpace() throws {
        let doc = try Self.fixture()
        let stale = try question("Who owns the renewal thread", in: doc)
        #expect(stale.stale && stale.askedBy == "morning-consolidation" && stale.askedAt == "2026-12-01T08:00:00+01:00")
        let context = try question("Does the renewal for", in: doc)
        #expect(context.about == "RENEW" && context.file == "action-items/context/RENEW.md")
        let priv = try question("Do you want Scout to keep", in: doc)
        #expect(priv.space == "personal")
    }

    @Test func decodesTheDigestRow() throws {
        let row = try question("Which template", in: try Self.fixture())
        #expect(row.source == "digest" && row.kind == "unsorted" && row.reason == "digest")
        #expect(row.askedAt == nil && row.askedBy == nil && row.about == "RENEW")
    }

    @Test func decodesTheMalformedMarkerAndTheReaskedQuestion() throws {
        let doc = try Self.fixture()
        #expect(doc.malformed == [.init(file: "knowledge-base/work/projects/vendor-contracts.md", line: 4, text: "[needs:unsure: who knows]")])
        #expect(doc.reasked.count == 1)
        #expect(doc.reasked[0].question == "Who signs the vendor contract for Sam?")
        #expect(doc.reasked[0].dismissed == "2026-12-14")
        #expect(!doc.questions.contains { $0.id == doc.reasked[0].id })
    }

    @Test func refusesASchemaVersionOtherThanOne() throws {
        var text = try #require(String(data: try Self.sharedFixture(), encoding: .utf8))
        text = text.replacingOccurrences(of: "\"schema_version\": 1", with: "\"schema_version\": 2")
        #expect(throws: QuestionsDocument.UnsupportedSchema.self) {
            try QuestionsDocument.parse(Data(text.utf8))
        }
    }
}
