import Foundation
import Testing
@testable import Scout

/// Sections the contract does not define and that hold no action item are shown in one folded block, not
/// dropped. A section with action items, an archive group, or a standard title stays in the main list.
@Suite("Extra sections")
struct ExtraSectionsTests {

    private static func task(_ subject: String) -> ActionTask {
        ActionTask(
            id: ActionItemsParser.stableID("extra|t|\(subject)"), lineNumber: 1, done: false,
            subject: subject, plainSubject: subject, body: "", comments: [], deepLinks: [],
            details: [], snoozedUntil: nil, carriedInFrom: nil, indentLevel: 0, shortPrefix: nil
        )
    }

    private static func section(
        _ kind: ActionSection.Kind,
        title: String,
        emoji: String = "",
        tasks: [ActionTask] = [],
        bullets: [String] = [],
        tables: [ActionSection.Table] = [],
        collapsed: [ActionSection.CollapsedGroup] = []
    ) -> ActionSection {
        ActionSection(
            id: ActionItemsParser.stableID("extra|s|\(title)"), emoji: emoji, title: title, kind: kind,
            tasks: tasks, bullets: bullets, tables: tables, subheads: [], collapsed: collapsed
        )
    }

    @Test func neutralSectionWithoutActionItemsIsExtra() {
        let vendors = Self.section(.neutral, title: "Vendor follow-ups", bullets: ["Ask Alex about the quote"])
        let split = ExtraSections.split([vendors])
        #expect(split.extra == [vendors])
        #expect(split.main.isEmpty)
    }

    @Test func sectionWithActionItemsStaysInMainWhateverItsHeading() {
        let doNow = Self.section(.neutral, title: "Do now", emoji: "🚨", tasks: [Self.task("Reply to Priya")])
        let split = ExtraSections.split([doNow])
        #expect(split.main == [doNow])
        #expect(split.extra.isEmpty)
    }

    @Test func parkedAndRunNotesStayInMain() {
        let parked = Self.section(.neutral, title: "Parked", emoji: "🅿️", bullets: ["Later"])
        let notes = Self.section(.neutral, title: "Run notes & connector availability", emoji: "🪵", bullets: ["ok"])
        let split = ExtraSections.split([parked, notes])
        #expect(split.main == [parked, notes])
        #expect(split.extra.isEmpty)
    }

    @Test func sectionWithArchiveGroupStaysInMain() {
        let group = ActionSection.CollapsedGroup(
            id: ActionItemsParser.stableID("extra|g"), summary: "Earlier", tasks: [], bullets: ["x"], tables: [])
        let archived = Self.section(.neutral, title: "Older runs", collapsed: [group])
        let split = ExtraSections.split([archived])
        #expect(split.main == [archived])
        #expect(split.extra.isEmpty)
    }

    @Test(arguments: [ActionSection.Kind.urgent, .todo, .watching, .personal, .focus, .meetings, .done, .digest])
    func knownKindsAreNeverExtra(kind: ActionSection.Kind) {
        let known = Self.section(kind, title: "Whatever", bullets: ["A line"])
        let split = ExtraSections.split([known])
        #expect(split.main == [known])
        #expect(split.extra.isEmpty)
    }

    @Test func orderIsFileOrder() {
        let a = Self.section(.neutral, title: "Alpha notes", bullets: ["a"])
        let urgent = Self.section(.urgent, title: "Urgent", tasks: [Self.task("Call Sam")])
        let b = Self.section(.neutral, title: "Beta notes", bullets: ["b"])
        let parked = Self.section(.neutral, title: "Parked", bullets: ["p"])
        let split = ExtraSections.split([a, urgent, b, parked])
        #expect(split.main == [urgent, parked])
        #expect(split.extra == [a, b])
    }
}
