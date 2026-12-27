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
    }

    @Test("the profile's sort orders each column and keeps sub-tasks with their parent")
    func sortsWithinAColumn() {
        let source = [section(.todo, [
            BoardFixture.task("Beta"), BoardFixture.task("Under beta", indent: 1), BoardFixture.task("Alpha"),
        ])]
        let parents = ActionItemsArrangement.parents(in: source)
        let cols = ActionBoardColumn.columns(from: source, sort: .alphabetical, parents: parents)
        #expect(cols[1].tasks.map(\.subject) == ["Alpha", "Beta", "Under beta"])
        #expect(ActionBoardColumn.columns(from: source)[1].tasks.map(\.subject) == ["Beta", "Under beta", "Alpha"])
    }
}
