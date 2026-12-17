import AppKit
import Foundation
import Testing
import SwiftUI
@testable import Scout

/// What the action item page says about an action item, apart from drawing it: its Details facts and the
/// read-only line of an earlier day.
@MainActor
// The window tests added here share KeyWindowGate. Queue at most one from
// this suite to avoid a convoy ahead of another suite's one-minute limit.
@Suite("Action item page", .serialized)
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

extension ActionItemPageTests {
    private func withContextPage(_ markdown: String, summary: String = "Ask Priya.",
                                 check: @MainActor (NSWindow) async throws -> Void) async throws {
        try await KeyWindowGate.run {
            let vault = try SmokeVault()
            defer { vault.tearDown() }
            let url = try #require(TaskContextNote.url(for: "IOTA", scoutDirectory: vault.root))
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try markdown.write(to: url, atomically: true, encoding: .utf8)
            let item = try found("## 🟡 To Do\n- [ ] [#IOTA] Reply to Priya \u{2014} \(summary)\n", subject: "Reply")
            let window = try await BriefingNoteWindow.open(ActionItemPage(
                task: item.task, section: item.section, displayedDate: day(12, 11), today: day(12, 11),
                scoutDirectory: vault.root, actionItemsDirectory: vault.root.appendingPathComponent("action-items"),
                crumbs: [], pager: nil, onOp: { _ in }, onBack: {}, onCrumb: { _ in }, onPage: { _ in },
                openNote: { _ in }, openCrossRef: { _ in }, openOnToday: {}))
            defer { window.close() }
            try await check(window)
        }
    }

    private func node(_ nodes: [AccessibilityTree.Node], _ text: String) throws -> AccessibilityTree.Node {
        try #require(nodes.first { $0.label == text || $0.value == text })
    }

