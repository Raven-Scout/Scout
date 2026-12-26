import AppKit
import SwiftUI
import Testing
@testable import Scout

/// The meeting page on the Daily Briefing's stack, read from the rendered tree: a meeting file's Prep, Notes and
/// Synthesis beside its Details, and a meeting whose file is not there.
@MainActor
@Suite("Meeting page render", .serialized)
struct MeetingPageRenderTests {
    /// Gregorian in the machine's zone: the day files are named in it (`ActionItemsDay`).
    private static let calendar: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = .current
        return c
    }()

    /// One clock for the files, the view and the route, so midnight cannot fall between them.
    private let now = ActionItemsDay.today()
    private var today: String { ActionItemsDay.stem(for: now) }
    private var path: String { "knowledge-base/work/meetings/platform-standup/\(today).md" }

    private static let synthesis = """
        **Completed by Scout:** 2026-12-08 11:00 CET

        ### Decisions Made
        | Decision | Owner | Also updated in |
        |----------|-------|-----------------|
        | Ship on Friday | Priya | [[platform-decisions]] |
        """

    /// Today's day file (with `meetings` as its Meetings table rows, when given) and, unless `meeting` is nil,
    /// the meeting file at `path`.
    private func vault(meeting: String? = MeetingFileTests.template, meetings: String? = nil) async throws
        -> SmokeVault {
        let vault = try SmokeVault()
        var day = "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n"
        if let meetings {
            day += "\n## 📅 Meetings\n\n| Time | Meeting | Prep | Status |\n|------|---------|------|--------|\n"
                + meetings + "\n"
        }
        try day.write(to: vault.state.actionItemsDirectory
            .appendingPathComponent("action-items-\(today).md"), atomically: true, encoding: .utf8)
        if let meeting {
            let file = vault.root.appendingPathComponent(path)
            try FileManager.default.createDirectory(at: file.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try meeting.write(to: file, atomically: true, encoding: .utf8)
        }
        await vault.state.actionItemsDocumentService.load(date: now)
        await vault.state.knowledgeBaseService.reparseAndWait()
        return vault
    }

    private func view(_ vault: SmokeVault, route: BriefingRoute) -> some View {
        ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                        actionItemsDirectory: vault.state.actionItemsDirectory,
                        startingOn: now, startingRoute: route, now: { [now] in now })
            .environment(\.locale, Locale(identifier: "en_US"))
            .environment(\.calendar, Self.calendar)
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(vault.state.actionItemsWriterBox)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environmentObject(vault.state.knowledgeBaseWriterBox)
    }

    private func standup(status: String? = "upcoming") -> BriefingRoute {
        .meeting(MeetingRef(target: "platform-standup/\(today)", name: "Platform standup", time: "09:30",
                            status: status))
    }

    /// The page's tree once `condition` holds (the file is found off the main actor).
    private func nodes(_ vault: SmokeVault, route: BriefingRoute,
                       until condition: @escaping ([AccessibilityTree.Node]) -> Bool) async
        -> [AccessibilityTree.Node] {
        let tree = await LiveAccessibilityTree(view(vault, route: route), size: CGSize(width: 1280, height: 860))
        defer { tree.close() }
        return await tree.nodes(until: condition, timeout: .seconds(10))
    }

    private func button(_ title: String, in nodes: [AccessibilityTree.Node]) -> AccessibilityTree.Node? {
        nodes.first { $0.role == "AXButton" && ($0.label == title || $0.label.hasPrefix(title + ",")) }
    }

    private func dump(_ nodes: [AccessibilityTree.Node]) -> String { nodes.map(\.description).joined(separator: "\n") }

    @Test func aMeetingPageShowsPrepNotesAndSynthesis() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: standup()) { $0.shows("Suggested Talking Points") }
        let dump = dump(nodes)
        let crumbs = nodes.filter { $0.role == "AXStaticText" || $0.role == "AXButton" }
            .map { $0.label.isEmpty ? $0.value : $0.label }
        let daily = try #require(crumbs.firstIndex(of: "Daily Briefing"), "\(dump)")
        let meetings = try #require(crumbs[daily...].firstIndex(of: "Meetings today"), "\(dump)")
        #expect(crumbs[meetings...].contains("Platform standup"), "\(dump)")
        #expect(nodes.contains { $0.role == "AXHeading" && $0.label == "Platform standup" }, "\(dump)")
        // The route was resolved to the file's path on the way in, and the page opened on that path.
        #expect(nodes.element(MeetingPage.headingIdentifier(path)) != nil, "\(dump)")
        for text in ["Prep", "Suggested Talking Points", "Release plan", "Notes", "Synthesis",
                     "Not written yet. Scout fills this in on the next consolidation run after the meeting.",
                     "Double-click a section to edit it. Changes save as you type.",
                     "Details", "Time", "09:30", "Attendees", "Alex, Priya", "Space", "Work", path,
                     "Today 09:30", "upcoming"] {
            #expect(nodes.shows(text), "\(text) missing:\n\(dump)")
        }
        for title in ["Open in Knowledge Base", "Reload from disk", "Note actions"] {
            #expect(button(title, in: nodes) != nil || nodes.contains { $0.label == title },
                    "\(title) missing:\n\(dump)")
        }
        // The header lines are drawn once, as the header and the facts, never as Prep text.
        #expect(!nodes.shows("**Time:**"), "\(dump)")
        #expect(!nodes.shows("Write your notes here"), "the placeholder comment shows:\n\(dump)")
    }

    @Test func aWrittenSynthesisShowsItsTable() async throws {
        let text = MeetingFileTests.template.replacingOccurrences(
            of: "<!-- Scout fills this after the meeting during consolidation -->", with: Self.synthesis)
        let vault = try await vault(meeting: text); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: standup()) { $0.shows("Ship on Friday") }
        let dump = dump(nodes)
        for text in ["Decision", "Owner", "Ship on Friday", "Completed by Scout"] {
            #expect(nodes.shows(text), "\(text) missing:\n\(dump)")
        }
        #expect(!nodes.shows("Not written yet."), "\(dump)")
    }

    @Test func anEmptyPartInvitesWriting() async throws {
        // "Open Action Items from Last Session" has nothing under it in the template.
        let vault = try await vault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: standup()) { $0.shows("Suggested Talking Points") }
        #expect(nodes.shows("Nothing here yet. Double-click to write."), "\(dump(nodes))")
    }

    @Test func aSectionTheTemplateDoesNotKnowIsShown() async throws {
        let vault = try await vault(meeting: MeetingFileTests.template + "\n## Agenda\n- Pick the venue\n")
        defer { vault.tearDown() }
        let nodes = await nodes(vault, route: standup()) { $0.shows("Suggested Talking Points") }
        let dump = dump(nodes)
        #expect(nodes.shows("Agenda"), "\(dump)")
        #expect(nodes.shows("Pick the venue"), "\(dump)")
    }

    @Test func notesAreShown() async throws {
        let text = MeetingFileTests.template.replacingOccurrences(
            of: "<!-- Write your notes here during or after the meeting -->",
            with: "Sam needs two more days.")
        let vault = try await vault(meeting: text); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: standup()) { $0.shows("Suggested Talking Points") }
        #expect(nodes.shows("Sam needs two more days."), "\(dump(nodes))")
    }

    @Test func aMeetingWithoutAFileSaysSo() async throws {
        let vault = try await vault(meeting: nil); defer { vault.tearDown() }
        let route = BriefingRoute.meeting(MeetingRef(target: "nobody/\(today)", name: "Nobody", time: nil,
                                                     status: nil))
        let nodes = await nodes(vault, route: route) { $0.shows("No meeting file matches") }
        let dump = dump(nodes)
        #expect(nodes.shows("No meeting file matches nobody/\(today)."), "\(dump)")
        #expect(button("Back", in: nodes) != nil, "\(dump)")
        #expect(button("Open in Obsidian", in: nodes) != nil, "\(dump)")
        #expect(!nodes.shows("Prep"), "\(dump)")
    }

    @Test func theStatusComesFromTheRow() async throws {
        // A rail row whose Prep link opens this file: its Status cell, over the ref's.
        let vault = try await vault(
            meetings: "| 09:30 | Platform standup | [[platform-standup/\(today)|prep]] | in progress |")
        defer { vault.tearDown() }
        let nodes = await nodes(vault, route: standup(status: "upcoming")) { $0.shows("in progress") }
        let dump = dump(nodes)
        #expect(nodes.shows("in progress"), "\(dump)")
        #expect(!nodes.shows("upcoming"), "the ref's stale status shows:\n\(dump)")
    }

    @Test func noRowAndNoStatusShowNone() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: standup(status: nil)) { $0.shows("Suggested Talking Points") }
        let dump = dump(nodes)
        #expect(!nodes.shows("Status"), "\(dump)")
        #expect(nodes.shows("Attendees"), "\(dump)")
    }

    /// A file that starts with a lone `---` line opens no edit: no text area, and the hint says why.
    @Test func aReadOnlyFileOffersNoEditing() async throws {
        let text = "---\n# Platform standup\n\n## Prep\n\n### Agenda\n- Release plan\n\n## Notes\n\nSam is out.\n"
        let vault = try await vault(meeting: text); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: standup()) { $0.shows("Release plan") }
        let dump = dump(nodes)
        #expect(nodes.shows("Read only: this file starts with a line of three dashes."), "\(dump)")
        #expect(!nodes.shows("Double-click a section to edit it."), "\(dump)")
        #expect(!nodes.contains { $0.role == "AXTextArea" }, "\(dump)")
        #expect(nodes.shows("Sam is out."), "\(dump)")
    }

    /// The Notes are a text area holding the file's notes, with the line that says how they save.
    @Test func theNotesAreATextArea() async throws {
        let text = MeetingFileTests.template.replacingOccurrences(
            of: "<!-- Write your notes here during or after the meeting -->\n",
            with: "<!-- Write your notes here during or after the meeting -->\nSam is out on Friday.\n")
        let vault = try await vault(meeting: text); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: standup()) { $0.element(MeetingPage.notesEditorID) != nil }
        let dump = dump(nodes)
        let area = try #require(nodes.element(MeetingPage.notesEditorID), "\(dump)")
        #expect(area.role == "AXTextArea", "\(dump)")
        #expect(area.value == "Sam is out on Friday.", "\(dump)")
        #expect(!nodes.shows("Saved as you type. No button needed."), "\(dump)")
    }

    /// At the narrowest page and the window's minimum height the meeting page keeps its two columns, and it asks
    /// for no height of its own: its main column scrolls.
    @Test func aMeetingPageFitsTheMinimumWindow() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let size = CGSize(width: MainWindowSize.minWidth - 240, height: MainWindowSize.minHeight)
        let controller = NSHostingController(rootView: view(vault, route: standup()))
        let window = NSWindow(contentRect: CGRect(origin: .zero, size: size), styleMask: [.titled],
                              backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentViewController = controller
        window.setContentSize(size)
        let host = controller.view
        defer { window.close() }
        var nodes: [AccessibilityTree.Node] = []
        for _ in 0..<50 {
            nodes = await AccessibilityTree.nodes(in: host)
            if nodes.shows("Suggested Talking Points") { break }
            try await Task.sleep(for: .milliseconds(100))
        }
        let dump = nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
        try #require(nodes.shows("Suggested Talking Points"), "the page never showed:\n\(dump)")
        // Offered no height at the narrowest page, the loaded page asks for none of its own: Prep, Notes and
        // Synthesis scroll in the main column.
        let minimum = controller.sizeThatFits(in: CGSize(width: size.width, height: 0)).height
        #expect(minimum <= MainWindowSize.minHeight / 2, "the page asks for \(minimum) pt")
        let prep = try #require(nodes.first { $0.role == "AXHeading" && $0.label == "Prep" }, "\(dump)")
        let details = try #require(nodes.first { $0.role == "AXHeading" && $0.label == "Details" }, "\(dump)")
        #expect(details.frame.minX - prep.frame.minX >= 440, "the main column is narrower than 440:\n\(dump)")
        #expect(abs(details.frame.minY - prep.frame.minY) < 120, "the columns do not sit side by side:\n\(dump)")
        let back = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Back" }, "\(dump)")
        #expect(window.frame.contains(NSPoint(x: back.frame.midX, y: back.frame.midY)), "\(dump)")
    }

    /// Every scroll view under `view`.
    private func scrollViews(in view: NSView) -> [NSScrollView] {
        ((view as? NSScrollView).map { [$0] } ?? []) + view.subviews.flatMap { scrollViews(in: $0) }
    }

    /// A run writes the file while the person types at the end of long notes: the changed-on-disk banner stays in
    /// view with the column scrolled to its end, and the Notes caption says saving stopped.
    @Test func theChangedOnDiskBannerStaysInViewBelowLongNotes() async throws {
        let long = (1...160).map { "- Point \($0) from the meeting" }.joined(separator: "\n")
        let text = MeetingFileTests.template.replacingOccurrences(
            of: "<!-- Write your notes here during or after the meeting -->\n",
            with: "<!-- Write your notes here during or after the meeting -->\n\(long)\n")
        let vault = try await vault(meeting: text); defer { vault.tearDown() }
        let size = CGSize(width: 1280, height: 700)
        let root = view(vault, route: standup()).environment(\.meetingPageSeams, MeetingPageSeams(saveIdle: .seconds(3600)))
        let controller = NSHostingController(rootView: root)
        let window = NSWindow(contentRect: CGRect(origin: .zero, size: size), styleMask: [.titled],
                              backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentViewController = controller
        window.setContentSize(size)
        let host = controller.view
        defer { window.close() }
        func read(until condition: ([AccessibilityTree.Node]) -> Bool) async -> [AccessibilityTree.Node] {
            var nodes: [AccessibilityTree.Node] = []
            for _ in 0..<80 {
                nodes = await AccessibilityTree.nodes(in: host)
                if condition(nodes) { break }
                try? await Task.sleep(for: .milliseconds(100))
            }
            return nodes
        }
        var nodes = await read { $0.element(MeetingPage.notesEditorID) != nil }
        try #require(nodes.element(MeetingPage.notesEditorID) != nil, "\(dump(nodes))")
        let url = vault.root.appendingPathComponent(path)
        let editor = try #require(MeetingEditors.madeEditor(for: url))
        #expect(editor.beginNotesEdit())
        #expect(editor.type(long + "\n- Mine"))
        try Data((text + "\nA run's line.\n").utf8).write(to: url)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: 120)],
                                              ofItemAtPath: url.path)
        editor.checkDisk()
        #expect(editor.status == .changedOnDisk)
        nodes = await read { $0.shows(MeetingPage.notSavingLine) }
        // Every scroll view to its end: the main column's ends at the Synthesis.
        for scroll in scrollViews(in: host) {
            guard let document = scroll.documentView else { continue }
            let clip = scroll.contentView.bounds.height
            let end = document.isFlipped ? max(0, document.bounds.height - clip) : 0
            scroll.contentView.scroll(to: NSPoint(x: 0, y: end))
            scroll.reflectScrolledClipView(scroll.contentView)
        }
        nodes = await read { nodes in
            nodes.contains { $0.role == "AXHeading" && $0.label == "Synthesis" && window.frame.contains($0.frame) }
        }
        let dump = nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
        let synthesis = try #require(nodes.first { $0.role == "AXHeading" && $0.label == "Synthesis" }, "\(dump)")
        #expect(window.frame.contains(synthesis.frame), "the column did not scroll to its end:\n\(dump)")
        let prep = try #require(nodes.first { $0.role == "AXHeading" && $0.label == "Prep" }, "\(dump)")
        #expect(!window.frame.intersects(prep.frame), "the column is not scrolled past its top:\n\(dump)")
        let save = try #require(button("Save My Version", in: nodes), "no banner:\n\(dump)")
        #expect(window.frame.contains(save.frame), "the banner scrolled away:\n\(dump)")
        #expect(nodes.shows(MeetingPage.notSavingLine), "\(dump)")
    }

    /// A meeting opened from a link carries its slug as its name; once the page has read the file, the crumb
    /// says the file's title, as the header does.
    @Test func aMeetingOpenedFromALinkIsNamedByItsTitleInTheCrumbs() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let link = BriefingRoute.meeting(MeetingRef(target: "platform-standup/\(today)", name: "platform-standup",
                                                    time: nil, status: nil))
        let nodes = await nodes(vault, route: link) { nodes in
            nodes.shows("Suggested Talking Points") && !nodes.contains { $0.label == "platform-standup" }
        }
        let dump = dump(nodes)
        let crumbs = nodes.filter { $0.role == "AXStaticText" || $0.role == "AXButton" }
            .map { $0.label.isEmpty ? $0.value : $0.label }
        let meetings = try #require(crumbs.firstIndex(of: "Meetings today"), "\(dump)")
        #expect(crumbs[meetings...].dropFirst().first == "Platform standup", "\(dump)")
        #expect(!crumbs.contains("platform-standup"), "the crumb still says the slug:\n\(dump)")
    }
}
