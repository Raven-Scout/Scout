import Testing
import Foundation
@testable import Scout

/// Made-up rows and sections for the board's tests.
enum BoardFixture {
    static func task(
        _ subject: String, done: Bool = false, tag: String? = nil, indent: Int = 0,
        snoozedUntil: Date? = nil, snoozedFrom: ActionSection.Kind? = nil, carried: Date? = nil,
        links: [TaskDeepLink] = [], comments: [TaskComment] = [], plan: TaskPlan = .none, id: UUID = UUID()
    ) -> ActionTask {
        ActionTask(
            id: id, lineNumber: 1, done: done, subject: subject, plainSubject: subject,
            body: "", comments: comments, deepLinks: links, details: [], snoozedUntil: snoozedUntil,
            carriedInFrom: carried, indentLevel: indent, shortPrefix: tag, snoozedFromKind: snoozedFrom, plan: plan
        )
    }

    static func section(
        _ kind: ActionSection.Kind, _ tasks: [ActionTask], title: String? = nil, bullets: [String] = []
    ) -> ActionSection {
        ActionSection(id: UUID(), emoji: "", title: title ?? kind.rawValue, kind: kind,
                      tasks: tasks, bullets: bullets, tables: [], subheads: [], collapsed: [])
    }
}

@Suite("Action board columns")
struct ActionBoardColumnTests {
    private func task(_ subject: String, done: Bool = false, snoozedFrom: ActionSection.Kind? = nil) -> ActionTask {
        BoardFixture.task(subject, done: done, snoozedFrom: snoozedFrom)
    }

    private func section(_ kind: ActionSection.Kind, _ tasks: [ActionTask]) -> ActionSection {
        BoardFixture.section(kind, tasks)
    }

    @Test func alwaysShowsCorePillarsInOrder() {
        let cols = ActionBoardColumn.columns(from: [
            section(.urgent, [task("u")]),
            section(.todo, [task("t")]),
            section(.watching, [task("w")]),
            section(.done, [task("d", done: true)]),
        ])
        #expect(cols.map(\.kind) == [.urgent, .todo, .watching, .done])
        #expect(cols.map(\.title) == ["Urgent", "To Do", "Watching", "Done"])
        #expect(cols.map(\.count) == [1, 1, 1, 1])
    }

    @Test func showsEmptyCorePillars() {
        // No tasks at all — Urgent/To Do/Watching/Done still appear (empty),
        // Personal does not.
        let cols = ActionBoardColumn.columns(from: [])
        #expect(cols.map(\.kind) == [.urgent, .todo, .watching, .done])
        #expect(cols.allSatisfy { $0.count == 0 })
    }

    @Test func personalAppearsOnlyWhenPopulated() {
        let withPersonal = ActionBoardColumn.columns(from: [section(.personal, [task("p")])])
        #expect(withPersonal.map(\.kind) == [.urgent, .todo, .watching, .personal, .done])

        let withoutPersonal = ActionBoardColumn.columns(from: [section(.urgent, [task("u")])])
        #expect(!withoutPersonal.contains { $0.kind == .personal })
    }

    @Test func bucketsBySnoozedFromKind() {
        // A task living in a neutral Snoozed section but originally urgent
        // should land in the Urgent column.
        let cols = ActionBoardColumn.columns(from: [
            section(.neutral, [task("snoozed urgent", snoozedFrom: .urgent)]),
        ])
        #expect(cols.first { $0.kind == .urgent }?.count == 1)
    }

    @Test func ignoresNonStatusSections() {
        // focus / meetings / digest / neutral don't map to columns.
        let cols = ActionBoardColumn.columns(from: [
            section(.focus, [task("f")]),
            section(.meetings, [task("m")]),
            section(.digest, [task("g")]),
            section(.neutral, [task("n")]),
        ])
        #expect(cols.map(\.kind) == [.urgent, .todo, .watching, .done])
        #expect(cols.allSatisfy { $0.count == 0 })
    }

    @Test("a finished item is in Done wherever the file keeps it, even one that was snoozed")
    func finishedItemsAreInDone() {
        let cols = ActionBoardColumn.columns(from: [
            section(.urgent, [task("open"), task("ticked", done: true)]),
            section(.neutral, [task("ticked while snoozed", done: true, snoozedFrom: .todo)]),
            section(.done, [task("filed", done: true, snoozedFrom: .urgent)]),
        ])
        #expect(cols.map(\.count) == [1, 0, 0, 3])
    }

