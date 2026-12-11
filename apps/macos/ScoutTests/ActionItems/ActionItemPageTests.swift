import AppKit
import Foundation
import Testing
import SwiftUI
@testable import Scout

/// What the action item page says about an action item, apart from drawing it: its Details facts and the
/// read-only line of an earlier day.
@MainActor
@Suite("Action item page")
struct ActionItemPageTests {
    private static let utc: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "UTC")!
        return c
    }()
    private static let locale = Locale(identifier: "en_US")

    private func found(_ body: String, subject: String) throws -> (task: ActionTask, section: ActionSection) {
        let text = "# Action Items\n\n" + body
        let sections = try ActionItemsParser.parse(text: text, sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-08.md"),
                                                   sourceBytes: text.utf8.count).sections
        let section = try #require(sections.first { $0.tasks.contains { $0.plainSubject.contains(subject) } })
        let task = try #require(section.tasks.first { $0.plainSubject.contains(subject) })
        return (task, section)
    }

    private func day(_ month: Int, _ day: Int) -> Date {
        Self.utc.date(from: DateComponents(year: 2026, month: month, day: day))!
    }

    private func facts(_ pairs: [(String, String)]) -> [ActionItemPage.Fact] {
        pairs.map { ActionItemPage.Fact(label: $0.0, value: $0.1) }
    }

    /// Without a name from `topics.md`, the workstream is the `- Topic:` tag as the day file writes it.
    @Test func factsListOnlyWhatTheAppHas() throws {
        let item = try found("## 🟡 To Do\n- [ ] [#XI7391] Reply to Priya\n  - Topic: #BBBB\n", subject: "Reply")
        let note = TaskContextNote.Note(
            path: "action-items/context/XI7391.md", body: "Waiting on Sam",
            frontmatter: NoteFrontmatter(text: "---\ncreated: 2026-11-30\nupdated: 2026-12-08\n---\nWaiting on Sam\n",
                                         timeZone: Self.utc.timeZone))
        let got = ActionItemPage.facts(task: item.task, section: item.section, note: note,
                                       calendar: Self.utc, locale: Self.locale)
        #expect(got == facts([("Priority", "To Do"), ("Workstream", "#BBBB"), ("Tag", "#XI7391"),
                              ("Note created", "November 30, 2026"), ("Note updated", "December 8, 2026")]))
    }

    @Test func factsWithoutANoteOrWorkstream() throws {
        let item = try found("## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n", subject: "Reply")
        let got = ActionItemPage.facts(task: item.task, section: item.section, note: nil,
                                       calendar: Self.utc, locale: Self.locale)
        #expect(got == facts([("Priority", "Urgent"), ("Tag", "#XI7391")]))
    }

    @Test func theWorkstreamIsNamedWhenTopicsNameIt() throws {
        let item = try found("## 🟡 To Do\n- [ ] [#XI7391] Reply to Priya\n  - Topic: #BBBB\n", subject: "Reply")
        let topics = TopicsFileParser.parse("# Topics\n\n## [#BBBB] Billing cleanup\n## [#IOTA] Rooms\n")
        let name = ActionItemPage.workstreamName(item.task.fields.topic, in: topics)
        #expect(name == "Billing cleanup")
        #expect(ActionItemPage.workstreamName("NTX", in: topics) == nil)
        #expect(ActionItemPage.workstreamName(nil, in: topics) == nil)
        let got = ActionItemPage.facts(task: item.task, section: item.section, note: nil, workstreamName: name,
                                       calendar: Self.utc, locale: Self.locale)
        #expect(got == facts([("Priority", "To Do"), ("Workstream", "Billing cleanup"), ("Tag", "#XI7391")]))
    }

    @Test func factsCarryTheDue() throws {
        let item = try found("## 🟡 To Do\n- [ ] [#XI7391] Reply to Priya \u{2014} due 2026-12-18\n  - Topic: #IOTA\n", subject: "Reply")
        let got = ActionItemPage.facts(task: item.task, section: item.section, note: nil,
                                      day: day(12, 11), calendar: Self.utc, locale: Self.locale)
        #expect(got == facts([("Priority", "To Do"), ("Workstream", "#IOTA"),
                              ("Due", "Fri 18 Dec"), ("Tag", "#XI7391")]))
    }

    @Test func noDueNoFact() throws {
        let item = try found("## 🟡 To Do\n- [ ] [#XI7391] Due diligence pack for Alex \u{2014} send by Friday\n", subject: "Due diligence")
        let got = ActionItemPage.facts(task: item.task, section: item.section, note: nil,
                                      day: day(12, 11), calendar: Self.utc, locale: Self.locale)
        #expect(got == facts([("Priority", "To Do"), ("Tag", "#XI7391")]))
    }

    /// The card's rule with the profile's fields, less a plain "Done": the bar's stamp says that.
    @Test func theStatusChipFollowsTheCardAndTheProfile() throws {
        let open = try found("## 🟡 To Do\n- [ ] [#XI7391] Reply to Priya\n  - estimate: 45m\n", subject: "Reply")
        #expect(ActionItemPage.statusChip(open.task, fields: .init(), today: day(12, 8)) == .plan("45m"))
        #expect(ActionItemPage.statusChip(open.task, fields: .init(plan: false), today: day(12, 8)) == .none)
        let logged = try found("## ✅ Done\n- [x] [#XI7391] Reply to Priya\n  - actual: 1h (2026-12-08)\n",
                               subject: "Reply")
        #expect(ActionItemPage.statusChip(logged.task, fields: .init(), today: day(12, 8)) == .done("Done · 1h"))
        #expect(ActionItemPage.statusChip(logged.task, fields: .init(plan: false), today: day(12, 8)) == .none)
        let plain = try found("## ✅ Done\n- [x] [#XI7391] Reply to Priya\n", subject: "Reply")
        #expect(ActionItemPage.statusChip(plain.task, fields: .init(), today: day(12, 8)) == .none)
    }

    @Test func theCommentBoxShowsOnAWritableDayOrToKeepADraft() {
        #expect(ActionItemPage.showsComposer(dayWritable: true, keepsDraft: false))
        #expect(ActionItemPage.showsComposer(dayWritable: false, keepsDraft: true))
        #expect(!ActionItemPage.showsComposer(dayWritable: false, keepsDraft: false))
    }

    /// One click, one reclaim: the window's turn as first responder between the reclaim's two focus writes
    /// is not a second idle click, but the next click into text (a responder change) is checked at once.
    @Test func theReclaimGateSkipsOnlyItsOwnWindowTurn() {
        var gate = PageReclaimGate()
        var steps: [Bool] = []
        steps.append(gate.shouldReclaim(idle: true))   // a click into text: reclaim
        gate.responderChanged(toWindowOrNothing: true)  // the reclaim clears the focus: the window
        steps.append(gate.shouldReclaim(idle: true))   // that turn is the reclaim's own
        gate.responderChanged(toWindowOrNothing: false) // the page's sink takes the keys
        gate.responderChanged(toWindowOrNothing: false) // a second click into text, right away
        steps.append(gate.shouldReclaim(idle: true))   // reclaimed again, no timer in the way
        gate.responderChanged(toWindowOrNothing: false)
        steps.append(gate.shouldReclaim(idle: false))  // keys in an editor: never
        steps.append(gate.shouldReclaim(idle: true))
        #expect(steps == [true, false, true, false, true])
        #expect(PageReclaimGate.isWindowOrNothing(nil))
        #expect(PageReclaimGate.isWindowOrNothing(NSWindow()))
        #expect(!PageReclaimGate.isWindowOrNothing(NSView()))
    }

    @Test func readOnlyLineNamesTheDay() {
        #expect(ActionItemPage.readOnlyLine(day: day(12, 8), calendar: Self.utc, locale: Self.locale)
                == "Read only: this is Tuesday, December 8.")
    }

    /// "Open on today" keeps the page and looks the action item up in today's file; one that isn't there
    /// says so by its tag. On another day the page says the action item has left that day's file.
    @Test func aMissingActionItemNamesTheDay() {
        let today = day(12, 10)
        let tagged = ActionItemKey(tag: "XI7391", subject: "Reply to Priya")
        let untagged = ActionItemKey(tag: nil, subject: "Reply to Priya")
        #expect(ActionItemsView.missingLine(tagged, displayed: today, today: today, calendar: Self.utc)
                == "#XI7391 is not in today's file.")
        #expect(ActionItemsView.missingLine(untagged, displayed: today, today: today, calendar: Self.utc)
                == "This action item is not in today's file.")
        #expect(ActionItemsView.missingLine(tagged, displayed: day(12, 8), today: today, calendar: Self.utc)
                == "This action item is no longer in this day's file.")
    }
}

