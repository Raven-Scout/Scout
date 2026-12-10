import Foundation
import Testing
@testable import Scout

@Suite("ActionItemsArrangement")
struct ActionItemsArrangementTests {
    private static func task(_ subject: String, indent: Int = 0, key: String? = nil) -> ActionTask {
        ActionTask(
            id: ActionItemsParser.stableID("t|\(key ?? subject)"), lineNumber: 1, done: false,
            subject: subject, plainSubject: subject, body: "", comments: [], deepLinks: [],
            details: [], snoozedUntil: nil, carriedInFrom: nil, indentLevel: indent
        )
    }

    private static func section(_ kind: ActionSection.Kind, _ tasks: [ActionTask]) -> ActionSection {
        ActionSection(
            id: ActionItemsParser.stableID("s|\(kind)"), emoji: "", title: kind.rawValue, kind: kind,
            tasks: tasks, bullets: [], tables: [], subheads: [], collapsed: []
        )
    }

    private static func subjects(_ tasks: [ActionTask]) -> [String] { tasks.map(\.subject) }

    static let sorts: [(ActionItemsDisplay.Sort, [String])] = [
        (.fileOrder,    ["Review PROJ-1234", "Ask Priya", "Call Sam", "Book travel"]),
        (.alphabetical, ["Ask Priya", "Book travel", "Call Sam", "Review PROJ-1234"]),
    ]

    @Test(arguments: sorts)
    func sortOrders(_ sort: ActionItemsDisplay.Sort, _ expected: [String]) {
        let tasks = ["Review PROJ-1234", "Ask Priya", "Call Sam", "Book travel"].map { Self.task($0) }
        #expect(Self.subjects(ActionItemsArrangement.sorted(tasks, by: sort, parents: [:])) == expected)
    }

    @Test func subTasksMoveWithTheirParent() {
        let tasks = [
            Self.task("Zip the release"), Self.task("upload notes", indent: 1),
            Self.task("Ask Alex"), Self.task("draft question", indent: 1), Self.task("send it", indent: 2),
        ]
        let parents = ActionItemsArrangement.parents(in: [Self.section(.todo, tasks)])
        #expect(Self.subjects(ActionItemsArrangement.sorted(tasks, by: .alphabetical, parents: parents)) ==
                ["Ask Alex", "draft question", "send it", "Zip the release", "upload notes"])
    }

    @Test func tiesKeepFileOrder() {
        let tasks = [Self.task("Same", key: "1"), Self.task("Same", key: "2"), Self.task("Same", key: "3")]
        #expect(ActionItemsArrangement.sorted(tasks, by: .alphabetical, parents: [:]).map(\.id) == tasks.map(\.id))
    }

    /// A search removed "Ask Alex" and kept its sub-task. The sub-task must
    /// not ride along with "Zip the release", the task that now sits above it.
    @Test func aSubTaskWhoseParentWasFilteredOutStandsAlone() {
        let zip = Self.task("Zip the release"), upload = Self.task("upload notes", indent: 1)
        let ask = Self.task("Ask Alex"), draft = Self.task("draft question", indent: 1)
        let parents = ActionItemsArrangement.parents(in: [Self.section(.todo, [zip, upload, ask, draft])])
        let filtered = [zip, upload, draft]
        #expect(Self.subjects(ActionItemsArrangement.sorted(filtered, by: .alphabetical, parents: parents)) ==
                ["draft question", "Zip the release", "upload notes"])
    }
}
