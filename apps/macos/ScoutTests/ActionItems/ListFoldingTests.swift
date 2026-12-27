import Foundation
import Testing
@testable import Scout

/// The List opens short: Focus, Urgent and To Do drawn, every other section one
/// closed header line, nothing for a section with no content. What the reader
/// asks for (a search, a section chip, a link to a row) opens by itself, so a
/// folded line never hides the thing they are looking for.
@MainActor
@Suite("Action Items list folding")
struct ListFoldingTests {

    // MARK: - Fixtures

    private static func task(_ subject: String, body: String = "", tag: String? = nil, done: Bool = false) -> ActionTask {
        ActionTask(
            id: ActionItemsParser.stableID("fold|t|\(subject)"), lineNumber: 1, done: done,
            subject: subject, plainSubject: subject, body: body, comments: [], deepLinks: [],
            details: [], snoozedUntil: nil, carriedInFrom: nil, indentLevel: 0, shortPrefix: tag
        )
    }

    private static func section(
        _ kind: ActionSection.Kind,
        title: String? = nil,
        tasks: [ActionTask] = [],
        bullets: [String] = [],
        tables: [ActionSection.Table] = [],
        collapsed: [ActionSection.CollapsedGroup] = []
    ) -> ActionSection {
        let name = title ?? kind.rawValue
        return ActionSection(
            id: ActionItemsParser.stableID("fold|s|\(name)"), emoji: "", title: name, kind: kind,
            tasks: tasks, bullets: bullets, tables: tables, subheads: [], collapsed: collapsed
        )
    }

    private static let table = ActionSection.Table(
        headers: ["Time", "Meeting"],
        rows: [["09:00", "Planning with Alex"], ["14:00", "Review with Priya"]]
    )

    /// A section of `kind` with something under its header.
    private static func filled(_ kind: ActionSection.Kind) -> ActionSection {
        switch kind {
        case .focus, .digest: return section(kind, bullets: ["Ship the demo first"])
        case .meetings:       return section(kind, tables: [table])
        default:              return section(kind, tasks: [task("Follow up with Sam (\(kind.rawValue))")])
        }
    }

    private static func group(_ summary: String, _ tasks: [ActionTask]) -> ActionSection.CollapsedGroup {
        ActionSection.CollapsedGroup(
            id: ActionItemsParser.stableID("fold|g|\(summary)"), summary: summary,
            tasks: tasks, bullets: [], tables: []
        )
    }

    private static func search(_ text: String) -> ListFolding.Ask { ListFolding.Ask(search: text) }

    /// The sections the page holds for `text`: each one cut down to its
    /// matches, the way `ActionItemsView` filters them before drawing.
    private static func searched(_ sections: [ActionSection], for text: String) -> [ActionSection] {
        let filter = ActionItemsFilter(kinds: [], status: .all, searchText: text)
        return sections.map { filter.applied(to: $0) }
    }

    /// A small day: one urgent item, two personal errands, one being watched, a meeting.
    private static let urgent = section(.urgent, tasks: [task("Reply to Priya about the budget", tag: "IOTA")])
    private static let personal = section(.personal, title: "Personal errands",
                                          tasks: [task("Send Alex the draft"), task("Book the room")])
    private static let watching = section(.watching, tasks: [task("Waiting on Sam for the numbers")])
    private static let meetings = section(.meetings, tables: [table])
    private static let day = [filled(.focus), urgent, personal, watching, meetings]

    // MARK: - How the page opens

    nonisolated static let openKinds: [ActionSection.Kind] = [.focus, .urgent]
    nonisolated static let foldedKinds: [ActionSection.Kind] = [.watching, .personal, .meetings, .done, .digest, .neutral]

    @Test(arguments: openKinds)
    func focusAndUrgentAreDrawnAndNeverFold(_ kind: ActionSection.Kind) {
        let section = Self.filled(kind)
        var folding = ListFolding()
        #expect(ListFolding.neverFolds(section))
        #expect(folding.isOpen(section))
        folding.toggle(section)
        #expect(folding.isOpen(section))
    }

    @Test(arguments: foldedKinds)
    func everyOtherSectionStartsAsOneClosedLine(_ kind: ActionSection.Kind) {
        let section = Self.filled(kind)
        #expect(!ListFolding.neverFolds(section))
        // Still drawn: the header line is there to click.
        #expect(ListFolding.hasContent(section))
        #expect(!ListFolding().isOpen(section))
    }

    /// To Do is the day's work: it is drawn open and a click does not fold it.
    @Test func toDoNeverFolds() {
        let toDo = Self.filled(.todo)
        var folding = ListFolding()
        #expect(ListFolding.neverFolds(toDo))
        #expect(folding.isOpen(toDo))
        folding.toggle(toDo)
        #expect(folding.isOpen(toDo))
    }

