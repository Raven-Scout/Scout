import Testing
import Foundation
@testable import Scout

/// Inbox and Loose ends entries: how a line is read, which ones were closed,
/// and the row's ×. What the page shows of them is in `ActionItemsPageTests`.
@MainActor
@Suite("Inbox and Loose ends entries")
struct SideEntryTests {
    private var calendar: Calendar {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "Europe/Prague")!
        return c
    }

    private func day(_ y: Int, _ m: Int, _ d: Int, hour: Int = 12) -> Date {
        calendar.date(from: DateComponents(year: y, month: m, day: d, hour: hour))!
    }

    @Test(arguments: [
        ("Slack · Oct 10 — [Priya asked about retention](https://acme-co.slack.com/archives/C0123456789/p1700000000000000)",
         "Priya asked about retention", "https://acme-co.slack.com/archives/C0123456789/p1700000000000000", "Slack · Oct 10"),
        ("Delete the stale branch", "Delete the stale branch", nil, nil),
        ("GitHub — merged branch left behind https://github.com/example-org/web/pull/1",
         "merged branch left behind", "https://github.com/example-org/web/pull/1", "GitHub"),
    ] as [(String, String, String?, String?)])
    func parsesBullets(bullet: String, text: String, url: String?, source: String?) {
        let entry = SideEntry.parse(bullet)
        #expect(entry.text == text)
        #expect(entry.url?.absoluteString == url)
        #expect(entry.source == source)
        #expect(entry.key == url ?? text)
    }

    /// The file writes a count after the name once the list has entries.
    @Test func aSectionIsKnownByItsNameWhateverCountFollows() {
        #expect(SideEntry.section("Inbox (0)", isTitled: "Inbox"))
        #expect(SideEntry.section("loose ends", isTitled: "Loose ends"))
        #expect(!SideEntry.section("Inbox notes", isTitled: "Inbox"))
    }

    @Test func dismissedFileKeys() {
        #expect(DismissedFileLoader.parse("# Dismissed\r\n\r\nProse.\r\n\r\n- https://a.example/1\r\n-  Delete it \t\r\n- \r\n") == [
            "https://a.example/1", "Delete it",
        ])
    }

    @Test("the × says it can be undone")
    func closeHelpMentionsUndo() {
        #expect(SideEntryRow.closeHelp.contains("Undo"))
        #expect(!SideEntryRow.closeHelp.contains("for good"))
    }

    @Test("the × is always drawn, never hidden until hover")
    func closeButtonIsNotHoverOnly() throws {
        let file = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Scout/ActionItems/TopicBoard/SideEntryRow.swift")
        let source = try String(contentsOf: file, encoding: .utf8)
        #expect(!source.contains("opacity(hovering ? 1 : 0)"))
    }

    // MARK: - The Done range a profile may still carry

    @Test func doneRangesCycleAndCoverTheRightDays() {
        let today = day(2026, 10, 10)
        #expect(DoneRange.week.next == .today && DoneRange.today.next == .yesterday && DoneRange.yesterday.next == .week)
        #expect(DoneRange.today.contains(day(2026, 10, 10, hour: 0), today: today, calendar: calendar))
        #expect(!DoneRange.today.contains(day(2026, 10, 9), today: today, calendar: calendar))
        #expect(DoneRange.yesterday.contains(day(2026, 10, 9), today: today, calendar: calendar))
        #expect(DoneRange.week.contains(day(2026, 10, 4, hour: 0), today: today, calendar: calendar))
        #expect(!DoneRange.week.contains(day(2026, 10, 3, hour: 23), today: today, calendar: calendar))
    }

    /// The week is the last seven days, today included: a calendar week
    /// starting Monday held only today's work on a Monday.
    @Test func weekOnAMondayStillReachesBackSevenDays() {
        let monday = day(2026, 10, 12)
        #expect(DoneRange.week.contains(day(2026, 10, 12, hour: 0), today: monday, calendar: calendar))
        #expect(DoneRange.week.contains(day(2026, 10, 9), today: monday, calendar: calendar))
        #expect(DoneRange.week.contains(day(2026, 10, 6, hour: 0), today: monday, calendar: calendar))
        #expect(!DoneRange.week.contains(day(2026, 10, 5, hour: 23), today: monday, calendar: calendar))
    }
}