    @Test("a sub-task goes where its parent goes: ticked under an open one, unmarked under a snoozed one")
    func subtasksStayWithTheirParent() {
        let sub = { (title: String, done: Bool) in BoardFixture.task(title, done: done, indent: 1) }
        let cols = ActionBoardColumn.columns(from: [
            section(.todo, [task("Open"), sub("ticked", true), sub("not yet", false)]),
            section(.neutral, [task("Snoozed", snoozedFrom: .urgent), sub("unmarked", false)]),
            section(.done, [task("Shipped", done: true), sub("left over", false)]),
        ])
        #expect(cols.map { $0.tasks.map(\.subject) } == [
            ["Snoozed", "unmarked"], ["Open", "ticked", "not yet"], [], ["Shipped", "left over"],
        ])
    }

    @Test("an open sub-task of a finished item stays in Done but isn't counted as done")
    func openSubtasksOfFinishedItems() throws {
        let cols = ActionBoardColumn.columns(from: [
            section(.todo, [task("Open"), BoardFixture.task("later", indent: 1)]),
            section(.done, [
                task("Shipped", done: true), BoardFixture.task("left over", indent: 1),
                BoardFixture.task("ticked", done: true, indent: 1), task("Also shipped", done: true),
            ]),
        ])
        #expect(cols.map(\.count) == [0, 2, 0, 3])
        #expect(cols.map(\.openSubtasks) == [0, 0, 0, 1])
        #expect(BoardView.doneLabel(cols[3]) == "Done, 3, 1 sub-task still open")
        #expect(BoardView.doneLabel(ActionBoardColumn(kind: .done, title: "Done", tasks: [])) == "Done, 0")
    }

    @Test("a reopened item is found by its tag, else its title, in its own column")
    func findsAReopenedItem() throws {
        let many = (0..<30).map { task("Row \($0)") }
        let cols = ActionBoardColumn.columns(from: [
            section(.todo, many + [BoardFixture.task("Ship it", tag: "IOTA")]),
            section(.done, [task("Gone", done: true)]),
        ])
        let tagged = try #require(ActionBoardColumn.reopened(in: cols, subject: "x", shortPrefix: "IOTA"))
        #expect(tagged.kind == .todo)
        #expect(tagged.index == 30)
        #expect(ActionBoardColumn.reopened(in: cols, subject: "Row 25", shortPrefix: nil)?.index == 25)
        #expect(ActionBoardColumn.reopened(in: cols, subject: "Gone", shortPrefix: nil) == nil)
    }

    // MARK: - The board for a day's file

    @Test("Focus's picks stay in their status column; items set aside are left to the List")
    func boardIsBuiltFromTheFilesOwnSections() {
        let source = [
            BoardFixture.section(.focus, [], bullets: ["#IOTA first, the vendor is waiting"]),
            BoardFixture.section(.urgent, [BoardFixture.task("Reply to Priya", tag: "IOTA")]),
            BoardFixture.section(.todo, [BoardFixture.task("Put off", snoozedUntil: .distantFuture)]),
            BoardFixture.section(.neutral, [task("Parked", snoozedFrom: .todo)], title: "🅿️ Parked"),
        ]
        // The List moves both rows out of their sections; the board must not.
        let page = ActionItemsPage.build(sections: source, fileDate: Date())
        #expect(page.sections.first { $0.kind == .urgent }?.tasks.isEmpty == true)

        let cols = ActionBoardColumn.board(from: source)
        #expect(cols.map { $0.tasks.map(\.subject) } == [["Reply to Priya"], ["Put off"], [], []])
    }

    @Test("a search leaves only its matches, in every column")
    func searchNarrowsTheBoard() {
        let source = [
            section(.urgent, [task("Draft the plan"), task("Call Sam")]),
            section(.done, [task("Old plan", done: true)]),
        ]
        #expect(ActionBoardColumn.board(from: source, search: "  PLAN ").map(\.count) == [1, 0, 0, 1])
        #expect(ActionBoardColumn.board(from: source, search: "nothing like it").allSatisfy { $0.tasks.isEmpty })
        #expect(ActionBoardColumn.board(from: source, search: "  ").map(\.count) == [2, 0, 0, 1])
    }

    @Test("a search that matches a sub-task keeps its parent, and the parent's other sub-tasks")
    func searchKeepsFamilies() {
        let source = [section(.todo, [
            task("Plan the launch"), BoardFixture.task("Book the room", indent: 1), BoardFixture.task("Call Sam", indent: 1),
            task("Something else"),
        ])]
        for needle in ["room", "launch"] {
            #expect(ActionBoardColumn.board(from: source, search: needle)[1].tasks.map(\.subject)
                    == ["Plan the launch", "Book the room", "Call Sam"])
        }
    }

    @Test("the profile's sort orders each column and keeps sub-tasks with their parent")
    func sortsWithinAColumn() {
        let source = [section(.todo, [
            BoardFixture.task("Beta"), BoardFixture.task("Under beta", indent: 1), BoardFixture.task("Alpha"),
        ])]
        let cols = ActionBoardColumn.board(from: source, sort: .alphabetical)
        #expect(cols[1].tasks.map(\.subject) == ["Alpha", "Beta", "Under beta"])
        #expect(ActionBoardColumn.board(from: source)[1].tasks.map(\.subject) == ["Beta", "Under beta", "Alpha"])
    }
}

