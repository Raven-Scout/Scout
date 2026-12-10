import Foundation
import SwiftUI
import Testing
@testable import Scout

@MainActor
@Suite("Rules changed without asking, and the testing count", .serialized)
struct FlaggedEditsTests {
    private static let now = Date(timeIntervalSince1970: 1_800_000_000)

    private static var utc: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }

    /// A flagged edit `hoursAgo` before `now`.
    private static func flagged(_ n: Int, hoursAgo: Int, undone: Bool = false, change: String? = nil) throws -> GovernanceBypass {
        let ts = ISO8601DateFormatter().string(from: now.addingTimeInterval(-Double(hoursAgo) * 3_600))
        var object: [String: Any] = [
            "id": String(format: "chg-%012d", n), "commit": String(repeating: "0", count: 40), "ts": ts,
            "summary": "A rule edit", "files": [String](), "reasons": ["section:privacy"],
            "words": ["privacy rules"], "undone": undone,
        ]
        if let change { object["change"] = change }
        return try JSONDecoder().decode(GovernanceBypass.self, from: JSONSerialization.data(withJSONObject: object))
    }

    private static func change(_ n: Int, state: String, verdict: String? = nil) throws -> ChangeRow {
        var test: [String: Any] = ["state": state]
        if let verdict { test["verdict"] = verdict }
        let object: [String: Any] = [
            "id": String(format: "chg-%012d", n), "kind": "phase", "summary": "Change \(n)", "commit": "abc1234",
            "ts": "2026-11-16T12:00:00+00:00", "test": test,
        ]
        return try JSONDecoder().decode(ChangeRow.self, from: JSONSerialization.data(withJSONObject: object))
    }

    private static func digest(_ fields: [String: Any] = [:]) throws -> ChangesDigest {
        var object: [String: Any] = ["schema_version": 1, "generated_at": "2026-11-16T12:00:00+00:00"]
        object.merge(fields) { _, new in new }
        return try ChangesDigest.parse(JSONSerialization.data(withJSONObject: object)).get()
    }

    private static func shown(_ items: [GovernanceBypass]?, canOpen: @escaping (String) -> Bool = { _ in true }) async -> String {
        let strip = BypassedStrip(items: items, now: now, canOpen: canOpen, onOpen: { _ in }).frame(width: 700)
        let nodes = await AccessibilityTree.nodes(of: strip, size: CGSize(width: 700, height: 900))
        return nodes.flatMap { [$0.label, $0.value] }.filter { !$0.isEmpty }.joined(separator: "\n")
    }

    // MARK: - The split by age

    @Test("flagged edits all older than 14 days: no card, one grey line with their count")
    func allOlderThanTwoWeeks() throws {
        let items = try [15, 40, 200].enumerated().map { try Self.flagged($0.offset, hoursAgo: $0.element * 24) }
        let flagged = FlaggedEdits(items, now: Self.now)
        #expect(!flagged.showsCard)
        #expect(flagged.rows.isEmpty && flagged.recent.isEmpty)
        #expect(flagged.older.count == 3)
        let line = try #require(flagged.olderLine(now: Self.now, calendar: Self.utc))
        #expect(line.hasPrefix("More than two weeks ago: Scout changed a rule without asking 3 times, most recently on "))
        // "Most recently" is the newest of them.
        let newest = FlaggedEdits.day(items[0].ts, now: Self.now, calendar: Self.utc)
        #expect(line.hasSuffix("most recently on \(newest)."))
    }

    @Test("seven recent flagged edits: five rows, the other two one click away, no grey line")
    func sevenRecentShowFive() throws {
        let items = try (0..<7).map { try Self.flagged($0, hoursAgo: 24 * ($0 + 1)) }
        let flagged = FlaggedEdits(items.shuffled(), now: Self.now)
        #expect(flagged.showsCard)
        #expect(flagged.recent.count == 7)
        #expect(flagged.rows.map(\.id) == items.prefix(5).map(\.id))   // the five newest, newest first
        #expect(flagged.foldedRecentCount == 2)
        #expect(flagged.older.isEmpty)
        #expect(flagged.olderLine(now: Self.now) == nil)
    }

    @Test("nothing flagged at all: neither the card nor the grey line")
    func noneAtAll() {
        let flagged = FlaggedEdits([], now: Self.now)
        #expect(!flagged.showsCard)
        #expect(flagged.rows.isEmpty && flagged.foldedRecentCount == 0)
        #expect(flagged.olderLine(now: Self.now) == nil)
    }

    @Test("recent and older split at 14 days, and an edit already undone is in neither")
    func splitAndUndone() throws {
        let justInside = try Self.flagged(1, hoursAgo: 14 * 24 - 1)
        let justOutside = try Self.flagged(2, hoursAgo: 14 * 24 + 1)
        let undoneRecent = try Self.flagged(3, hoursAgo: 2, undone: true)
        let undoneOld = try Self.flagged(4, hoursAgo: 90 * 24, undone: true)
        let flagged = FlaggedEdits([justOutside, undoneOld, justInside, undoneRecent], now: Self.now)
        #expect(flagged.recent.map(\.id) == [justInside.id])
        #expect(flagged.older.map(\.id) == [justOutside.id])
        #expect(flagged.foldedRecentCount == 0)
        let line = try #require(flagged.olderLine(now: Self.now, calendar: Self.utc))
        #expect(line.contains("without asking once, most recently on "))
        // Only undone ones: nothing to show.
        let quiet = FlaggedEdits([undoneRecent, undoneOld], now: Self.now)
        #expect(!quiet.showsCard && quiet.olderLine(now: Self.now) == nil)
    }

    @Test("a day carries its year only when that is not this year")
    func dayNamesTheYearWhenItDiffers() {
        let thisYear = Self.now.addingTimeInterval(-5 * 86_400)
        let lastYear = Self.now.addingTimeInterval(-200 * 86_400)
        let year = String(Self.utc.component(.year, from: Self.now))
        let lastYearName = String(Self.utc.component(.year, from: lastYear))
        #expect(year != lastYearName)
        #expect(!FlaggedEdits.day(thisYear, now: Self.now, calendar: Self.utc).contains(year))
        #expect(FlaggedEdits.day(lastYear, now: Self.now, calendar: Self.utc).contains(lastYearName))
    }

    // MARK: - What the strip draws

    @Test("the strip draws the title and five rows for seven recent edits, and says how many more")
    func stripWithRecentEdits() async throws {
        let items = try (0..<7).map { try Self.flagged($0, hoursAgo: 24 * ($0 + 1)) }
        let text = await Self.shown(items)
        #expect(text.contains(FlaggedEdits.title), "title missing:\n\(text)")
        #expect(text.contains("Changed privacy rules"), "rows missing:\n\(text)")
        #expect(text.contains(BypassedStrip.showMoreLabel(2)), "fold line missing:\n\(text)")
        #expect(!text.contains("More than two weeks ago"))
        #expect(!text.contains("in the list below") && !text.contains("settings change"))
    }

    @Test("with only old edits the strip is one grey line; with none it draws nothing; unknown says so")
    func stripWithoutRecentEdits() async throws {
        let old = try (0..<3).map { try Self.flagged($0, hoursAgo: 24 * (30 + $0)) }
        let backlog = await Self.shown(old)
        #expect(!backlog.contains(FlaggedEdits.title), "card drawn for old edits:\n\(backlog)")
        #expect(backlog.contains("Scout changed a rule without asking 3 times"), "grey line missing:\n\(backlog)")
        #expect(!backlog.contains("Changed privacy rules"), "old rows drawn before Show:\n\(backlog)")

        let none = await Self.shown([])
        #expect(!none.contains(FlaggedEdits.title) && !none.contains("without asking"), "something drawn for none:\n\(none)")

        let unknown = await Self.shown(nil)
        #expect(unknown.contains(BypassedStrip.unknownNote), "unknown note missing:\n\(unknown)")
    }

    // MARK: - Testing now

    @Test("a long backlog opens ten rows at a time, never all at once")
    func olderRowsComeTenAtATime() throws {
        let items = try (0..<53).map { try Self.flagged($0, hoursAgo: 24 * (20 + $0)) }
        let flagged = FlaggedEdits(items.shuffled(), now: Self.now)
        #expect(flagged.older.count == 53)
        let first = flagged.olderRows(limit: FlaggedEdits.olderPage)
        #expect(first.count == 10)
        #expect(first.map(\.ts) == first.map(\.ts).sorted(by: >))          // the newest ten
        #expect(first.first?.id == flagged.older.first?.id)
        #expect(flagged.nextOlderCount(limit: 10) == 10)
        #expect(flagged.nextOlderCount(limit: 50) == 3)                      // the last press says how many are left
        #expect(flagged.nextOlderCount(limit: 60) == 0)
        #expect(flagged.olderRows(limit: 60).count == 53)
        #expect(flagged.olderRows(limit: -1).isEmpty)
        // A short backlog is all there at once, with no "more" under it.
        let few = FlaggedEdits(Array(items.prefix(3)), now: Self.now)
        #expect(few.olderRows(limit: FlaggedEdits.olderPage).count == 3)
        #expect(few.nextOlderCount(limit: FlaggedEdits.olderPage) == 0)
    }

    @Test("a flagged edit offers Open only when its change has a detail to open")
    func openOnlyWhenThereIsADetail() async throws {
        let withChange = try Self.flagged(1, hoursAgo: 24, change: "chg-000000000001")
        let settings = try Self.flagged(2, hoursAgo: 48)
        let opens = await Self.shown([withChange, settings])
        #expect(opens.components(separatedBy: "Open: ").count - 1 == 1, "\(opens)")
        // Its change has left the list, or has nothing more to say than its card: no button that opens nothing.
        let closed = await Self.shown([withChange, settings], canOpen: { _ in false })
        #expect(!closed.contains("Open"), "\(closed)")
        #expect(closed.contains(FlaggedEdits.title))
    }

    @Test("the Testing now count is the number of changes on trial, not the few the digest lists")
    func testingCountIsTheTrialRows() throws {
        var rows = try (0..<11).map { try Self.change($0, state: "testing") }
        rows += try (11..<16).map { try Self.change($0, state: "done", verdict: "no clear effect") }
        rows += try (16..<20).map { try Self.change($0, state: "not-tested") }
        #expect(DigestCard.onTrial(rows).count == 11)
        let count = DigestCard.testingCount(rows: rows, listed: 3)
        #expect(count == DigestCard.onTrial(rows).count)
        #expect(DigestCard.testingTitle(count) == "Testing now (11)")
        #expect(DigestCard.testingNote(count: count, listed: 3) == "Only the 3 ending soonest are listed.")
        #expect(DigestCard.testingNote(count: 2, listed: 1) == "Only the one ending soonest is listed.")
        // Everything on trial is listed, or nothing is: no note.
        #expect(DigestCard.testingNote(count: 3, listed: 3) == nil)
        #expect(DigestCard.testingNote(count: 0, listed: 0) == nil)
        // Nothing on trial: zero, so the section is not drawn.
        #expect(DigestCard.testingCount(rows: Array(rows.dropFirst(11)), listed: 0) == 0)
        // Never fewer than the digest itself lists.
        #expect(DigestCard.testingCount(rows: [], listed: 2) == 2)
    }

    @Test("the fixture's Testing now count equals its rows on trial")
    func fixtureTestingCount() async throws {
        let service = try await LoadedChangesService.make()
        let snapshot = try #require(service.snapshot)
        let trial = snapshot.changes.changes.filter { $0.test.state == "testing" }
        #expect(!trial.isEmpty)
        #expect(DigestCard.testingCount(rows: snapshot.changes.changes, listed: snapshot.digest.testing.count) == trial.count)
    }

    @Test("the card is quiet only when it lists nothing and nothing waits under it")
    func quietCard() throws {
        // Planned work alone is no longer listed, so it does not make the week un-quiet.
        let planned = try Self.digest(["up_next": [["slug": "a-plan", "title": "A plan"]]])
        #expect(DigestCard.isQuiet(planned, testingCount: 0))
        #expect(!DigestCard.isQuiet(planned, testingCount: 1))
        let waiting = try Self.digest(["needs_ok": 1])
        let flagged = try Self.digest(["bypassed": 2])
        let shipped = try Self.digest(["shipped": [["id": "chg-000000000001", "summary": "A change"]]])
        #expect(!DigestCard.isQuiet(waiting, testingCount: 0))
        #expect(!DigestCard.isQuiet(flagged, testingCount: 0))
        #expect(!DigestCard.isQuiet(shipped, testingCount: 0))
    }

    @Test("a finished test gets a pill only when it helped, looks harmful or was undone")
    func learnedMarks() throws {
        func mark(_ verdict: String?, suspect: Bool = false) throws -> VerdictMark? {
            var object: [String: Any] = ["id": "chg-000000000001", "summary": "A change", "suspect": suspect]
            if let verdict { object["verdict"] = verdict }
            let item = try JSONDecoder().decode(DigestLearned.self, from: JSONSerialization.data(withJSONObject: object))
            return DigestCard.mark(item)
        }
        let marks = try [mark("helped"), mark("hurt", suspect: true), mark("no clear effect", suspect: true),
                         mark("rolled back"), mark("no clear effect"), mark("can't tell"), mark(nil)]
        #expect(marks == [.helped, .harmful, .harmful, .undone, nil, nil, nil])
    }
}
