import Foundation
import Testing
@testable import Scout

/// Sections that hold no action item are shown in one folded block, not dropped. A section with action items
/// or an archive group stays in the main list, and so does a standard section (Parked, Run notes) with nothing
/// in it at all.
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
        subheads: [String] = [],
        collapsed: [ActionSection.CollapsedGroup] = [],
        bulletGroups: [ActionSection.BulletGroup] = [],
        lead: String? = nil
    ) -> ActionSection {
        ActionSection(
            id: ActionItemsParser.stableID("extra|s|\(title)"), emoji: emoji, title: title, kind: kind,
            tasks: tasks, bullets: bullets, tables: tables, subheads: subheads, collapsed: collapsed,
            bulletGroups: bulletGroups, lead: lead
        )
    }

    private static let table = ActionSection.Table(headers: ["Connector", "State"], rows: [["Mail", "ok"]])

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

    /// A standard section (Parked, Run notes) with notes but no action item has no row in the list, so its
    /// notes go to the block rather than nowhere.
    @Test func standardSectionsWithOnlyNotesAreExtra() {
        let parked = Self.section(.neutral, title: "Parked", emoji: "🅿️", bullets: ["Later"])
        let notes = Self.section(.neutral, title: "Run notes & connector availability", emoji: "🪵", bullets: ["ok"])
        let tabled = Self.section(.neutral, title: "Run notes", tables: [Self.table])
        let headed = Self.section(.neutral, title: "Parked ideas", subheads: ["Someday"])
        let split = ExtraSections.split([parked, notes, tabled, headed])
        #expect(split.extra == [parked, notes, tabled, headed])
        #expect(split.main.isEmpty)
    }

    /// A standard section with action items stays a list section; with nothing at all it stays out of the
    /// block too (and the list draws no header for it).
    @Test func standardSectionsWithActionItemsOrNothingStayInMain() {
        let parked = Self.section(.neutral, title: "Parked", tasks: [Self.task("Plan the offsite")], bullets: ["Later"])
        let empty = Self.section(.neutral, title: "Run notes")
        let split = ExtraSections.split([parked, empty])
        #expect(split.main == [parked, empty])
        #expect(split.extra.isEmpty)
        #expect(ListFolding.drawn(split.main) == [parked])
    }

    /// A standard section whose only content is an archive the list draws stays in the list with it.
    @Test func standardSectionWithAnArchiveStaysInMain() {
        let group = ActionSection.CollapsedGroup(
            id: ActionItemsParser.stableID("extra|g|parked"), summary: "Earlier", tasks: [Self.task("Old")],
            bullets: [], tables: [])
        let parked = Self.section(.neutral, title: "Parked", bullets: ["Later"], collapsed: [group])
        #expect(ExtraSections.split([parked]).main == [parked])
    }

    /// The block draws a section's `### ` headings with the lines under them, not only its bullets, so a
    /// section of headings alone still shows them.
    @Test func blockLinesKeepTheSubheads() {
        let headed = Self.section(
            .neutral, title: "Connector notes", bullets: ["Before", "Mail is slow"],
            subheads: ["Mail", "Calendar"],
            bulletGroups: [.init(subhead: nil, bullets: ["Before"]),
                           .init(subhead: "Mail", bullets: ["Mail is slow"]),
                           .init(subhead: "Calendar", bullets: [])])
        #expect(ExtraSections.lines(of: headed) == [
            .text("Before"), .subhead("Mail"), .text("Mail is slow"), .subhead("Calendar"),
        ])
        let lead = Self.section(.neutral, title: "Notes", bullets: ["A paragraph", "x"], subheads: ["H"],
                                bulletGroups: [.init(subhead: "H", bullets: ["x"])], lead: "A paragraph")
        #expect(ExtraSections.lines(of: lead) == [.text("A paragraph"), .subhead("H"), .text("x")])
        // Without headings the bullets are the lines, as before.
        let plain = Self.section(.neutral, title: "Vendor follow-ups", bullets: ["Ask Alex"])
        #expect(ExtraSections.lines(of: plain) == [.text("Ask Alex")])
    }

    /// The block's title names today's file on today and "this day's" file on any other day.
    @Test func blockTitleFollowsTheDay() {
        let calendar = Calendar(identifier: .gregorian)
        let today = calendar.date(from: DateComponents(year: 2026, month: 12, day: 9, hour: 12))!
        let earlier = calendar.date(byAdding: .day, value: -1, to: today)!
        #expect(ExtraSectionsView.title(day: today, today: today, calendar: calendar) == "Also in today's file")
        #expect(ExtraSectionsView.title(day: earlier, today: today, calendar: calendar) == "Also in this day's file")
        #expect(ExtraSectionsView.caption == "sections without action items")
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
        #expect(split.main == [urgent])
        #expect(split.extra == [a, b, parked])
    }

    @Test func statusFilterEmptyingASectionDoesNotMakeItExtra() {
        let doNow = Self.section(.neutral, title: "Do now", emoji: "🚨", tasks: [Self.task("Reply to Priya")])
        let vendors = Self.section(.neutral, title: "Vendor follow-ups", bullets: ["Ask Alex"])
        let document = [doNow, vendors]
        let filter = ActionItemsFilter(kinds: [], status: .done, searchText: "")
        let filtered = document.map(filter.applied(to:))
        #expect(filtered[0].tasks.isEmpty)

        let extra = ExtraSections.split(document).extra
        #expect(extra == [vendors])
        #expect(ExtraSections.removing(extra, from: filtered).map(\.id) == [doNow.id])
    }

    @Test func mergedOpenSectionIsNeverExtra() {
        let urgent = Self.section(.urgent, title: "Urgent", tasks: [Self.task("Call Sam")], bullets: ["Note"])
        let todo = Self.section(.todo, title: "To Do", tasks: [Self.task("Draft PROJ-1234")])
        let vendors = Self.section(.neutral, title: "Vendor follow-ups", bullets: ["Ask Alex"])
        let document = [urgent, todo, vendors]
        let filter = ActionItemsFilter(kinds: [], status: .done, searchText: "")
        let arranged = ActionItemsArrangement.arrange(
            document.map(filter.applied(to:)), parents: [:], sort: .fileOrder, grouping: .none)
        let merged = arranged.sections.first { $0.id == ActionItemsArrangement.mergedSectionID }
        #expect(merged?.tasks.isEmpty == true)

        let extra = ExtraSections.split(document).extra
        #expect(extra == [vendors])
        let main = ExtraSections.removing(extra, from: arranged.sections)
        #expect(main.contains { $0.id == ActionItemsArrangement.mergedSectionID })
        #expect(!main.contains { $0.id == vendors.id })
    }
}
