import Foundation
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
}