    /// "One list" merges the open sections, urgent ones included, into one.
    @Test func theMergedOneListStaysOpen() {
        let merged = ActionSection(
            id: ActionItemsArrangement.mergedSectionID, emoji: "", title: "Open", kind: .neutral,
            tasks: [Self.task("Follow up with Sam")], bullets: [], tables: [], subheads: [], collapsed: []
        )
        #expect(ListFolding().isOpen(merged))
    }

    @Test func aClickOpensASectionAndASecondClickFoldsIt() {
        var folding = ListFolding()
        folding.toggle(Self.personal)
        #expect(folding.isOpen(Self.personal))
        // Opening one leaves the others as they were.
        #expect(!folding.isOpen(Self.watching))
        folding.toggle(Self.personal)
        #expect(!folding.isOpen(Self.personal))
    }

    @Test func anArchiveBlockStartsShutAndOpensOnAClick() {
        let block = Self.group("Older items", [Self.task("Renew the domain")])
        var folding = ListFolding()
        #expect(!folding.isOpen(block))
        folding.toggle(block)
        #expect(folding.isOpen(block))
    }

    // MARK: - Nothing to draw, no header

    @Test func aSectionWithNothingToDrawGetsNoHeader() {
        let empty = [
            // The List draws only tasks for a plain section: bullets alone
            // leave nothing under the header.
            Self.section(.neutral, title: "Notes", bullets: ["A line of prose"]),
            Self.section(.todo, title: "Empty to do"),
            Self.section(.done, title: "Empty done"),
            Self.section(.focus, title: "Empty focus"),
            Self.section(.meetings, title: "Empty meetings"),
            Self.section(.digest, title: "Empty digest"),
        ]
        for section in empty {
            #expect(!ListFolding.hasContent(section), "\(section.title)")
        }
        let drawn = ListFolding.drawn([empty[0], Self.urgent, empty[1], Self.personal, empty[2]])
        #expect(drawn.map(\.id) == [Self.urgent.id, Self.personal.id])
    }

    @Test func aSectionHoldingOnlyAnArchiveBlockIsStillDrawn() {
        let parked = Self.section(.neutral, title: "Parked",
                                  collapsed: [Self.group("Set aside", [Self.task("Renew the domain")])])
        #expect(ListFolding.hasContent(parked))
        #expect(ListFolding.drawn([parked]).count == 1)
    }

    @Test func theHeaderCountsTasksOrMeetings() {
        #expect(ListFolding.count(in: Self.personal) == 2)
        #expect(ListFolding.count(in: Self.meetings) == 2)
        #expect(ListFolding.count(in: Self.filled(.focus)) == nil)
        #expect(ListFolding.count(in: Self.filled(.digest)) == nil)
    }

    // MARK: - A search opens what it finds

    @Test func aSearchHitInAClosedSectionOpensIt() throws {
        let folding = ListFolding()
        #expect(!folding.isOpen(Self.personal))

        let ask = Self.search("alex")
        let sections = Self.searched(Self.day, for: "alex")
        let drawn = ListFolding.drawn(sections)
        // Urgent and Watching hold no match, so they are not drawn at all.
        #expect(!drawn.contains { $0.id == Self.urgent.id })
        #expect(!drawn.contains { $0.id == Self.watching.id })

        let hit = try #require(drawn.first { $0.id == Self.personal.id })
        #expect(hit.tasks.map(\.subject) == ["Send Alex the draft"])
        #expect(folding.isOpen(hit, ask: ask))
        // The match is a row the arrow keys can reach.
        let rows = ActionItemsKeyboardContext.navigableRows(
            in: folding.openSections(in: sections, ask: ask), windows: [:])
        #expect(rows.map(\.subject) == [Self.task("Send Alex the draft").matchableSubject])
    }

    /// The search does not look inside Meetings, so it stays a closed line.
    @Test func aSearchLeavesASectionWithNoHitFolded() throws {
        let sections = Self.searched(Self.day, for: "alex")
        let meetings = try #require(sections.first { $0.kind == .meetings })
        #expect(ListFolding.hasContent(meetings))
        #expect(!ListFolding().isOpen(meetings, ask: Self.search("alex")))
    }

    @Test func aSearchHitInTheDoneListOpensIt() {
        let done = Self.section(.done, tasks: [Self.task("Send Sam the invoice", done: true)])
        let found = Self.searched([done], for: "invoice")[0]
        #expect(!ListFolding().isOpen(done))
        #expect(ListFolding().isOpen(found, ask: Self.search("invoice")))
    }

