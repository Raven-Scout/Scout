import Foundation
import Testing
@testable import Scout

/// The one Action Items view: what `ActionItemsPage` puts on screen for a
/// day's file, top to bottom, with each item drawn once.
@Suite("Action Items page")
struct ActionItemsPageTests {
    /// The parser reads a `snoozed-until:` day in the Mac's own zone, so the
    /// days here are built in it too.
    private let calendar = Calendar.current

    private func day(_ y: Int, _ m: Int, _ d: Int, hour: Int = 12) -> Date {
        calendar.date(from: DateComponents(year: y, month: m, day: d, hour: hour))!
    }

    private func sections(_ lines: [String]) throws -> [ActionSection] {
        let text = (["# Action Items — 2026-07-20", ""] + lines).joined(separator: "\n")
        let url = URL(fileURLWithPath: "/tmp/action-items-2026-07-20.md")
        return try ActionItemsParser.parse(text: text, sourceURL: url, sourceBytes: text.utf8.count).sections
    }

    private func built(
        _ lines: [String], search: String = "", dismissed: Set<String> = [],
        sort: ActionItemsDisplay.Sort = .fileOrder
    ) throws -> ActionItemsPage {
        ActionItemsPage.build(
            sections: try sections(lines), search: search, dismissed: dismissed, sort: sort,
            fileDate: day(2026, 7, 20, hour: 0), now: day(2026, 7, 20), calendar: calendar)
    }

    private func tags(_ section: ActionSection?) -> [String] {
        (section?.tasks ?? []).compactMap(\.shortPrefix)
    }

    /// Focus's lines in words: "pick 1 #AAAA: why" or "text 2: words".
    private func focus(_ page: ActionItemsPage) -> [String] {
        let tagByID = Dictionary(
            page.sections.flatMap(\.tasks).map { ($0.id, $0.shortPrefix ?? "?") }, uniquingKeysWith: { first, _ in first })
        return page.focusLines.map { line in
            switch line {
            case .pick(let number, let why, let id):
                "pick \(number.map(String.init) ?? "-") #\(tagByID[id] ?? "?"): \(why)"
            case .text(let number, let text, _):
                "text \(number.map(String.init) ?? "-"): \(text)"
            }
        }
    }

    private func states(_ lines: [String], today: Date) throws -> [String: BoardState] {
        let parsed = try sections(lines)
        let states = ActionItemsPage.states(in: parsed, today: today)
        var out: [String: BoardState] = [:]
        for task in parsed.flatMap(ActionItemsPage.allTasks(in:)) {
            if let tag = task.shortPrefix, let state = states[task.id] { out[tag] = state }
        }
        return out
    }

    /// Focus names two items by tag, one from Urgent and one from To Do, with
    /// a line of prose above and a numbered line that names no item.
    private static let busyDay = [
        "## 💡 Today's Focus",
        "",
        "Three things carry the day.",
        "",
        "1. [#AAAA] Reply to Priya, who is blocked until you do.",
        "2. Clear the afternoon for the review.",
        "3. [#CCCC] Send Alex the draft before the call.",
        "",
        "## 🔴 Urgent",
        "- [ ] [#AAAA] **Reply to Priya about the budget**",
        "- [ ] [#BBBB] **Renew the certificate**",
        "## 🟡 To Do",
        "- [ ] [#CCCC] **Send Alex the draft**",
        "- [ ] [#DDDD] **Book the room**",
    ]

    // MARK: - Focus shows the picks as rows

