import AppKit
import SwiftUI
import Synchronization
import Testing
@testable import Scout

/// The commits a meeting page's writer asks for.
actor MeetingPageGit: GitServiceProtocol {
    private(set) var messages: [String] = []
    /// Commits asked for, held or not.
    private(set) var asked = 0
    private var closed = false
    private var held: [CheckedContinuation<Void, Never>] = []

    func commitPaths(_ relPaths: [String], message: String) async throws {
        asked += 1
        if closed { await withCheckedContinuation { held.append($0) } }
        messages.append(message)
    }

    /// Holds every commit (the file is written, its save waits) until `open`.
    func close() { closed = true }

    func open() {
        closed = false
        held.forEach { $0.resume() }
        held = []
    }
}

/// Editing on the meeting page, with real keys into one in-process window: a Prep part and the Notes save as
/// they are typed, Esc ends an edit before it goes Back, a letter typed into the Notes is text, a run's write
/// under unsaved text shows the banner, Back saves what is pending, long notes scroll the page. A temporary
/// vault only. The harness cannot fire SwiftUI taps, so a part's edit starts through `startsEditingPart`.
extension FocusContainerWindowTests {
    @MainActor struct MeetingSetup {
        let vault: SmokeVault
        let git: MeetingPageGit
        let window: NSWindow
        let url: URL
        let label: String
        func disk() -> String { (try? String(contentsOf: url, encoding: .utf8)) ?? "" }
        func close() { window.close(); vault.tearDown() }
    }

