import SwiftUI
import Testing
@testable import Scout

@MainActor
@Suite("Changes tab", .serialized)
struct ChangesViewTests {

    @Test("the sidebar badge counts the Needs you rows: what awaits your OK plus changes that look harmful")
    func badgeCountsFromTheLoadedSnapshot() async throws {
        let service = try await LoadedChangesService.make()
        // Fixture: one governance item awaiting OK (the other is approved) and one change that looks harmful.
        #expect(ChangesView.needsYouCount(service.state) == 2)
        // The one-time question, once the engine has said it is unanswered, is a row too.
        #expect(ChangesView.needsYouCount(service.state, consent: .notAsked) == 3)
        #expect(ChangesView.needsYouCount(service.state, consent: .yes) == 2)
    }

    @Test("no change rows count unless the snapshot is loaded; the question still does")
    func noBadgeWhenNotLoaded() {
        for state: ChangesService.State in [.idle, .loading, .unsupported, .failed("x")] {
            #expect(ChangesView.needsYouCount(state) == 0)
            #expect(ChangesView.needsYouCount(state, consent: .notAsked) == 1)
        }
    }

    @Test("a harmful change that was already undone does not need you")
    func undoneHarmfulDoesNotCount() async throws {
        let service = try await LoadedChangesService.make()
        let snapshot = try #require(service.snapshot)
        let suspect = try #require(snapshot.changes.changes.first { $0.test.suspect })
        #expect(NeedsYou.harmful(snapshot.changes.changes).map(\.id) == [suspect.id])
        #expect(VerdictMark.of(ChangeTest(suspect: true, rolledBackBy: "chg-000000000009")) != .harmful)
        #expect(VerdictMark.of(ChangeTest(state: "done", verdict: "hurt")) == .harmful)
        #expect(VerdictMark.of(ChangeTest(suspect: false)) == nil)
    }

    @Test("the rendered This week card shows plain words, never a bare change id")
    func thisWeekHasNoBareIds() async throws {
        let service = try await LoadedChangesService.make()
        let snapshot = try #require(service.snapshot)
        let rows = snapshot.changes.changes
        let anchor = ChangesView.anchor(snapshot, now: Date(), calendar: Self.utc)
        let week = ChangeWeeks.thisWeek(rows, anchor: anchor, calendar: Self.utc)
        let card = ThisWeekCard(week: week, testing: snapshot.digest.testing,
                                testingCount: ThisWeekCard.testingCount(rows: rows, listed: snapshot.digest.testing.count),
                                flagged: [], showsFlagged: true, anchor: anchor, calendar: Self.utc,
                                canOpen: { _ in true }, onOpen: { _ in })
        // Read what the card actually draws, from the accessibility tree.
        let nodes = await AccessibilityTree.nodes(of: card.frame(width: 700), size: CGSize(width: 700, height: 900))
        let shown = nodes.flatMap { [$0.label, $0.value] }.filter { !$0.isEmpty }
        let all = shown.joined(separator: "\n")
        for text in shown { #expect(!text.contains("chg-"), "bare id in: \(text)") }
        #expect(all.contains(ThisWeekCard.worksTitle(3)), "works heading missing:\n\(all)")
        for summary in ["A rollback change", "A brain-edit change", "A phase change"] {
            #expect(all.contains(summary), "\(summary) missing:\n\(all)")
        }
        // The rest of the week is counted on one line, its rows one click away.
        #expect(all.contains("1 fix to its own scripts and checks"), "\(all)")
        #expect(!all.contains("A driver change"), "a counted change drawn before Show:\n\(all)")
        // Every listed trial is already a line above: the trial heading counts them and lists none twice.
        #expect(all.contains("Still on trial (3)"), "\(all)")
        for gone in ["Up next", "shown below", "What it learned", "Testing now", "Your engagement"] {
            #expect(!all.contains(gone), "\(gone) is still on the card:\n\(all)")
        }
    }

    private static var utc: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }

    @Test("the Changes tab renders loaded, unsupported, failed and loading")
    func rendersEveryState() async throws {
        let loaded = try await LoadedChangesService.make()
        let decisions = LoadedChangesService.decisions()
        ViewHost.render(ChangesView().environmentObject(loaded).environmentObject(decisions))

        let runner = RuleBasedRunner()   // no rules: the read can't run, so the state is .failed
        let failed = ChangesService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, runner: runner,
                                    logsDirectory: URL(fileURLWithPath: "/tmp/none-\(UUID().uuidString)"),
                                    pendingDirectory: URL(fileURLWithPath: "/tmp/none-\(UUID().uuidString)"),
                                    fileEvents: NoopFS())
        ViewHost.render(ChangesView().environmentObject(failed).environmentObject(decisions))   // .idle
        await failed.refresh()
        #expect(failed.state == .failed("Couldn't run Scout's engine."))
        ViewHost.render(ChangesView().environmentObject(failed).environmentObject(decisions))
    }

    @Test("the only banner says the history is unconfirmed; a calibrating history adds none")
    func bannerCopy() async throws {
        let service = try await LoadedChangesService.make()
        let changes = try #require(service.snapshot).changes
        #expect(changes.verified == false)
        #expect(changes.calibrating == true)
        #expect(ChangesView.bannerTitles(for: changes) == [
            "Scout couldn't confirm this history just now, so Undo is off.",
        ])
        #expect(ChangesView.unsupportedMessage == "Update Scout's engine to see this page.")
    }
}