    @Test func aSearchHitInAnArchiveBlockOpensTheSectionAndTheBlock() throws {
        let parked = Self.section(.neutral, title: "Parked", collapsed: [
            Self.group("Set aside", [Self.task("Renew the domain"), Self.task("Tidy the shared drive")]),
            Self.group("Older still", [Self.task("Archive the old board")]),
        ])
        let folding = ListFolding()
        #expect(!folding.isOpen(parked))

        let ask = Self.search("domain")
        let found = Self.searched([parked], for: "domain")[0]
        #expect(folding.isOpen(found, ask: ask))
        // Only the block with the match is left, and it is open.
        let block = try #require(found.collapsed.first)
        #expect(found.collapsed.count == 1)
        #expect(block.tasks.map(\.subject) == ["Renew the domain"])
        #expect(folding.isOpen(block, ask: ask))
    }

    @Test func aSearchThatMatchesNothingHoldsNoTasks() {
        let sections = ListFolding.drawn(Self.searched(Self.day, for: "no such thing"))
        #expect(!ListFolding.holdsTasks(sections))
        #expect(ListFolding.holdsTasks(ListFolding.drawn(Self.searched(Self.day, for: "alex"))))
    }

    /// The reader can fold a section the search opened; the next search text
    /// opens its matches again, so a match is never left hidden.
    @Test func foldingDuringASearchLastsOnlyForThatSearch() {
        var folding = ListFolding()
        let first = Self.search("alex")
        let hit = Self.searched([Self.personal], for: "alex")[0]
        folding.toggle(hit, ask: first)
        #expect(!folding.isOpen(hit, ask: first))
        folding.toggle(hit, ask: first)
        #expect(folding.isOpen(hit, ask: first))

        folding.toggle(hit, ask: first)
        let next = Self.search("draft")
        let nextHit = Self.searched([Self.personal], for: "draft")[0]
        #expect(folding.isOpen(nextHit, ask: next))
        // With the search cleared the section is the closed line it was.
        #expect(!folding.isOpen(Self.personal))
    }

    @Test func aSectionOpenedByHandIsStillOpenAfterASearch() {
        var folding = ListFolding()
        folding.toggle(Self.personal)
        let ask = Self.search("alex")
        let hit = Self.searched([Self.personal], for: "alex")[0]
        folding.toggle(hit, ask: ask)
        #expect(!folding.isOpen(hit, ask: ask))
        #expect(folding.isOpen(Self.personal))
    }

    // MARK: - A chip or a link opens what it names

    @Test func aSectionChipOpensTheSectionsItNames() {
        let ask = ListFolding.Ask(kinds: [.personal, .meetings])
        #expect(ListFolding().isOpen(Self.personal, ask: ask))
        #expect(ListFolding().isOpen(Self.meetings, ask: ask))
        #expect(!ListFolding().isOpen(Self.watching, ask: ask))
    }

    /// Back from the page of an action item in a folded section: its row is
    /// found, and opening its section puts it on screen for the cursor.
    @Test func aLinkToARowInAFoldedSectionOpensIt() throws {
        let call = Self.task("Call Sam back", tag: "NTX")
        let tagged = Self.section(.personal, tasks: [call])
        let sections = [Self.urgent, Self.personal, tagged]
        var folding = ListFolding()
        #expect(!folding.isOpen(tagged))

        let found = try #require(ActionItemsLayout.revealTarget(in: sections, subject: call.matchableSubject,
                                                                shortPrefix: "NTX"))
        #expect(found.section == tagged.id)
        folding.open(found.section)
        #expect(folding.isOpen(tagged))
        let rows = ActionItemsKeyboardContext.navigableRows(in: folding.openSections(in: sections), windows: [:])
        #expect(rows.contains { $0.id == call.id })
    }

    @Test func aLinkOpensASectionFoldedDuringASearch() {
        var folding = ListFolding()
        let ask = Self.search("alex")
        let hit = Self.searched([Self.personal], for: "alex")[0]
        folding.toggle(hit, ask: ask)
        #expect(!folding.isOpen(hit, ask: ask))
        folding.open(hit.id)
        #expect(folding.isOpen(hit, ask: ask))
        // And it stays open once the search is cleared.
        #expect(folding.isOpen(Self.personal))
    }

    // MARK: - Rows on screen

    /// The arrow keys and Select all take rows that are drawn: a folded
    /// section's rows are not.
    @Test func foldedRowsAreOffTheKeyboardAndOutOfSelectAll() {
        var folding = ListFolding()
        let closed = folding.openSections(in: Self.day)
        #expect(closed.map(\.id) == [Self.day[0].id, Self.urgent.id])
        #expect(ActionItemsLayout.selectableRows(in: closed, windows: [:]).map(\.subject)
                == ["Reply to Priya about the budget"])

        folding.toggle(Self.personal)
        let opened = folding.openSections(in: Self.day)
        #expect(ActionItemsKeyboardContext.navigableRows(in: opened, windows: [:]).count == 3)
        #expect(ActionItemsLayout.shownRows(in: opened, windows: [:]).count == 3)
    }
}