/// The page's header rings only when Tab brought the keys (`BriefingPageRing`).
@Suite("BriefingPageRing")
@MainActor
struct BriefingPageRingTests {
    @Test("a Tab key-down brings the ring; another key, or none, does not")
    func tabOnly() {
        #expect(BriefingPageRing.arrivedByTab(isKeyDown: true, keyCode: BriefingPageRing.tabKeyCode))
        #expect(!BriefingPageRing.arrivedByTab(isKeyDown: true, keyCode: 36))   // Return opened the page
        #expect(!BriefingPageRing.arrivedByTab(isKeyDown: true, keyCode: 53))   // Esc left the comment box
        #expect(!BriefingPageRing.arrivedByTab(isKeyDown: false, keyCode: nil))
        #expect(!BriefingPageRing.arrivedByTab(nil))
    }

    @Test("a click is no Tab, and reading it does not raise (keyCode is a key event's only)")
    func aClickIsNoTab() throws {
        let click = try #require(NSEvent.mouseEvent(
            with: .leftMouseUp, location: .zero, modifierFlags: [], timestamp: 0, windowNumber: 0, context: nil,
            eventNumber: 0, clickCount: 1, pressure: 0))
        #expect(!BriefingPageRing.arrivedByTab(click))
        let tab = try #require(NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: [], timestamp: 0, windowNumber: 0, context: nil,
            characters: "\t", charactersIgnoringModifiers: "\t", isARepeat: false, keyCode: BriefingPageRing.tabKeyCode))
        #expect(BriefingPageRing.arrivedByTab(tab))
    }
}