    @Test func focusShowsScoutsPicksAsRowsAndKeepsTheOtherLinesAsText() throws {
        let page = try built(Self.busyDay)
        #expect(focus(page) == [
            "text -: Three things carry the day.",
            "pick 1 #AAAA: Reply to Priya, who is blocked until you do.",
            "text 2: Clear the afternoon for the review.",
            "pick 3 #CCCC: Send Alex the draft before the call.",
        ])
    }

    /// Scout often writes Focus as unnumbered lines, each led by an emoji;
    /// a line that names an open item is still a pick.
    @Test func anUnnumberedFocusLineThatNamesAnItemIsAPick() throws {
        let page = try built([
            "## 💡 Today's Focus",
            "- 📨 Reply to Priya, who is blocked until you do [#AAAA]",
            "- 🗓 Clear the afternoon for the review.",
            "## 🔴 Urgent",
            "- [ ] [#AAAA] **Reply to Priya about the budget**",
            "- [ ] [#BBBB] **Renew the certificate**",
        ])
        #expect(tags(page.sections.first { $0.kind == .focus }) == ["AAAA"])
        #expect(tags(page.sections.first { $0.kind == .urgent }) == ["BBBB"])
        #expect(page.alsoUrgent != nil)
    }

    @Test func anItemThatIsBothUrgentAndInFocusAppearsOnce() throws {
        let page = try built(Self.busyDay)
        #expect(tags(page.sections.first { $0.kind == .focus }) == ["AAAA", "CCCC"])
        #expect(tags(page.sections.first { $0.kind == .urgent }) == ["BBBB"])
        #expect(tags(page.sections.first { $0.kind == .todo }) == ["DDDD"])
        let everyRow = page.sections.flatMap(\.tasks).compactMap(\.shortPrefix)
        #expect(everyRow.sorted() == ["AAAA", "BBBB", "CCCC", "DDDD"])
    }

    /// A pick keeps the stripe of the section it was filed in, and snoozing
    /// it still names that section.
    @Test func aPickRemembersTheSectionItCameFrom() throws {
        let page = try built(Self.busyDay)
        let picks = try #require(page.sections.first { $0.kind == .focus }).tasks
        #expect(picks.map { page.kinds[$0.id] } == [.urgent, .todo])
    }

    @Test func whatIsLeftOfUrgentIsAlsoUrgentFoldedWithItsCount() throws {
        let page = try built(Self.busyDay)
        let urgent = try #require(page.sections.first { $0.kind == .urgent })
        #expect(page.alsoUrgent == urgent.id)
        #expect(page.title(for: urgent) == "Also urgent")
        #expect(ListFolding.count(in: urgent) == 1)
        var folding = ListFolding()
        folding.alsoUrgent = page.alsoUrgent
        #expect(!folding.isOpen(urgent))
    }

    @Test func onADayWithoutPicksUrgentKeepsItsNameAndStaysOpen() throws {
        let page = try built([
            "## 💡 Today's Focus",
            "1. Clear the afternoon for the review.",
            "## 🔴 Urgent",
            "- [ ] [#AAAA] **Reply to Priya about the budget**",
        ])
        let urgent = try #require(page.sections.first { $0.kind == .urgent })
        #expect(page.alsoUrgent == nil)
        #expect(page.title(for: urgent) == urgent.title)
        #expect(ListFolding().isOpen(urgent))
        #expect(focus(page) == ["text 1: Clear the afternoon for the review."])
    }

    @Test func focusTakesAtMostFivePicks() throws {
        let letters = ["AAAA", "BBBB", "CCCC", "DDDD", "EEEE", "FFFF", "GGGG"]
        let lines = ["## 💡 Today's Focus"]
            + letters.enumerated().map { "\($0.offset + 1). [#\($0.element)] Do this one." }
            + ["## 🔴 Urgent"]
            + letters.map { "- [ ] [#\($0)] **Task \($0)**" }
        let page = try built(lines)
        #expect(tags(page.sections.first { $0.kind == .focus }) == Array(letters.prefix(ActionItemsPage.focusLimit)))
        #expect(tags(page.sections.first { $0.kind == .urgent }) == ["FFFF", "GGGG"])
        // The lines past the limit are still read, as text.
        #expect(focus(page).suffix(2) == ["text 6: [#FFFF] Do this one.", "text 7: [#GGGG] Do this one."])
    }

    @Test func aPickTakesItsSubRowsAlong() throws {
        let page = try built([
            "## 💡 Today's Focus",
            "1. [#AAAA] Get the release out.",
            "## 🔴 Urgent",
            "- [ ] [#AAAA] **Ship the release**",
            "  - [ ] **Write the notes**",
            "- [ ] [#BBBB] **Renew the certificate**",
        ])
        let picked = try #require(page.sections.first { $0.kind == .focus }).tasks
        #expect(picked.map(\.plainSubject) == ["Ship the release", "Write the notes"])
        #expect(tags(page.sections.first { $0.kind == .urgent }) == ["BBBB"])
    }

    /// A focus line written before its item was finished or put off: the row
    /// is under Done or Snoozed, so the line would point at nothing to do.
    @Test func aPickWhoseItemIsDoneOrSnoozedIsDropped() throws {
        let page = try built([
            "## 💡 Today's Focus",
            "1. [#AAAA] Already finished.",
            "2. [#BBBB] Put off to Saturday.",
            "3. [#CCCC] Still to do.",
            "## 🔴 Urgent",
            "- [x] [#AAAA] **Finished this morning**",
            "- [ ] [#BBBB] **Put off**",
            "  - snoozed-until: 2026-07-25",
            "- [ ] [#CCCC] **Still open**",
        ])
        #expect(focus(page) == ["pick 3 #CCCC: Still to do."])
    }

    @Test func focusWithEveryLineDroppedIsNotDrawn() throws {
        let page = try built([
            "## 💡 Today's Focus",
            "1. [#AAAA] Already finished.",
            "## 🔴 Urgent",
            "- [x] [#AAAA] **Finished this morning**",
            "- [ ] [#BBBB] **Renew the certificate**",
        ])
        #expect(!ListFolding.drawn(page.sections).contains { $0.kind == .focus })
        // No pick on top, so Urgent is the page's first section, open.
        #expect(page.alsoUrgent == nil)
    }

    @Test func aSetAsideItemIsNeverAPick() throws {
        let page = try built([
            "## 💡 Today's Focus",
            "1. [#PARK] Maybe look at this again.",
            "## 🅿️ Parked",
            "- [ ] [#PARK] **Revisit later**",
        ])
        #expect(focus(page) == ["text 1: [#PARK] Maybe look at this again."])
        let parked = try #require(page.sections.first { BoardState.isParked($0) })
        #expect(page.title(for: parked) == "Set aside")
        #expect(tags(parked) == ["PARK"])
    }

    // MARK: - Done and Snoozed

    /// Ticking an item in the app rewrites its line; the page built from the
    /// re-read file has it under Done, not in the section it was filed in.
    @Test func aFinishedItemLeavesItsSectionForDone() throws {
        let page = try built([
            "## 🔴 Urgent",
            "- [x] [#AAAA] **Ticked a moment ago**",
            "- [ ] [#BBBB] **Still open**",
        ])
        #expect(tags(page.sections.first { $0.kind == .urgent }) == ["BBBB"])
        let done = try #require(page.sections.first { $0.kind == .done })
        #expect(done.id == ActionItemsPage.doneSectionID)
        #expect(tags(done) == ["AAAA"])
    }

    @Test func finishedItemsJoinTheFilesOwnDoneSection() throws {
        let page = try built([
            "## 🟡 To Do",
            "- [x] [#AAAA] **Ticked today**",
            "## ✅ Recently Completed",
            "- [x] [#BBBB] **Done yesterday**",
        ])
        #expect(page.sections.filter { $0.kind == .done }.count == 1)
        #expect(tags(page.sections.first { $0.kind == .done }) == ["BBBB", "AAAA"])
    }

    @Test func snoozedItemsGatherUnderOneLineAboveDone() throws {
        let page = try built([
            "## 🔴 Urgent",
            "- [ ] [#AAAA] **Put off to Saturday**",
            "  - snoozed-until: 2026-07-25",
            "- [ ] [#BBBB] **Snooze ran out yesterday**",
            "  - snoozed-until: 2026-07-19",
            "## 🟡 To Do",
            "- [ ] [#CCCC] **Put off to next week**",
            "  - snoozed-until: 2026-07-30",
            "## ✅ Recently Completed",
            "- [x] [#DDDD] **Done**",
        ])
        let snoozed = try #require(page.sections.first { $0.id == ActionItemsPage.snoozedSectionID })
        #expect(page.title(for: snoozed) == "Snoozed")
        #expect(tags(snoozed) == ["AAAA", "CCCC"])
        #expect(snoozed.tasks.map { page.kinds[$0.id] } == [.urgent, .todo])
        #expect(tags(page.sections.first { $0.kind == .urgent }) == ["BBBB"])
        #expect(page.sections.map(\.id).last == page.sections.first { $0.kind == .done }?.id)
        #expect(page.sections.dropLast().last?.id == ActionItemsPage.snoozedSectionID)
    }

    // MARK: - Where an item stands

    @Test func statesComeFromFieldsSectionsSnoozeAndDone() throws {
        let found = try states([
            "## 🔴 Urgent",
            "- [ ] [#AAAA] **Urgent default**",
            "- [ ] [#BBBB] **Explicit doing**",
            "  - State: doing",
            "- [ ] [#CCCC] **Snoozed**",
            "  - snoozed-until: 2026-07-25",
            "- [ ] [#CCCD] **Snooze passed**",
            "  - snoozed-until: 2026-07-19",
            "- [x] [#DDDD] **Ticked**",
            "## 🟢 Watching",
            "- [ ] [#EEEE] **Watching default**",
        ], today: day(2026, 7, 20))
        #expect(found == [
            "AAAA": .mine, "BBBB": .doing, "CCCC": .hold, "CCCD": .mine, "DDDD": .done, "EEEE": .waiting,
        ])
    }

    @Test func anOpenDependencyBlocksAnItemWithoutAStateField() throws {
        let found = try states([
            "## 🔴 Urgent",
            "- [ ] [#AAAA] **Land the API**",
            "- [ ] [#BBBB] **Ship the UI**",
            "  - Depends: #AAAA",
            "- [ ] [#CCCC] **Needs done work**",
            "  - Depends: #DONE",
            "- [ ] [#DDDD] **Needs missing work**",
            "  - Depends: #GONE",
            "## ✅ Done",
            "- [x] [#DONE] **Finished**",
        ], today: day(2026, 7, 20))
        #expect(found == ["AAAA": .mine, "BBBB": .blocked, "CCCC": .mine, "DDDD": .mine, "DONE": .done])
    }

    @Test func snoozeBeatsDependsAndDependsBeatsState() throws {
        let found = try states([
            "## 🔴 Urgent",
            "- [ ] [#AAAA] **Blocker**",
            "- [ ] [#BBBB] **Snoozed**",
            "  - Depends: #AAAA",
            "  - snoozed-until: 2026-07-25",
            "- [ ] [#CCCC] **Says doing**",
            "  - Depends: #AAAA",
            "  - State: doing",
        ], today: day(2026, 7, 20))
        #expect(found == ["AAAA": .mine, "BBBB": .hold, "CCCC": .blocked])
    }

    @Test func aSetAsideItemIsOnHold() throws {
        let found = try states([
            "## 🅿️ Parked", "- [ ] [#PARK] **Revisit later**", "## 🟡 To Do", "- [ ] [#TODO] **Do it**",
        ], today: day(2026, 7, 20))
        #expect(found == ["PARK": .hold, "TODO": .mine])
    }

    // MARK: - The day on screen

    @Test("today's page is judged at the moment; an older one at the end of its day")
    func referenceDate() {
        let now = day(2026, 11, 19, hour: 15)
        #expect(ActionItemsPage.referenceDate(fileDate: day(2026, 11, 19, hour: 0), now: now, calendar: calendar) == now)
        let past = ActionItemsPage.referenceDate(fileDate: day(2026, 7, 20, hour: 0), now: now, calendar: calendar)
        #expect(calendar.isDate(past, inSameDayAs: day(2026, 7, 20)))
        #expect(past > day(2026, 7, 20, hour: 23))
    }

    @Test("on a past day, an item snoozed to the next day is still put off, as it was then")
    func pastDaySnoozeIsJudgedAgainstThatDay() throws {
        let lines = [
            "## 🔴 Urgent",
            "- [ ] [#AAAA] **Snoozed to the next day**",
            "  - snoozed-until: 2026-07-21",
        ]
        let months = day(2026, 11, 19)
        let asThen = ActionItemsPage.build(
            sections: try sections(lines), fileDate: day(2026, 7, 20, hour: 0), now: months, calendar: calendar)
        #expect(tags(asThen.sections.first { $0.id == ActionItemsPage.snoozedSectionID }) == ["AAAA"])
        // Judged against the real today it would look active.
        #expect(try states(lines, today: months) == ["AAAA": .mine])
    }

    // MARK: - Search and sort

    @Test func aSearchCutsEverySectionToItsMatches() throws {
        let page = try built(Self.busyDay, search: "  Draft ")
        #expect(focus(page) == ["pick 3 #CCCC: Send Alex the draft before the call."])
        let drawn = ListFolding.drawn(page.sections)
        #expect(drawn.map(\.kind) == [.focus])
        #expect(tags(drawn.first) == ["CCCC"])
    }

    @Test func aSearchWithNoMatchLeavesNoRows() throws {
        let page = try built(Self.busyDay, search: "no such thing")
        #expect(!ListFolding.holdsTasks(ListFolding.drawn(page.sections)))
        #expect(page.focusLines.isEmpty)
    }

    @Test func sortingOrdersEachSectionButNotFocus() throws {
        let page = try built(Self.busyDay + ["- [ ] [#EEEE] **Ask Sam for the numbers**"], sort: .alphabetical)
        #expect(tags(page.sections.first { $0.kind == .focus }) == ["AAAA", "CCCC"])
        #expect(tags(page.sections.first { $0.kind == .todo }) == ["EEEE", "DDDD"])
    }

    // MARK: - Inbox and Loose ends

    private static let sideLists = [
        "## 📥 Inbox (2)",
        "- Slack · Oct 10 — [Priya asked about retention](https://acme-co.slack.com/archives/C0123456789/p1700000000000000)",
        "- Linear · Oct 9 — [PROJ-1234 assigned to you](https://linear.app/x/issue/PROJ-1234)",
        "## 🧹 Loose ends",
        "- Delete the stale branch",
    ]

    @Test func eachListShowsItsEntriesMinusTheOnesClosed() throws {
        let page = try built(Self.sideLists, dismissed: ["https://linear.app/x/issue/PROJ-1234"])
        let inbox = try #require(page.sections.first { page.title(for: $0) == "Inbox" })
        #expect(ActionItemsPage.entries(in: inbox).map(\.text) == ["Priya asked about retention"])
        // The header counts what is left, not the number the file wrote.
        #expect(ListFolding.count(in: inbox) == 1)
        let loose = try #require(page.sections.first { page.title(for: $0) == "Loose ends" })
        #expect(ActionItemsPage.entries(in: loose).map(\.text) == ["Delete the stale branch"])
    }

    @Test func aListWithEveryEntryClosedIsNotDrawn() throws {
        let page = try built(Self.sideLists, dismissed: ["Delete the stale branch"])
        #expect(ListFolding.drawn(page.sections).map { page.title(for: $0) } == ["Inbox"])
    }

    @Test func aSearchReachesTheEntries() throws {
        let page = try built(Self.sideLists, search: "retention")
        let drawn = ListFolding.drawn(page.sections)
        #expect(drawn.map { page.title(for: $0) } == ["Inbox"])
        #expect(ActionItemsPage.entries(in: drawn[0]).count == 1)
    }

    @Test func onlyInboxAndLooseEndsAreListsOfEntries() throws {
        let parsed = try sections(Self.sideLists + ["## 🔴 Urgent", "- [ ] [#AAAA] **A task**"])
        #expect(parsed.map(ActionItemsPage.isSideList) == [true, true, false])
        #expect(ActionItemsPage.entries(in: parsed[2]).isEmpty)
    }
}
