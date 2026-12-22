import Foundation
import Testing
@testable import Scout

/// "Review the oldest 10": which items a pass walks, and what Keep remembers.
@Suite("Action Items review pass")
struct ReviewPassTests {
    private var calendar: Calendar {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "Europe/Prague")!
        return c
    }

    private func day(_ y: Int, _ m: Int, _ d: Int) -> Date {
        calendar.date(from: DateComponents(year: y, month: m, day: d))!
    }

    private func task(
        _ subject: String, tag: String? = nil, carried: Date? = nil, done: Bool = false, indent: Int = 0
    ) -> ActionTask {
        ActionTask(
            id: ActionItemsParser.stableID("review|t|\(subject)"), lineNumber: 1, done: done,
            subject: subject, plainSubject: subject, body: "", comments: [], deepLinks: [],
            details: [], snoozedUntil: nil, carriedInFrom: carried, indentLevel: indent, shortPrefix: tag
        )
    }

    // MARK: - Set-aside items

    @Test func theLongestCarriedItemsComeFirst() {
        let tasks = [
            task("Renew the domain", carried: day(2026, 9, 1)),
            task("Tidy the shared drive"),
            task("Archive the old board", carried: day(2026, 6, 15)),
            task("Reply to Sam", carried: day(2026, 9, 1)),
        ]
        // No carried date means it arrived today: the newest. Ties keep file order.
        #expect(ReviewPass.oldest(tasks, kept: []).map(\.subject) == [
            "Archive the old board", "Renew the domain", "Reply to Sam", "Tidy the shared drive",
        ])
    }

    @Test func aPassWalksTenOpenTopLevelItems() {
        var tasks = (1...14).map { task(String(format: "Item %02d", $0), carried: day(2026, 6, $0)) }
        tasks.append(task("Finished already", carried: day(2026, 1, 1), done: true))
        tasks.append(task("A step under another item", carried: day(2026, 1, 2), indent: 1))
        let pass = ReviewPass.oldest(tasks, kept: [])
        #expect(pass.count == ReviewPass.size)
        #expect(pass.first?.subject == "Item 01")
        #expect(pass.last?.subject == "Item 10")
    }

    @Test func aKeptItemIsNotOfferedAgain() {
        let old = task("Renew the domain", tag: "DOMN", carried: day(2026, 6, 1))
        let newer = task("Tidy the shared drive", carried: day(2026, 8, 1))
        let kept: Set<String> = [ReviewPass.key(for: old)]
        #expect(ReviewPass.oldest([old, newer], kept: kept).map(\.subject) == ["Tidy the shared drive"])
    }

    /// The tag survives a reworded title; an untagged item goes by its title.
    @Test func anItemIsKnownByItsTagElseItsTitle() {
        #expect(ReviewPass.key(for: task("Renew the domain", tag: "domn")) == "task:DOMN")
        #expect(ReviewPass.key(for: task("Renew the domain")) == "task:Renew the domain")
    }

    // MARK: - Inbox and Loose ends entries

    @Test func theEarliestDatedEntriesComeFirst() {
        let entries = [
            "Slack · Oct 10 — Priya asked about retention",
            "Delete the stale branch",
            "Linear · Oct 2 — PROJ-1234 assigned to you",
            "GitHub · Sep 28 — review requested on example-org/web",
        ].map(SideEntry.parse)
        let pass = ReviewPass.oldest(entries, kept: [], fileDate: day(2026, 10, 12), calendar: calendar)
        // An entry whose source names no day comes after the dated ones.
        #expect(pass.map(\.text) == [
            "review requested on example-org/web", "PROJ-1234 assigned to you",
            "Priya asked about retention", "Delete the stale branch",
        ])
        let kept: Set<String> = [ReviewPass.key(for: entries[3])]
        #expect(ReviewPass.oldest(entries, kept: kept, fileDate: day(2026, 10, 12), calendar: calendar).count == 3)
    }

    @Test(arguments: [
        ("Slack · Oct 10", 2026, 10, 10),
        ("Linear · September 3", 2026, 9, 3),
        // A source carries no year: a day after the file's own is last year's.
        ("Slack · Dec 28", 2025, 12, 28),
    ])
    func aSourcesDayIsTheLatestOneNotAfterTheFile(source: String, year: Int, month: Int, dayOfMonth: Int) {
        let found = ReviewPass.day(inSource: source, fileDate: day(2026, 10, 12), calendar: calendar)
        #expect(found == day(year, month, dayOfMonth))
    }

    @Test func aSourceWithoutADayHasNone() {
        #expect(ReviewPass.day(inSource: "GitHub", fileDate: day(2026, 10, 12), calendar: calendar) == nil)
        #expect(ReviewPass.day(inSource: nil, fileDate: day(2026, 10, 12), calendar: calendar) == nil)
    }

    // MARK: - Keep

    @Test func keepHoldsForThirtyDaysThenTheItemComesUpAgain() {
        var kept = ReviewKept()
        kept.keep("task:DOMN", on: day(2026, 10, 1), calendar: calendar)
        #expect(kept.active(on: day(2026, 10, 1), calendar: calendar) == ["task:DOMN"])
        #expect(kept.active(on: day(2026, 10, 30), calendar: calendar) == ["task:DOMN"])
        #expect(kept.active(on: day(2026, 10, 31), calendar: calendar).isEmpty)
    }

    @Test func whatWasKeptSurvivesBeingStored() {
        var kept = ReviewKept()
        kept.keep("task:DOMN", on: day(2026, 10, 1), calendar: calendar)
        kept.keep("entry:Delete the stale branch", on: day(2026, 10, 5), calendar: calendar)
        #expect(ReviewKept(raw: kept.raw) == kept)
        #expect(ReviewKept(raw: "").active(on: day(2026, 10, 5), calendar: calendar).isEmpty)
        // A line that is not `day<TAB>key` is skipped.
        #expect(ReviewKept(raw: "nonsense\n" + kept.raw) == kept)
    }

    @Test func pruningForgetsTheKeepsThatRanOut() {
        var kept = ReviewKept()
        kept.keep("task:OLD", on: day(2026, 8, 1), calendar: calendar)
        kept.keep("task:NEW", on: day(2026, 10, 1), calendar: calendar)
        kept.prune(on: day(2026, 10, 5), calendar: calendar)
        #expect(kept.raw == "2026-10-01\ttask:NEW")
    }

    // MARK: - The offer

    @MainActor
    @Test func theOfferNamesHowManyItWalks() {
        #expect(SectionView.reviewOfferTitle(count: 10) == "Review the oldest 10")
        #expect(SectionView.reviewOfferTitle(count: 3) == "Review the oldest 3")
        #expect(SectionView.reviewOfferTitle(count: 1) == "Review this one")
    }

    /// "Bring back" is a note to Scout, which moves the item on its next run:
    /// the button must not say it happened.
    @MainActor
    @Test func bringBackSaysItWaitsForScoutsNextRun() {
        #expect(SectionView.bringBackHelp.contains("next run"))
        #expect(!ReviewPass.bringBackComment.isEmpty)
    }
}