@MainActor
private struct ContextNoteNavigationProbe: View {
    let vault: SmokeVault
    let task: ActionTask
    @State private var target: String?

    var body: some View {
        Group {
            if let target {
                BriefingNoteWindow.page(target, vault: vault)
            } else {
                ActionItemPage(task: task, section: SmokeFixtures.section(kind: .todo, tasks: [task]),
                               displayedDate: SmokeFixtures.day, today: SmokeFixtures.day,
                               scoutDirectory: vault.root,
                               actionItemsDirectory: vault.root.appendingPathComponent("action-items"),
                               crumbs: [], pager: nil, onOp: { _ in }, onBack: {}, onCrumb: { _ in },
                               onPage: { _ in }, openNote: { linked in
                                   let sections = [SmokeFixtures.section(kind: .todo, tasks: [task])]
                                   let route = BriefingLinkRoute.route(for: linked, in: sections,
                                                                       onPageOf: ActionItemKey(task, in: sections))
                                   if case .note(let note) = route { target = note }
                                   else { Issue.record("own context note did not route to a note page") }
                               }, openCrossRef: { _ in }, openOnToday: {})
            }
        }
    }
}

extension ActionItemPageTests {
    private func opensContextNote(fromHeader: Bool) async throws {
        try await KeyWindowGate.run {
            let vault = try SmokeVault()
            defer { vault.tearDown() }
            let url = try #require(TaskContextNote.url(for: "XI7391", scoutDirectory: vault.root))
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try "Waiting on Sam for the numbers.".write(to: url, atomically: true, encoding: .utf8)
            let item = try found("## 🟡 To Do\n- [ ] [#XI7391] Reply to Priya \u{2014} Check [[action-items/context/XI7391|why]] before Friday.\n",
                                 subject: "Reply")
            let window = try await BriefingNoteWindow.open(ContextNoteNavigationProbe(vault: vault, task: item.task))
            defer { window.close() }
            try await BriefingNoteWindow.click(fromHeader ? "action-items/context/XI7391.md" : "why", in: window)
            try await BriefingNoteWindow.assertReadOnlyNote(window, text: "Waiting on Sam for the numbers.")
        }
    }

    @Test func contextNoteOpensFromHeader() async throws {
        try await opensContextNote(fromHeader: true)
    }

    @Test func contextNoteOpensFromWikilink() async throws {
        try await opensContextNote(fromHeader: false)
    }
}
