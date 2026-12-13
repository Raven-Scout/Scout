import Foundation
import SwiftUI
import Testing
@testable import Scout

@MainActor
@Suite("Rules changed without asking, and the trial count", .serialized)
struct FlaggedEditsTests {
    private static let now = Date(timeIntervalSince1970: 1_800_000_000)

    private static var utc: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }

    /// The last day of "this week": the start of `now`'s day.
    private static var anchor: Date { utc.startOfDay(for: now) }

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

    private static func shown(_ items: [GovernanceBypass]?, part: BypassedStrip.Part,
                              canOpen: @escaping (String) -> Bool = { _ in true }) async -> String {
        let strip = BypassedStrip(items: items, part: part, anchor: anchor, calendar: utc, canOpen: canOpen,
                                  onOpen: { _ in }).frame(width: 700)
        let nodes = await AccessibilityTree.nodes(of: strip, size: CGSize(width: 700, height: 900))
        return nodes.flatMap { [$0.label, $0.value] }.filter { !$0.isEmpty }.joined(separator: "\n")
    }

    // MARK: - The split by week

    @Test("flagged edits all from before this week: nothing this week, one grey line with their count")
    func allBeforeThisWeek() throws {
        let items = try [8, 40, 200].enumerated().map { try Self.flagged($0.offset, hoursAgo: $0.element * 24) }
        let flagged = FlaggedEdits(items, anchor: Self.anchor, calendar: Self.utc)
        #expect(flagged.recent.isEmpty && flagged.recentLine == nil)
        #expect(flagged.older.count == 3)
        let line = try #require(flagged.olderLine(now: Self.now, calendar: Self.utc))
        #expect(line.hasPrefix("Before this week: Scout changed a rule without asking 3 times, most recently on "))
        // "Most recently" is the newest of them.
        let newest = FlaggedEdits.day(items[0].ts, now: Self.now, calendar: Self.utc)
        #expect(line.hasSuffix("most recently on \(newest)."))
    }

    @Test("this week's flagged edits are one told line with their count, never a card")
    func thisWeekIsOneLine() throws {
        let items = try (0..<3).map { try Self.flagged($0, hoursAgo: 24 * $0 + 1) }
        let flagged = FlaggedEdits(items.shuffled(), anchor: Self.anchor, calendar: Self.utc)
        #expect(flagged.recent.map(\.id) == items.map(\.id))   // newest first
        #expect(flagged.recentLine == "Scout changed its own rules without asking 3 times this week.")
        #expect(flagged.older.isEmpty && flagged.olderLine(now: Self.now) == nil)
        let one = FlaggedEdits([items[0]], anchor: Self.anchor, calendar: Self.utc)
        #expect(one.recentLine == "Scout changed one of its own rules without asking this week.")
    }

    @Test("nothing flagged at all: neither line")
    func noneAtAll() {
        let flagged = FlaggedEdits([], anchor: Self.anchor, calendar: Self.utc)
        #expect(flagged.recentLine == nil)
        #expect(flagged.olderLine(now: Self.now) == nil)
    }

    @Test("this week and before split on the seventh local day back, and an edit already undone is in neither")
    func splitAndUndone() throws {
        // Six whole days back is still this week; seven is last week.
        let inside = try Self.flagged(1, hoursAgo: 6 * 24)
        let outside = try Self.flagged(2, hoursAgo: 7 * 24)
        let undoneRecent = try Self.flagged(3, hoursAgo: 2, undone: true)
        let undoneOld = try Self.flagged(4, hoursAgo: 90 * 24, undone: true)
        let flagged = FlaggedEdits([outside, undoneOld, inside, undoneRecent], anchor: Self.anchor, calendar: Self.utc)
        #expect(flagged.recent.map(\.id) == [inside.id])
        #expect(flagged.older.map(\.id) == [outside.id])
        let line = try #require(flagged.olderLine(now: Self.now, calendar: Self.utc))
        #expect(line.contains("without asking once, most recently on "))
        // Only undone ones: nothing to show.
        let quiet = FlaggedEdits([undoneRecent, undoneOld], anchor: Self.anchor, calendar: Self.utc)
        #expect(quiet.recentLine == nil && quiet.olderLine(now: Self.now) == nil)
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

    @Test("this week's part is the told line and See them; the rows wait behind it")
    func stripThisWeek() async throws {
        let items = try (0..<3).map { try Self.flagged($0, hoursAgo: 24 * $0 + 1) }
        let text = await Self.shown(items, part: .thisWeek)
        #expect(text.contains("Scout changed its own rules without asking 3 times this week."), "\(text)")
        #expect(text.contains("See the rules it changed"), "\(text)")
        #expect(!text.contains("Changed privacy rules"), "rows drawn before See them:\n\(text)")
        #expect(!text.contains("Before this week"))
        #expect(!text.contains("in the list below") && !text.contains("settings change"))
        // The backlog part draws nothing for this week's edits.
        let before = await Self.shown(items, part: .before)
        #expect(!before.contains("without asking"), "\(before)")
    }

    @Test("with only old edits the backlog part is one grey line; with none nothing; unknown says so once")
    func stripBacklog() async throws {
        let old = try (0..<3).map { try Self.flagged($0, hoursAgo: 24 * (30 + $0)) }
        let backlog = await Self.shown(old, part: .before)
        #expect(backlog.contains("Scout changed a rule without asking 3 times"), "grey line missing:\n\(backlog)")
        #expect(!backlog.contains("Changed privacy rules"), "old rows drawn before Show:\n\(backlog)")
        let thisWeek = await Self.shown(old, part: .thisWeek)
        #expect(!thisWeek.contains("without asking"), "a line for this week with none in it:\n\(thisWeek)")

        let none = await Self.shown([], part: .before) + (await Self.shown([], part: .thisWeek))
        #expect(!none.contains("without asking"), "something drawn for none:\n\(none)")

        let unknown = await Self.shown(nil, part: .thisWeek)
        #expect(unknown.contains(BypassedStrip.unknownNote), "unknown note missing:\n\(unknown)")
        let unknownBefore = await Self.shown(nil, part: .before)
        #expect(!unknownBefore.contains(BypassedStrip.unknownNote), "said twice:\n\(unknownBefore)")
    }

    @Test("a long backlog opens ten rows at a time, never all at once")
    func olderRowsComeTenAtATime() throws {
        let items = try (0..<23).map { try Self.flagged($0, hoursAgo: 24 * (20 + $0)) }
        let flagged = FlaggedEdits(items.shuffled(), anchor: Self.anchor, calendar: Self.utc)
        #expect(flagged.older.count == 23)
        let first = flagged.olderRows(limit: FlaggedEdits.olderPage)
        #expect(first.count == 10)
        #expect(first.map(\.ts) == first.map(\.ts).sorted(by: >))          // the newest ten
        #expect(first.first?.id == flagged.older.first?.id)
        #expect(flagged.nextOlderCount(limit: 10) == 10)
        #expect(flagged.nextOlderCount(limit: 20) == 3)                      // the last press says how many are left
        #expect(flagged.nextOlderCount(limit: 30) == 0)
        #expect(flagged.olderRows(limit: 30).count == 23)
        #expect(flagged.olderRows(limit: -1).isEmpty)
    }

    // MARK: - Still on trial

    @Test("the trial count is the number of changes on trial, not the few the digest lists")
    func testingCountIsTheTrialRows() throws {
        var rows = try (0..<9).map { try Self.change($0, state: "testing") }
        rows += try (9..<14).map { try Self.change($0, state: "done", verdict: "no clear effect") }
        rows += try (14..<18).map { try Self.change($0, state: "not-tested") }
        #expect(ThisWeekCard.onTrial(rows).count == 9)
        let count = ThisWeekCard.testingCount(rows: rows, listed: 3)
        #expect(count == 9)
        #expect(ThisWeekCard.trialTitle(count, listed: 3) == "Still on trial (9). Ending soonest:")
        #expect(ThisWeekCard.trialTitle(count, listed: 0) == "Still on trial (9)")
        // Nothing on trial: zero, so the section is not drawn.
        #expect(ThisWeekCard.testingCount(rows: Array(rows.dropFirst(9)), listed: 0) == 0)
        // Never fewer than the digest itself lists.
        #expect(ThisWeekCard.testingCount(rows: [], listed: 2) == 2)
        #expect(ThisWeekCard.daysLeft(0) == "ends today")
        #expect(ThisWeekCard.daysLeft(1) == "ends tomorrow")
        #expect(ThisWeekCard.daysLeft(4) == "4 days left")
    }

    @Test("the fixture's trial count equals its rows on trial")
    func fixtureTestingCount() async throws {
        let service = try await LoadedChangesService.make()
        let snapshot = try #require(service.snapshot)
        let trial = snapshot.changes.changes.filter { $0.test.state == "testing" }
        #expect(!trial.isEmpty)
        #expect(ThisWeekCard.testingCount(rows: snapshot.changes.changes, listed: snapshot.digest.testing.count) == trial.count)
    }

    @Test("a trial already shown as one of this week's lines isn't listed again")
    func trialsAreNotSaidTwice() async throws {
        let service = try await LoadedChangesService.make()
        let snapshot = try #require(service.snapshot)
        let anchor = ChangesView.anchor(snapshot, now: Self.now, calendar: Self.utc)
        let week = ChangeWeeks.thisWeek(snapshot.changes.changes, anchor: anchor, calendar: Self.utc)
        #expect(!snapshot.digest.testing.isEmpty)
        #expect(ThisWeekCard.trialsToList(snapshot.digest.testing, week: week).isEmpty)
        let empty = ChangeWeek(index: 0, first: anchor, last: anchor, rows: [])
        #expect(ThisWeekCard.trialsToList(snapshot.digest.testing, week: empty).map(\.id) == snapshot.digest.testing.map(\.id))
    }

    @Test("the week is quiet only when nothing changed, nothing is on trial and no rule was changed without asking")
    func quietWeek() throws {
        let empty = ChangeWeek(index: 0, first: Self.anchor, last: Self.anchor, rows: [])
        #expect(ThisWeekCard.isQuiet(week: empty, testingCount: 0, flagged: [], calendar: Self.utc))
        #expect(!ThisWeekCard.isQuiet(week: empty, testingCount: 1, flagged: [], calendar: Self.utc))
        let busy = ChangeWeek(index: 0, first: Self.anchor, last: Self.anchor, rows: [try Self.change(1, state: "not-tested")])
        #expect(!ThisWeekCard.isQuiet(week: busy, testingCount: 0, flagged: [], calendar: Self.utc))
        let recent = try Self.flagged(1, hoursAgo: 2)
        #expect(!ThisWeekCard.isQuiet(week: empty, testingCount: 0, flagged: [recent], calendar: Self.utc))
        let old = try Self.flagged(2, hoursAgo: 30 * 24)
        #expect(ThisWeekCard.isQuiet(week: empty, testingCount: 0, flagged: [old], calendar: Self.utc))
        // Couldn't say whether any rule was changed: never called quiet.
        #expect(!ThisWeekCard.isQuiet(week: empty, testingCount: 0, flagged: nil, calendar: Self.utc))
    }
}