    /// Today's meeting file (`text`, the template by default) open on the Daily Briefing's stack, the page
    /// saving after `idle`, its writer committing to a recording git.
    func openMeeting(_ text: String = MeetingFileTests.template, idle: Duration = .milliseconds(50),
                             startsEditingPart: Int? = nil, closeDelay: TimeInterval? = nil, height: CGFloat = 700,
                             shows: String = "Suggested Talking Points",
                             quietKnowledgeBase: Bool = false,
                             sidebarWidth: CGFloat? = nil) async throws -> MeetingSetup {
        let now = ActionItemsDay.today()
        let today = ActionItemsDay.stem(for: now)
        let (vault, _, box) = try await pageVault(today: now)
        let path = "knowledge-base/work/meetings/platform-standup/\(today).md"
        let url = vault.root.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: url)
        await vault.state.knowledgeBaseService.reparseAndWait()
        // Quiet: a knowledge base that is watching but never hears of a change, so no scan tells the page the
        // disk changed.
        let knowledgeBase = quietKnowledgeBase
            ? KnowledgeBaseService(scoutDirectory: vault.state.scoutDirectory, fileEvents: SilentFileEvents())
            : vault.state.knowledgeBaseService
        if quietKnowledgeBase {
            knowledgeBase.load()
            await knowledgeBase.scanSettled()
        }
        let git = MeetingPageGit()
        let writer = KnowledgeBaseWriterBox(writer: KnowledgeBaseFileWriter(scoutDirectory: vault.root, gitService: git))
        let ref = MeetingRef(target: "platform-standup/\(today)", name: "Platform standup", time: "09:30",
                             status: "upcoming")
        let view = ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                                   actionItemsDirectory: vault.state.actionItemsDirectory, startingOn: now,
                                   startingRoute: .meeting(ref), now: { now })
            .environment(\.meetingPageSeams, MeetingPageSeams(saveIdle: idle, startsEditingPart: startsEditingPart,
                                                               closeDelay: closeDelay))
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(box)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(knowledgeBase)
            .environmentObject(writer)
            .environment(\.openKBNote, StableAction { [state = vault.state] in state.requestOpenKBNote($0) })
        // In a split view, as the app shows it: the sidebar is a column with its own hosting view.
        let hosted = sidebarWidth.map { width in
            AnyView(NavigationSplitView {
                Text("Sidebar")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .navigationSplitViewColumnWidth(min: width, ideal: width, max: width)
            } detail: {
                view
            })
        } ?? AnyView(view)
        let window = try await open(hosted, width: 1100, height: height)
        let setup = MeetingSetup(vault: vault, git: git, window: window, url: url.resolvingSymlinksInPath(),
                                 label: "platform-standup/\(today)")
        // The file is found and read off the main actor.
        _ = try await nodes(setup) { $0.shows(shows) }
        return setup
    }

    /// The window's tree once `condition` holds, or after about three seconds.
    func nodes(_ setup: MeetingSetup, until condition: ([AccessibilityTree.Node]) -> Bool = { _ in true })
        async throws -> [AccessibilityTree.Node] {
        var nodes: [AccessibilityTree.Node] = []
        for _ in 0..<30 {
            nodes = await AccessibilityTree.nodes(in: try #require(setup.window.contentView))
            if condition(nodes) { break }
            try await settle(100)
        }
        return nodes
    }

    /// Waits up to about three seconds for `condition`.
    func eventually(_ condition: () async -> Bool) async throws -> Bool {
        for _ in 0..<30 {
            if await condition() { return true }
            try await settle(100)
        }
        return await condition()
    }

    func dump(_ nodes: [AccessibilityTree.Node]) -> String {
        nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
    }

    /// The text area with `identifier`, given the keys as a click into it gives them (a synthetic click does
    /// not make a text view first responder in this harness, and the area may sit below the window's fold).
    func focusTextArea(_ identifier: String, in setup: MeetingSetup) async throws -> NSTextView? {
        _ = try await nodes(setup) { $0.element(identifier) != nil }
        func find(_ view: NSView) -> NSTextView? {
            if let text = view as? NSTextView, text.accessibilityIdentifier() == identifier { return text }
            return view.subviews.lazy.compactMap(find).first
        }
        guard let text = find(try #require(setup.window.contentView)), setup.window.makeFirstResponder(text)
        else { return nil }
        try await settle(300)
        if setup.window.firstResponder !== text {
            Issue.record("the keys went to \(setup.window.firstResponder.map { String(describing: type(of: $0)) } ?? "nothing")")
        }
        return setup.window.firstResponder === text ? text : nil
    }

    /// The part's text area once it holds the keys (`startsEditingPart`).
    func openPart(in setup: MeetingSetup) async throws -> Bool {
        try await eventually {
            setup.window.firstResponder is NSTextView
                && (setup.window.firstResponder as? NSView)?.accessibilityIdentifier() == MeetingPage.partEditorID
        }
    }

    @Test("a Prep part typed into saves the file under its heading, and its edit is one commit when it ends")
    func typingInAPartSavesTheFile() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting(startsEditingPart: 1)
            defer { setup.close() }
            try #require(try await openPart(in: setup), "the part's text area never took the keys")
            WindowEvents.type("- Book the room", in: setup.window)
            let saved = try await eventually { MeetingFile(text: setup.disk()).prep[1].body == "- Book the room" }
            #expect(saved, "the file has:\n\(setup.disk())")
            #expect(MeetingFile(text: setup.disk()).prep[1].heading == "Open Action Items from Last Session")
            // Written as typed; committed once, when the edit ends.
            #expect(await setup.git.messages.isEmpty)
            WindowEvents.press(Self.escape, in: setup.window)
            let committed = try await eventually { await setup.git.messages == ["app: edit \(setup.label)"] }
            let messages = await setup.git.messages
            #expect(committed, "\(messages)")
        }
    }

    @Test("Esc in a Prep part ends the edit, saves it at once, and keeps the page")
    func escInAPartEndsTheEditNotThePage() async throws {
        try await KeyWindowGate.run {
            // No idle save in this test's time: only the end of the edit saves.
            let setup = try await openMeeting(idle: .seconds(600), startsEditingPart: 1)
            defer { setup.close() }
            try #require(try await openPart(in: setup), "the part's text area never took the keys")
            WindowEvents.type("- Book the room", in: setup.window)
            try await settle()
            WindowEvents.press(Self.escape, in: setup.window)
            let saved = try await eventually { MeetingFile(text: setup.disk()).prep[1].body == "- Book the room" }
            #expect(saved, "Esc did not save the edit:\n\(setup.disk())")
            let nodes = try await nodes(setup) { $0.element(MeetingPage.partEditorID) == nil }
            #expect(nodes.element(MeetingPage.partEditorID) == nil, "the part is still being edited:\n\(dump(nodes))")
            let back = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Back" }, "\(dump(nodes))")
            let crumbs = nodes.filter { abs($0.frame.midY - back.frame.midY) < 6 }
                .map { $0.label.isEmpty ? $0.value : $0.label }
            #expect(crumbs.last == "Platform standup", "Esc left the page:\n\(dump(nodes))")
        }
    }

    @Test("a second Esc, once the edit has ended, goes back to the list")
    func aSecondEscGoesBack() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting(idle: .seconds(600), startsEditingPart: 1)
            defer { setup.close() }
            try #require(try await openPart(in: setup), "the part's text area never took the keys")
            WindowEvents.type("- Book the room", in: setup.window)
            try await settle()
            WindowEvents.press(Self.escape, in: setup.window)
            _ = try await nodes(setup) { $0.element(MeetingPage.partEditorID) == nil }
            try await settle(300)
            WindowEvents.press(Self.escape, in: setup.window)
            let nodes = try await nodes(setup) { !$0.contains { $0.role == "AXButton" && $0.label == "Back" } }
            #expect(!nodes.contains { $0.role == "AXButton" && $0.label == "Back" }, "still on a page:\n\(dump(nodes))")
            #expect(nodes.shows("Reply to Priya"), "the list does not show:\n\(dump(nodes))")
        }
    }

    @Test("a D typed into the Notes is text, not a key of the page")
    func typingDInNotesIsText() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting()
            defer { setup.close() }
            try #require(try await focusTextArea(MeetingPage.notesEditorID, in: setup) != nil, "no Notes area")
            WindowEvents.type("d", in: setup.window)
            let saved = try await eventually { MeetingFile(text: setup.disk()).notes.hasSuffix("d") }
            #expect(saved, "the notes are:\n\(setup.disk())")
            let nodes = try await nodes(setup)
            #expect(nodes.contains { $0.identifier.hasPrefix("meeting-page ") }, "the page went:\n\(dump(nodes))")
        }
    }

    @Test("the Notes save as they are typed, under the placeholder comment")
    func notesSaveAsYouType() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting()
            defer { setup.close() }
            try #require(try await focusTextArea(MeetingPage.notesEditorID, in: setup) != nil, "no Notes area")
            WindowEvents.type("Sam needs two more days.", in: setup.window)
            let saved = try await eventually { MeetingFile(text: setup.disk()).notes == "Sam needs two more days." }
            #expect(saved, "the file has:\n\(setup.disk())")
            let disk = setup.disk()
            let comment = try #require(disk.range(of: "<!-- Write your notes here during or after the meeting -->"))
            let notes = try #require(disk.range(of: "Sam needs two more days."))
            #expect(comment.upperBound <= notes.lowerBound, "the notes are not under the comment:\n\(disk)")
        }
    }

    @Test("a run's write under unsaved notes shows the banner and saves nothing over it")
    func aChangeOnDiskWhileEditingShowsTheBanner() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting(idle: .seconds(600))
            defer { setup.close() }
            try #require(try await focusTextArea(MeetingPage.notesEditorID, in: setup) != nil, "no Notes area")
            WindowEvents.type("Sam", in: setup.window)
            try await settle()
            let rewrite = MeetingFileTests.template.replacingOccurrences(
                of: "<!-- Scout fills this after the meeting during consolidation -->\n",
                with: "<!-- Scout fills this after the meeting during consolidation -->\n- Decided\n")
            try Data(rewrite.utf8).write(to: setup.url)
            try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: 120)],
                                                  ofItemAtPath: setup.url.path)
            // The app coming to the front is one of the page's two signals to look at the disk.
            NotificationCenter.default.post(name: NSApplication.didBecomeActiveNotification, object: NSApp)
            let nodes = try await nodes(setup) { $0.contains { $0.role == "AXButton" && $0.label.hasPrefix("Reload") } }
            #expect(nodes.contains { $0.role == "AXButton" && $0.label.hasPrefix("Reload") },
                    "no banner:\n\(dump(nodes))")
            #expect(nodes.shows("Changed on disk"), "the file line does not say so:\n\(dump(nodes))")
            #expect(setup.disk().contains("- Decided"))
            #expect(await setup.git.messages.isEmpty)
        }
    }

    @Test("Back saves what was typed and not saved yet")
    func backSavesWhatIsPending() async throws {
        try await KeyWindowGate.run {
            let setup = try await openMeeting(idle: .seconds(600))
            defer { setup.close() }
            try #require(try await focusTextArea(MeetingPage.notesEditorID, in: setup) != nil, "no Notes area")
            WindowEvents.type("Sam needs two more days.", in: setup.window)
            try await settle(100)
            try #require(try await clickButton("Back", in: setup.window), "no Back")
            let saved = try await eventually { MeetingFile(text: setup.disk()).notes == "Sam needs two more days." }
            #expect(saved, "Back lost the notes:\n\(setup.disk())")
        }
    }

    @Test("long notes make the page scroll; the breadcrumb's Back stays where it can be clicked")
    func longNotesScrollThePage() async throws {
        try await KeyWindowGate.run {
            let lines = (1...400).map { "Line \($0) of the notes." }.joined(separator: "\n")
            let text = MeetingFileTests.template.replacingOccurrences(
                of: "<!-- Write your notes here during or after the meeting -->\n",
                with: "<!-- Write your notes here during or after the meeting -->\n\(lines)\n")
            let setup = try await openMeeting(text)
            defer { setup.close() }
            let nodes = try await nodes(setup) { $0.element(MeetingPage.notesEditorID) != nil }
            let notes = try #require(nodes.element(MeetingPage.notesEditorID), "no Notes area:\n\(dump(nodes))")
            #expect(notes.frame.height > setup.window.frame.height, "the area does not grow: \(notes.frame)")
            let back = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Back" }, "\(dump(nodes))")
            #expect(setup.window.frame.contains(NSPoint(x: back.frame.midX, y: back.frame.midY)),
                    "Back is off the window: \(back.frame) in \(setup.window.frame)")
        }
    }

    @Test("a change the file cannot take keeps the part's box open on the text it last took, and says why")
    func aRefusedChangeKeepsTheBoxOpen() async throws {
        try await KeyWindowGate.run {
            // No frontmatter, and the part is the file's first line: a `---` there would start frontmatter.
            let setup = try await openMeeting("- Alex\n\n## Notes\n\nSome notes.\n", idle: .seconds(600),
                                              startsEditingPart: 0, shows: "Alex")
            defer { setup.close() }
            try #require(try await openPart(in: setup), "the part's text area never took the keys")
            let box = try #require(setup.window.firstResponder as? NSTextView)
            box.setSelectedRange(NSRange(location: 1, length: 0))
            WindowEvents.type("--", in: setup.window)
            WindowEvents.press(("\r", 36), in: setup.window)
            let nodes = try await nodes(setup) { $0.shows(MeetingFileEditor.refusedNotice) }
            #expect(nodes.shows(MeetingFileEditor.refusedNotice), "no notice:\n\(dump(nodes))")
            let area = try #require(nodes.element(MeetingPage.partEditorID), "the box closed:\n\(dump(nodes))")
            #expect(area.value == "--- Alex", "\(dump(nodes))")
            #expect(box.string == "--- Alex")
            #expect(setup.window.firstResponder === box, "the box lost the keys")
        }
    }
}

/// File events that never come: the stream stays open (so its knowledge base counts as watching) and is silent.
struct SilentFileEvents: FileSystemEventSource {
    /// The streams' continuations, kept so the streams do not finish.
    private final class Held: Sendable {
        private let continuations = Mutex<[AsyncStream<FileSystemEvent>.Continuation]>([])
        func keep(_ continuation: AsyncStream<FileSystemEvent>.Continuation) {
            continuations.withLock { $0.append(continuation) }
        }
    }
    private let held = Held()

    func events(for url: URL) -> AsyncStream<FileSystemEvent> {
        AsyncStream { held.keep($0) }
    }
}
