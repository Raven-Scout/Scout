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
        #expect(!nodes.contains { $0.label.hasPrefix("Status") }, "\(dump)")
        #expect(nodes.shows("Attendees"), "\(dump)")
    }
}
