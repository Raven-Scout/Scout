import Foundation
import Testing
@testable import Scout

/// The page builds one page of rows per drawn section (`TaskWindow`). With a
/// sort on, the drawn sections are the page's (`ActionItemsPage`), so "Select
/// all", a link to a row and reopening a task all read those, not file order.
@Suite("Action Items rows on screen")
struct ActionItemsRowWindowTests {
    private static func task(_ subject: String, tag: String? = nil) -> ActionTask {
        ActionTask(
            id: ActionItemsParser.stableID("t|\(subject)|\(tag ?? "")"), lineNumber: 1, done: false,
            subject: subject, plainSubject: subject, body: "", comments: [], deepLinks: [],
            details: [], snoozedUntil: nil, carriedInFrom: nil, indentLevel: 0, shortPrefix: tag
        )
    }

    private static func section(
        _ kind: ActionSection.Kind, _ tasks: [ActionTask], bullets: [String] = []
    ) -> ActionSection {
        ActionSection(
            id: ActionItemsParser.stableID("s|\(kind)"), emoji: "", title: kind.rawValue, kind: kind,
            tasks: tasks, bullets: bullets, tables: [], subheads: [], collapsed: []
        )
    }

    /// More open tasks than one page, in the file from Item 25 down to Item 01,
    /// so the first page differs between file order and A-Z.
    private static let todo = section(.todo, (1...25).reversed().map { task(String(format: "Item %02d", $0)) })
    private static let urgent = section(.urgent, [task("Item 30")])

    /// What the page draws for these sections under this sort.
    private static func drawn(_ sections: [ActionSection], sort: ActionItemsDisplay.Sort) -> [ActionSection] {
        ActionItemsPage.build(sections: sections, sort: sort, fileDate: Date()).sections
    }

    @Test(arguments: [(ActionItemsDisplay.Sort.fileOrder, "Item 25"), (.alphabetical, "Item 01")])
    func selectAllTakesTheFirstDrawnPage(sort: ActionItemsDisplay.Sort, first: String) {
        let rows = ActionItemsLayout.selectableRows(in: Self.drawn([Self.todo], sort: sort), windows: [:])
        #expect(rows.count == TaskWindow.pageSize)
        #expect(rows.first?.subject == first)
    }

    @Test func eachSectionPagesItsOwnRows() {
        let rows = ActionItemsLayout.selectableRows(
            in: Self.drawn([Self.urgent, Self.todo], sort: .alphabetical), windows: [:])
        #expect(rows.count == 1 + TaskWindow.pageSize)
    }

    @Test func theDoneListIsShownInFullAndNeverSelected() {
        let done = Self.section(.done, (1...25).map { Self.task(String(format: "Done %02d", $0)) })
        let shown = ActionItemsLayout.shownRows(in: [Self.todo, done], windows: [:])
        #expect(shown.count == TaskWindow.pageSize + 25)
        #expect(ActionItemsLayout.selectableRows(in: [Self.todo, done], windows: [:]).count == TaskWindow.pageSize)
    }

    /// Focus's picks are rows like any other: Select all takes them.
    @Test func focusPicksCanBeSelected() {
        let focus = Self.section(.focus, [], bullets: ["1. [#IOTA] Start with this one."])
        let urgent = Self.section(.urgent, [Self.task("Reply to Priya", tag: "IOTA"), Self.task("Call Sam")])
        let page = ActionItemsPage.build(sections: [focus, urgent], fileDate: Date())
        var folding = ListFolding()
        folding.alsoUrgent = page.alsoUrgent
        // Also urgent is folded, so only the pick is on screen.
        let rows = ActionItemsLayout.selectableRows(in: folding.openSections(in: page.sections), windows: [:])
        #expect(rows.map(\.subject) == ["Reply to Priya"])
    }

    /// A `#TAG` cross-reference chip pages in and scrolls to the tagged row
    /// where the page draws it (Raven-Scout/Scout#380).
    @Test func aCrossReferencedTaskLandsOnItsDrawnRow() throws {
        let tagged = Self.task("Item 25", tag: "IOTA")
        let todo = Self.section(.todo, [tagged] + (1...24).reversed().map { Self.task(String(format: "Item %02d", $0)) })
        let sections = [Self.urgent, todo]
        let fileOrder = try #require(CrossRefLocator.locate(tag: "IOTA", in: Self.drawn(sections, sort: .fileOrder)))
        #expect(fileOrder.sectionID == todo.id)
        #expect(fileOrder.index == 0)
        let sorted = try #require(CrossRefLocator.locate(tag: "IOTA", in: Self.drawn(sections, sort: .alphabetical)))
        #expect(sorted.sectionID == todo.id)
        #expect(sorted.index == 24)
    }

    /// A link to an item Focus picked lands on its row under Focus, the only
    /// place the item is drawn.
    @Test func aCrossReferenceToAPickLandsUnderFocus() throws {
        let focus = Self.section(.focus, [], bullets: ["1. [#IOTA] Start with this one."])
        let urgent = Self.section(.urgent, [Self.task("Call Sam"), Self.task("Reply to Priya", tag: "IOTA")])
        let page = ActionItemsPage.build(sections: [focus, urgent], fileDate: Date())
        let found = try #require(CrossRefLocator.locate(tag: "IOTA", in: page.sections))
        #expect(found.sectionID == focus.id)
        #expect(found.index == 0)
    }

    @Test func aReopenedTaskLandsOnItsDrawnRow() throws {
        let sections = [Self.urgent, Self.todo]
        let item25 = Self.task("Item 25").matchableSubject
        let fileOrder = try #require(ActionItemsLayout.revealTarget(
            in: Self.drawn(sections, sort: .fileOrder), subject: item25, shortPrefix: nil))
        #expect(fileOrder.section == Self.todo.id)
        #expect(fileOrder.index == 0)
        let sorted = try #require(ActionItemsLayout.revealTarget(
            in: Self.drawn(sections, sort: .alphabetical), subject: item25, shortPrefix: nil))
        #expect(sorted.section == Self.todo.id)
        #expect(sorted.index == 24)
    }
}