@Suite("The item open over the board")
struct OpenBoardItemTests {
    private typealias F = BoardFixture

    private func board(_ sections: ActionSection...) -> [ActionBoardColumn] {
        ActionBoardColumn.columns(from: sections)
    }

    private func open(_ task: ActionTask, in columns: [ActionBoardColumn]) throws -> OpenBoardItem {
        let column = try #require(columns.first { $0.tasks.contains { $0.id == task.id } })
        return OpenBoardItem(task: task, column: column)
    }

    @Test("a tagged item is followed to its new row and column, and the panel stays the same one")
    func followsATag() throws {
        let before = F.task("Reply to Priya", tag: "IOTA")
        let item = try open(before, in: board(F.section(.urgent, [before])))
        let after = F.task("Reply to Priya about the terms", done: true, tag: "IOTA")
        let next = try #require(item.followed(in: board(F.section(.urgent, [F.task("New on top")]), F.section(.done, [after]))))
        #expect(next.task.id == after.id)
        #expect(next.column.kind == .done)
        #expect(next.id == item.id)
    }

    @Test("a tagless item keeps its row while the row holds the same title, and is never swapped for a neighbour")
    func followsATitle() throws {
        let row = UUID()
        let before = F.task("Follow up", id: row)
        let item = try open(before, in: board(F.section(.todo, [before])))

        // Two with one title: the row decides.
        let twins = board(F.section(.todo, [F.task("Follow up"), F.task("Follow up", id: row)]))
        #expect(item.followed(in: twins)?.task.id == row)
        // Its row now holds another item, and the item moved.
        let moved = F.task("Follow up")
        #expect(item.followed(in: board(F.section(.todo, [F.task("Other", id: row), moved])))?.task.id == moved.id)
        // Gone, or not sure which one it is: nothing, never the neighbour.
        #expect(item.followed(in: board(F.section(.todo, [F.task("Other", id: row)]))) == nil)
        #expect(item.followed(in: board(F.section(.todo, [F.task("Follow up"), F.task("Follow up")]))) == nil)
        #expect(item.followed(in: []) == nil)
    }

    @Test("a reference opens the item with that tag, whatever its case, but not one the board lacks")
    func opensByTag() {
        let columns = board(F.section(.todo, [F.task("Sub", tag: "NTX", indent: 1), F.task("Ship it", tag: "IOTA")]))
        #expect(OpenBoardItem(tag: "iota", in: columns)?.task.subject == "Ship it")
        #expect(OpenBoardItem(tag: "NTX", in: columns) == nil)
        #expect(OpenBoardItem(tag: "7391K", in: columns) == nil)
    }

    @Test("the panel holds the item's own sub-tasks and stops at the next item")
    func subtasks() throws {
        let parent = F.task("Parent")
        let columns = board(F.section(.todo, [
            parent, F.task("a", indent: 1), F.task("b", indent: 2), F.task("Next"), F.task("c", indent: 1),
        ]))
        let item = try open(parent, in: columns)
        #expect(item.subtasks.map(\.subject) == ["a", "b"])
    }

    @Test("Done and Snooze close the panel; a comment or a reopen leaves it open")
    func closesAfterDoneAndSnooze() {
        #expect(OpenBoardItem.closes(after: .markDone(subject: "x", shortPrefix: nil)))
        #expect(OpenBoardItem.closes(after: .snooze(subject: "x", shortPrefix: nil, until: Date(), fromKind: nil)))
        #expect(!OpenBoardItem.closes(after: .reopen(subject: "x", shortPrefix: nil)))
        #expect(!OpenBoardItem.closes(after: .addComment(subject: "x", shortPrefix: nil, text: "t", author: "alex")))
        #expect(!OpenBoardItem.closes(after: .deleteComment(subject: "x", shortPrefix: nil, selector: .index(1))))
        #expect(!OpenBoardItem.closes(after: .editComment(subject: "x", shortPrefix: nil, selector: .index(1), newText: "t")))
    }
}