    @Test func pageShowsSummaryAsLede() async throws {
        try await withContextPage("- 2026-12-11: Sam replied.", summary: "Ask Priya. · -> [[people/priya|Priya]]") { window in
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "Sam replied.")
            let lede = try node(nodes, "Ask Priya.")
            let context = try node(nodes, "Context note")
            #expect(lede.frame.minY > context.frame.maxY)
            #expect(!nodes.shows("Ask Priya. · ->"))
            #expect(nodes.shows("Linked notes"))
        }
    }

    @Test func pageShowsKeyFactsAboveTimeline() async throws {
        try await withContextPage("## Key facts\n- **Owner:** Priya\n- **Due:** Friday\n- **Reference:** PROJ-1234\n"
                                  + "## Timeline\n- 2026-12-11: Sam replied.") { window in
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "Sam replied.")
            let labels = try ["Owner", "Due", "Reference"].map { try node(nodes, $0) }
            let values = try ["Priya", "Friday", "PROJ-1234"].map { try node(nodes, $0) }
            let lede = try node(nodes, "Ask Priya.")
            let context = try node(nodes, "Context note")
            #expect(labels.allSatisfy { $0.frame.midY < lede.frame.minY && $0.frame.midY > context.frame.maxY })
            #expect(abs(labels[0].frame.midY - labels[2].frame.midY) < 2)
            #expect(abs((labels[1].frame.minX - labels[0].frame.minX)
                        - (labels[2].frame.minX - labels[1].frame.minX)) < 2)
            for (label, value) in zip(labels, values) {
                #expect(value.frame.maxY < label.frame.minY)
            }
        }
    }

    @Test func pageWithoutFactsHasNoGrid() async throws {
        try await withContextPage("- 2026-12-11: Sam replied.") { window in
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "Sam replied.")
            #expect(!nodes.contains { $0.identifier == "context-key-facts" })
            #expect(!nodes.shows("Key facts"))
        }
    }

    @Test func timelineMatchesPrototype() async throws {
        let history = (5...11).reversed().map { "- 2026-12-\(String(format: "%02d", $0)) 14:15 (briefing): Update \($0)." }
            .joined(separator: "\n")
        try await withContextPage(history) { window in
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "Update 5.")
            for day in 5...11 { #expect(nodes.shows("Update \(day).")) }
            #expect(nodes.filter { $0.label == "Newest timeline entry" }.count == 1)
            #expect(nodes.filter { $0.label == "Earlier timeline entry" }.count == 6)
            for order in 0..<7 {
                let when = try #require(nodes.first { $0.identifier == "timeline-when-\(order)" })
                let kind = try #require(nodes.first { $0.identifier == "timeline-kind-\(order)" })
                #expect(when.label.contains("14:15") || when.value.contains("14:15"))
                #expect(kind.label == "briefing" || kind.value == "briefing")
            }
            let when = try #require(nodes.first { $0.identifier == "timeline-when-0" })
            let kind = try #require(nodes.first { $0.identifier == "timeline-kind-0" })
            let paragraph = try node(nodes, "Update 11.")
            #expect(abs(when.frame.midY - kind.frame.midY) < 3)
            #expect(paragraph.frame.maxY < when.frame.minY)
            #expect(abs(paragraph.frame.minX - when.frame.minX) < 2)
            let marker = try node(nodes, "Newest timeline entry")
            #expect(marker.frame.maxX < paragraph.frame.minX)
            // Check the marker's actual drawing tokens, rather than a bitmap pixel that can
            // include the padded accessibility frame, compositing or colour-space conversion.
            for isLatest in [true, false] {
                let dot = ActionItemPage.TimelineMarker(isLatest: isLatest)
                window.effectiveAppearance.performAsCurrentDrawingAppearance {
                    #expect(NSColor(dot.fill).usingColorSpace(.sRGB)
                            == NSColor(isLatest ? DS.Accent.fill : DS.Paper.raised).usingColorSpace(.sRGB))
                    #expect(NSColor(dot.stroke).usingColorSpace(.sRGB)
                            == NSColor(isLatest ? DS.Accent.fill : DS.Rule.hard).usingColorSpace(.sRGB))
                }
            }
            #expect(!nodes.shows("Show earlier"))
        }
    }

    @Test func carriedDetailStartsCollapsed() async throws {
        try await withContextPage("## Timeline\n- 2026-12-11: Sam replied.\n## Carried detail\n"
                                  + "- 2026-12-01 (briefing): Older [[people/sam|quote]].\n- Another older passage.") { window in
            let summary = "Carried detail (2 older entries moved from the daily file)"
            let closed = try await BriefingNoteWindow.nodes(window, containing: summary)
            let control = try node(closed, summary)
            #expect(control.value == "Collapsed")
            #expect(!closed.shows("Another older passage."))
            try await BriefingNoteWindow.click(summary, in: window)
            let open = try await BriefingNoteWindow.nodes(window, containing: "Another older passage.")
            #expect(open.shows("Another older passage."))
            #expect(try node(open, summary).value == "Expanded")
            #expect(open.shows("quote"))
        }
    }

    @Test func noCarriedDetailHasNoDisclosure() async throws {
        try await withContextPage("- 2026-12-11: Sam replied.") { window in
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "Sam replied.")
            #expect(!nodes.shows("Carried detail"))
        }
    }

    @Test func pageKeepsUndatedProseBelowTimeline() async throws {
        try await withContextPage("- 2026-12-11: Sam replied.\n\n## Background\nWaiting for Priya.") { window in
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "Waiting for Priya.")
            let background = try node(nodes, "Waiting for Priya.")
            let history = try node(nodes, "Sam replied.")
            #expect(background.frame.maxY < history.frame.minY)
            #expect(!nodes.shows("Carried detail"))
        }
    }
}

extension ActionItemPageTests {
    @Test func thePageShowsTheSpace() async throws {
        try await KeyWindowGate.run {
            let vault = try SmokeVault()
            defer { vault.tearDown() }
            let url = try #require(TaskContextNote.url(for: "XI7391", scoutDirectory: vault.root))
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            let text = "---\nspace: svj\n---\nWaiting on Sam."
            try text.write(to: url, atomically: true, encoding: .utf8)
            let item = try found("## 🟡 To Do\n- [ ] [#XI7391] Reply to Priya\n", subject: "Reply")
            let note = TaskContextNote.Note(path: "action-items/context/XI7391.md", body: "Waiting on Sam.",
                                            frontmatter: NoteFrontmatter(text: text, timeZone: Self.utc.timeZone))
            let got = ActionItemPage.facts(task: item.task, section: item.section, note: note,
                                           calendar: Self.utc, locale: Self.locale)
            #expect(Array(got.prefix(2)) == facts([("Priority", "To Do"), ("Space", "Svj")]))
            let page = ActionItemPage(task: item.task, section: item.section,
                displayedDate: SmokeFixtures.day, today: SmokeFixtures.day,
                scoutDirectory: vault.root, actionItemsDirectory: vault.root.appendingPathComponent("action-items"),
                crumbs: [], pager: nil, onOp: { _ in }, onBack: {}, onCrumb: { _ in }, onPage: { _ in },
                openNote: { _ in }, openCrossRef: { _ in }, openOnToday: {})
            let window = try await BriefingNoteWindow.open(page)
            defer { window.close() }
            let nodes = try await BriefingNoteWindow.nodes(window, containing: "Space Svj")
            #expect(nodes.shows("Space Svj"))
        }
    }
}
