import Foundation
import SwiftUI
import Testing
@testable import Scout

/// The rules of a row in the Daily Briefing's List: which quick actions it offers, what a tap does, and
/// what compact density leaves out. How it looks is pinned by the render tests (`TabViewSmokeTests`).
@MainActor
@Suite("Action item row")
struct ActionItemRowTests {
    @Test func anOpenRowOffersDoneSnoozeCopyAndAnAgent() {
        let task = SmokeFixtures.task()
        #expect(ActionItemRow.quickActions(for: task) == [.done, .snooze, .copy, .agent])
    }

    @Test func aSnoozedRowOffersTheSame() {
        // No Unsnooze: the engine has no command for it. Snooze again changes the date.
        let task = SmokeFixtures.task(snoozedUntil: SmokeFixtures.day.addingTimeInterval(86_400))
        #expect(ActionItemRow.quickActions(for: task) == [.done, .snooze, .copy, .agent])
    }

    @Test func aDoneRowOffersReopen() {
        let task = SmokeFixtures.task(done: true)
        #expect(ActionItemRow.quickActions(for: task) == [.reopen])
    }

    @Test func copyAndTheAgentNeedNoWrites() {
        #expect(!ActionItemRow.QuickAction.copy.needsWrites)
        #expect(!ActionItemRow.QuickAction.agent.needsWrites)
        #expect(ActionItemRow.QuickAction.done.needsWrites)
        #expect(ActionItemRow.QuickAction.snooze.needsWrites)
        #expect(ActionItemRow.QuickAction.reopen.needsWrites)
    }

    @Test func compactHidesTheSummary() {
        #expect(ActionItemRow.showsSummary(.comfortable))
        #expect(!ActionItemRow.showsSummary(.compact))
    }

    @Test func workstreamNamesAreReadOnceByTag() {
        let topics = [
            TopicMeta(tag: "BBBB", title: "Release train", session: nil, summary: nil, customTitle: nil),
            TopicMeta(tag: "Ntx", title: "  ", session: nil, summary: nil, customTitle: nil),
            TopicMeta(tag: "IOTA", title: "Old name", session: nil, summary: nil, customTitle: "Room bookings"),
        ]
        // A blank name is no name; the user's name wins; keys are upper-cased as rows look them up.
        #expect(ActionItemRow.workstreamNames(topics) == ["BBBB": "Release train", "IOTA": "Room bookings"])
    }

    @Test func aTapOpensUnlessSelecting() {
        #expect(ActionItemRow.tap(selecting: false) == .open)
        #expect(ActionItemRow.tap(selecting: true) == .toggleSelection)
    }

    private func rowText(_ changes: [String: DayChange], body: String = "", day: Date? = nil,
                         spaces: [String: String] = [:], spaceOptions: [String] = []) async throws -> String {
        let text = "# Day\n## 🟡 To Do\n- [ ] [#XI7391] Review the draft" + body
        let doc = try ActionItemsParser.parse(text: text,
            sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-08.md"), sourceBytes: text.utf8.count)
        let task = try #require(doc.sections.first?.tasks.first)
        let nodes = await AccessibilityTree.nodes(of:
            ActionItemRow(task: task, kind: .todo, displayedDate: SmokeFixtures.day,
                          scoutDirectory: URL(fileURLWithPath: "/tmp"), selection: nil,
                          onOp: { _ in }, open: {})
                .environment(\.briefingRowFacts, BriefingRowFacts(changes: changes, day: day, spaces: spaces, spaceOptions: spaceOptions))
                .environment(\.calendar, BriefingNoteWindow.calendar)
                .environment(\.locale, Locale(identifier: "en_US")))
        return nodes.map { $0.label + " " + $0.value }.joined(separator: "\n")
    }

    @Test func aRowShowsItsDueLabel() async throws {
        let day = BriefingNoteWindow.calendar.date(from: DateComponents(year: 2026, month: 12, day: 11))!
        let text = try await rowText([:], body: " \u{2014} due 2026-12-18", day: day)
        #expect(text.contains("Due Fri 18 Dec"))
        let outsideBriefing = try await rowText([:], body: " \u{2014} due 2026-12-18")
        #expect(!outsideBriefing.contains("Due Fri 18 Dec"))
    }

    @Test func aNewRowSaysNewToday() async throws {
        let text = try await rowText(["XI7391": .new])
        #expect(text.contains("New today"))
        #expect(!text.contains("Changed today"))
        let plain = try await rowText([:])
        #expect(plain.contains("Review the draft"))
        #expect(!plain.contains("New today"))
        #expect(!plain.contains("Changed today"))
    }

    @Test func aChangedRowSaysChangedToday() async throws {
        let text = try await rowText(["XI7391": .changed])
        #expect(text.contains("Changed today"))
        #expect(!text.contains("New today"))
    }

}

extension ActionItemRowTests {
    @Test func aRowShowsItsExplicitSpace() async throws {
        let text = try await rowText([:], spaces: ["XI7391": "svj"], spaceOptions: ["svj"])
        #expect(text.contains("Space Svj"))
    }

    @Test func aRowWithoutSpaceHasNoChip() async throws {
        let text = try await rowText([:], spaceOptions: ["work", "svj"])
        #expect(!text.contains("Space Svj"))
        #expect(!text.contains("Space Work"))
    }
}

extension ActionItemRowTests {
    @Test func theSpaceControlNeedsMultipleSpaces() async {
        let multiple = await AccessibilityTree.nodes(of:
            FilterChipsView(filter: .constant(.default))
                .environment(\.briefingRowFacts, BriefingRowFacts(spaceOptions: ["work", "svj"])))
        #expect(multiple.shows("All spaces"))
        #expect(multiple.shows("Work"))
        #expect(multiple.shows("Svj"))
        let single = await AccessibilityTree.nodes(of:
            FilterChipsView(filter: .constant(.default))
                .environment(\.briefingRowFacts, BriefingRowFacts(spaceOptions: ["svj"])))
        #expect(!single.shows("All spaces"))
    }
}
