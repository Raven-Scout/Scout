import AppKit
import Combine
import Foundation
import SwiftUI
import Testing
import WebKit
@testable import Scout

private func labFixture(_ name: String) throws -> String {
    let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: name, withExtension: "json"))
    return try String(contentsOf: url, encoding: .utf8)
}

/// What the vault's fake `scoutctl` answers now; a test changes it as the engine's files would.
private final class Answers: @unchecked Sendable {
    private let lock = NSLock()
    private var isPrivate = false
    private var replyStamp = ReadingVault.seenReply

    func markPrivate() { lock.withLock { isPrivate = true } }
    func reply(at stamp: String) { lock.withLock { replyStamp = stamp } }

    /// A fixture, with Scout's replies in it moved to the newest one's time.
    func withReplies(_ fixture: String) -> ProcessResult {
        let text = lock.withLock { fixture.replacingOccurrences(of: ReadingVault.seenReply, with: replyStamp) }
        return ProcessResult(exitCode: 0, stdout: Data(text.utf8), stderr: Data())
    }

    /// `kb classify`: one label per path after `--`.
    func labels(_ arguments: [String]) throws -> ProcessResult {
        let visibility = lock.withLock { isPrivate ? "private" : "normal" }
        let paths = arguments.drop { $0 != "--" }.dropFirst()
        let rows = paths.map { ["path": $0, "visibility": visibility] }
        return ProcessResult(exitCode: 0, stdout: try JSONSerialization.data(withJSONObject: rows), stderr: Data())
    }
}

/// A vault with the fixture thread and a few notes that link to each other, and an app
/// state whose `scoutctl` answers the Lab's reads from the fixtures.
@MainActor
private struct ReadingVault {
    static let alex = "knowledge-base/people/alex.md"
    static let demo = "knowledge-base/projects/the-demo.md"
    static let cost = "knowledge-base/topics/regeneration-cost-notes.md"
    static let front = "knowledge-base/lab/summary-drift/summary-drift.md"
    static let thread = "summary-drift"
    static let threadTitle = "Keeping cached summaries honest"
    nonisolated static let seenReply = "2026-11-21 01:11"

    let root: URL
    let state: AppState
    let runner = RuleBasedRunner()
    let answers = Answers()

    /// `show`, when given, runs before each `lab show` is answered. `uses` is what `lab uses`
    /// answers, if anything.
    init(show: (@Sendable () async -> Void)? = nil, uses: String? = nil) throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("lab-reading-\(UUID().uuidString)", isDirectory: true)
            .resolvingSymlinksInPath()
        let filler = (1...150).map { "Line \($0) of the note." }.joined(separator: "\n\n")
        let notes = [
            Self.alex: "---\ntype: person\n---\n# Alex\n\nWorks on [[the-demo]], not on [[no-such-note]].\n\n\(filler)\n",
            Self.demo: "---\ntype: project\n---\n# The demo\n\nOwned by [[alex]], studied in [[summary-drift]].\n",
            Self.cost: "# What a refresh costs\n\nMeasured by [[alex]].\n",
            "action-items/action-items-2026-04-27.md": "# A day\n",
            Self.front: "# Keeping cached summaries honest\n\nA thread.\n",
        ]
        for (path, text) in notes {
            let url = root.appendingPathComponent(path)
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try text.write(to: url, atomically: true, encoding: .utf8)
        }
        let answers = answers
        let list = try labFixture("lab-list"), thread = try labFixture("lab-thread")
        runner.on({ _, args in args == LabService.listArguments }) { _, _, _ in answers.withReplies(list) }
        runner.on({ _, args in args.starts(with: ["kb", "classify"]) }) { _, args, _ in try answers.labels(args) }
        runner.on({ _, args in args == LabService.showArguments(Self.thread) }) { _, _, _ in
            await show?()
            return answers.withReplies(thread)
        }
        if let uses {
            runner.on({ _, args in args == LabService.usesArguments }) { _, _, _ in
                ProcessResult(exitCode: 0, stdout: Data(uses.utf8), stderr: Data())
            }
        }
        state = AppState(configuration: .testing(scoutDirectory: root, runner: runner))
    }

    func url(_ path: String) -> URL { root.appendingPathComponent(path) }

    func loadNotes() async {
        state.knowledgeBaseService.load()
        await state.knowledgeBaseService.reparseAndWait()
    }

    /// The Lab page as the main window builds it, in a window of its own.
    func openLab(_ reader: LabReader) async -> LiveAccessibilityTree {
        let live = await LiveAccessibilityTree(environment(
            LabListView(reader: reader, privacy: state.knowledgeBasePrivacy)))
        // In front, as `KBMapLifecycleTests` does: a covered window's web page may not draw.
        live.window.orderFrontRegardless()
        return live
    }

    func environment(_ view: some View) -> some View {
        view.environmentObject(state)
            .environmentObject(state.labService)
            .environmentObject(state.vaultUndo)
            .environmentObject(state.knowledgeBaseService)
            .environmentObject(state.knowledgeBaseWriterBox)
    }

    func tearDown() { try? FileManager.default.removeItem(at: root) }
}

/// The web page of an open note, found by what it shows.
@MainActor
private enum NotePage {
    static func all(in window: NSWindow) -> [WKWebView] {
        window.contentView.map(KBMapLifecycleTests.webViews(in:)) ?? []
    }

    static func showing(_ text: String, in window: NSWindow) async throws -> WKWebView {
        let deadline = ContinuousClock.now + .seconds(20)
        while ContinuousClock.now < deadline {
            for web in all(in: window) {
                let shown = try? await web.evaluateJavaScript("window.kbReaderState ? window.kbReaderState().text : ''")
                if (shown as? String)?.contains(text) == true { return web }
            }
            try await Task.sleep(for: .milliseconds(100))
        }
        return try #require(nil as WKWebView?, "no note page came to show \(text)")
    }

    static func click(_ link: String, in web: WKWebView) async throws {
        let clicked = try await web.evaluateJavaScript("""
        (() => { const a = [...document.querySelectorAll('#doc a.wikilink')].find(a => a.textContent === '\(link)');
                 if (!a) return false; a.click(); return true; })()
        """)
        try #require(clicked as? Bool == true, "no link called \(link)")
    }
}

@MainActor
private final class Shown: ObservableObject {
    @Published var isShown: Bool
    init(_ isShown: Bool) { self.isShown = isShown }
}

private struct ThreadHarness: View {
    @ObservedObject var shown: Shown
    var body: some View { LabThreadView(slug: "summary-drift", isShown: shown.isShown) }
}

/// Holds a `lab show` until it is opened.
private actor Gate {
    private var isOpen = false
    private(set) var arrivals = 0
    func pass() async {
        arrivals += 1
        while !isOpen { try? await Task.sleep(for: .milliseconds(20)) }
    }
    func open() { isOpen = true }
}

@MainActor
@Suite("Lab reading pane", .serialized)
struct LabReadingPaneTests {

    // MARK: - Links on the thread page

    @Test func aFindingLinksToTheNotesBehindIt() async throws {
        var opened: [String] = []
        let refs = [LabNoteRef(path: "knowledge-base/topics/a.md", title: "Why length misleads"),
                    LabNoteRef(path: "knowledge-base/other/a.md", title: "What a refresh costs")]
        let line = LabChangeLine(date: "2026-11-21", label: "A finding", headline: nil, verdict: nil, ref: nil, refs: refs)
        let live = await LiveAccessibilityTree(LabChangeRow(line: line, now: Date()) { opened.append($0) },
                                               size: CGSize(width: 600, height: 200))
        defer { live.close() }
        let nodes = await live.elements(until: { $0.shows("What a refresh costs") })
        let read = nodes.firstIndex { $0.label == LabListCopy.read || $0.value == LabListCopy.read }
        let first = nodes.firstIndex { $0.label == "Open Why length misleads" }
        #expect(try #require(read) < (try #require(first)))
        #expect(await live.press("Open Why length misleads"))
        #expect(await live.press("Open What a refresh costs"))
        #expect(try await WindowEvents.wait { opened.count == 2 })
        #expect(opened == refs.map(\.path))

        let plain = LabChangeLine(date: "2026-11-21", label: "A finding", headline: nil, verdict: nil, ref: nil)
        let bare = await LiveAccessibilityTree(LabChangeRow(line: plain, now: Date()) { _ in },
                                               size: CGSize(width: 600, height: 200))
        defer { bare.close() }
        let without = await bare.elements(until: { $0.shows("A finding") })
        #expect(without.shows("A finding"))
        #expect(!without.shows(LabListCopy.read))
    }

    @Test func aSourceShowsItsTitleAndDate() async throws {
        let now = try #require(ISO8601DateFormatter().date(from: "2026-12-20T12:00:00Z"))
        let titled = LabEvidence(target: "summary-drift-notes", why: "", line: 1, title: "Why length misleads",
                                 asOf: "2026-11-19", path: "knowledge-base/topics/summary-drift-notes.md")
        var opened: [String] = []
        let live = await LiveAccessibilityTree(LabSourceRow(evidence: titled, now: now) { opened.append($0) },
                                               size: CGSize(width: 600, height: 200))
        defer { live.close() }
        let day = try #require(LabListModel.relativeDay("2026-11-19", now: now))
        let nodes = await live.elements(until: { $0.shows("Why length misleads") })
        #expect(nodes.shows(day))
        #expect(await live.press("Open Why length misleads"))
        #expect(try await WindowEvents.wait { opened == ["knowledge-base/topics/summary-drift-notes.md"] })

        // An engine from before titles: the name comes from the target, which is what opens.
        let bare = LabEvidence(target: "summary-drift-notes", why: "", line: 1)
        let old = await LiveAccessibilityTree(LabSourceRow(evidence: bare, now: now) { opened.append($0) },
                                              size: CGSize(width: 600, height: 200))
        defer { old.close() }
        #expect(await old.press("Open \(LabThreadModel.sourceName("summary-drift-notes"))"))
        #expect(try await WindowEvents.wait { opened.last == "summary-drift-notes" })
    }

    // MARK: - Opening and going back

    /// From a source on the thread page, through a link inside the note, and back again.
    @Test func linksOpenOverTheThreadAndBackRetraces() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        await vault.state.labService.refresh()
        let reader = LabReader(base: ReadingVault.thread)
        let live = await vault.openLab(reader); defer { live.close() }

        #expect(await live.press("Open What a refresh costs"))
        #expect(try await WindowEvents.wait { reader.stack.pages == [.note(ReadingVault.cost)] })
        let first = await live.elements(until: { $0.shows(LabListCopy.openInKB) })
        #expect(first.shows(ReadingVault.threadTitle) && first.shows("What a refresh costs"))

        let web = try await NotePage.showing("Measured by", in: live.window)
        try await NotePage.click("alex", in: web)
        #expect(try await WindowEvents.wait {
            reader.stack.pages == [.note(ReadingVault.cost), .note(ReadingVault.alex)] })
        #expect(vault.state.requestedSidebar == nil)
        #expect(vault.state.pendingKBNote == nil)

        // A covered page is not read out, so there is one Back.
        let nodes = await live.elements(until: { $0.filter { $0.label == LabListCopy.back }.count == 1 })
        #expect(nodes.filter { $0.label == LabListCopy.back }.count == 1)
        #expect(await live.press(LabListCopy.back))
        #expect(try await WindowEvents.wait { reader.stack.pages == [.note(ReadingVault.cost)] })
        #expect(await live.press(LabListCopy.back))
        #expect(try await WindowEvents.wait { reader.stack.pages.isEmpty })
        #expect(reader.base == ReadingVault.thread)
    }

    /// ⌘[ steps back one page, not one per open page.
    @Test func theShortcutGoesBackOnePage() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow(ReadingVault.cost, in: vault.state.knowledgeBaseService)
        reader.follow(ReadingVault.demo, in: vault.state.knowledgeBaseService)
        _ = try await NotePage.showing("Owned by", in: live.window)
        try await KeyWindowGate.run {
            live.window.makeKeyAndOrderFront(nil)
            let event = try #require(NSEvent.keyEvent(
                with: .keyDown, location: .zero, modifierFlags: .command, timestamp: ProcessInfo.processInfo.systemUptime,
                windowNumber: live.window.windowNumber, context: nil, characters: "[", charactersIgnoringModifiers: "[",
                isARepeat: false, keyCode: 33))
            #expect(live.window.performKeyEquivalent(with: event))
            #expect(try await WindowEvents.wait { reader.stack.pages.count < 2 })
            try await Task.sleep(for: .milliseconds(300))
            #expect(reader.stack.pages == [.note(ReadingVault.cost)])
        }
    }

    @Test func aMissingNoteIsSaidAndOpensNothing() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow(ReadingVault.alex, in: vault.state.knowledgeBaseService)
        let web = try await NotePage.showing("Works on", in: live.window)
        try await NotePage.click("no-such-note", in: web)
        #expect(try await WindowEvents.wait { reader.missedClick != nil })
        #expect(reader.stack.pages == [.note(ReadingVault.alex)])
        // The message goes away by itself, and the note stays.
        #expect(try await WindowEvents.wait(upTo: 15_000) { reader.missedClick == nil })
        #expect(reader.stack.pages == [.note(ReadingVault.alex)])
        #expect(vault.state.requestedSidebar == nil)
    }

    @Test func aMissedClickShowsItsMessage() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        // Clicked again while it reads: a slow reader could otherwise find it already gone.
        let nodes = await live.elements(until: { nodes in
            if nodes.shows(LabListCopy.noteMissing) { return true }
            reader.follow("no-such-note", in: vault.state.knowledgeBaseService)
            return false
        })
        #expect(nodes.shows(LabListCopy.noteMissing))
        #expect(reader.stack.pages.isEmpty)
    }

    /// The Lab opened first: the click waits for the index the page itself starts building.
    @Test func aClickWaitsForTheIndex() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        let kb = vault.state.knowledgeBaseService
        let reader = LabReader()
        #expect(kb.state == .idle)
        reader.follow("the-demo", in: kb)
        reader.follow("alex", in: kb)
        #expect(reader.waiting == "alex")
        #expect(reader.missedClick == nil && reader.stack.pages.isEmpty)
        let live = await vault.openLab(reader); defer { live.close() }
        #expect(try await WindowEvents.wait(upTo: 20_000) { reader.stack.pages == [.note(ReadingVault.alex)] })
        #expect(reader.missedClick == nil && reader.waiting == nil)
    }

    @Test func choosingOrGoingBackDropsAWaitingClick() throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        let kb = vault.state.knowledgeBaseService
        let reader = LabReader()
        reader.follow("alex", in: kb)
        reader.back()
        #expect(reader.waiting == nil)
        reader.follow("alex", in: kb)
        reader.choose(ReadingVault.thread)
        #expect(reader.waiting == nil)
    }

    /// The row of the thread already chosen closes the note over it.
    @Test func choosingAThreadClosesWhatIsOpen() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        await vault.state.labService.refresh()
        let reader = LabReader(base: ReadingVault.thread)
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow("alex", in: vault.state.knowledgeBaseService)
        #expect(reader.stack.pages.count == 1)
        #expect(await live.press("lab-row-\(ReadingVault.thread)"))
        #expect(try await WindowEvents.wait { reader.stack.pages.isEmpty })
        #expect(reader.base == ReadingVault.thread)

        reader.follow("alex", in: vault.state.knowledgeBaseService)
        #expect(await live.press(LabListCopy.howItWorks))
        #expect(try await WindowEvents.wait { reader.stack.pages.isEmpty && reader.base == nil })
    }

    /// A link to the thread's own front page is the thread, not a copy of it.
    @Test func aLinkToTheThreadReturnsToIt() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let kb = vault.state.knowledgeBaseService
        let reader = LabReader(base: ReadingVault.thread)
        reader.follow("the-demo", in: kb)
        #expect(reader.handleWikilink("summary-drift", in: kb))
        #expect(reader.stack.pages.isEmpty)
        // Over the findings page there is no thread under it, so it opens as a page.
        reader.choose(nil)
        #expect(reader.handleWikilink("summary-drift", in: kb))
        #expect(reader.stack.pages == [.thread(ReadingVault.thread)])
    }

    @Test func headingLinksAndTicketsOpenNoPage() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let kb = vault.state.knowledgeBaseService
        var headings: [String] = []
        let reader = LabReader(openInObsidian: { headings.append($0) })
        reader.follow("alex", in: kb)
        #expect(reader.handleWikilink("#Role", in: kb))
        #expect(headings == ["#Role"])
        #expect(!reader.handleWikilink("PROJ-1234", in: kb))
        #expect(reader.stack.pages == [.note(ReadingVault.alex)])
        #expect(reader.missedClick == nil)
    }

    /// A link to a vault file the note index doesn't cover opens in Obsidian, as in the
    /// Knowledge Base; it isn't called missing.
    @Test func aLinkToAFileOutsideTheNotesOpensInObsidian() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let kb = vault.state.knowledgeBaseService
        var opened: [String] = []
        let reader = LabReader(openInObsidian: { opened.append($0) })
        reader.follow("alex", in: kb)
        #expect(reader.handleWikilink("action-items-2026-04-27", in: kb))
        #expect(opened == ["action-items-2026-04-27"])
        #expect(reader.missedClick == nil)
        #expect(reader.handleWikilink("no-such-note", in: kb))
        #expect(!opened.contains("no-such-note"))
        #expect(reader.missedClick != nil)
        #expect(reader.stack.pages == [.note(ReadingVault.alex)])
    }

    /// ↓ on the last thread moves nowhere, so the note over it stays.
    @Test func anArrowKeyThatMovesNowhereKeepsTheNote() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        await vault.state.labService.refresh()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        // The row's click also gives the list the keys.
        #expect(await live.press("lab-row-\(ReadingVault.thread)"))
        #expect(try await WindowEvents.wait { reader.base == ReadingVault.thread })
        try await KeyWindowGate.run {
            live.window.makeKeyAndOrderFront(nil)
            reader.follow("alex", in: vault.state.knowledgeBaseService)
            try await Task.sleep(for: .milliseconds(300))
            WindowEvents.press(WindowEvents.down, in: live.window)
            try await Task.sleep(for: .milliseconds(300))
            #expect(reader.stack.pages == [.note(ReadingVault.alex)])
            // The keys do reach the list: from no thread, ↓ chooses the first.
            reader.choose(nil)
            try await Task.sleep(for: .milliseconds(300))
            WindowEvents.press(WindowEvents.down, in: live.window)
            #expect(try await WindowEvents.wait { reader.base == ReadingVault.thread })
        }
    }

    /// The chosen thread leaves the list: an open note stays, over the findings page.
    @Test func aThreadThatLeavesTheListIsNotKeptUnderANote() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader(base: "a")
        reader.listChanged(from: ["a", "b"], to: ["b"])
        #expect(reader.base == "a")  // nothing over it: the thread page itself says it is gone
        reader.follow("alex", in: vault.state.knowledgeBaseService)
        reader.listChanged(from: ["a", "b"], to: ["a"])
        #expect(reader.base == "a")
        reader.listChanged(from: ["a"], to: [])
        #expect(reader.base == nil)
        #expect(reader.stack.pages == [.note(ReadingVault.alex)])
    }

    /// A thread named on a note opens over it; the thread under the note is returned to.
    @Test func aNoteNamesTheThreadsThatUseIt() async throws {
        let uses = """
        {"schema_version":1,"notes":{"\(ReadingVault.alex)":[
          {"slug":"\(ReadingVault.thread)","title":"\(ReadingVault.threadTitle)"}]}}
        """
        let vault = try ReadingVault(uses: uses); defer { vault.tearDown() }
        await vault.loadNotes()
        await vault.state.labService.refresh()
        #expect(try await WindowEvents.wait { !vault.state.labService.uses.isEmpty })
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow("alex", in: vault.state.knowledgeBaseService)
        #expect(await live.press("Open \(ReadingVault.threadTitle)"))
        #expect(try await WindowEvents.wait {
            reader.stack.pages == [.note(ReadingVault.alex), .thread(ReadingVault.thread)] })

        reader.choose(ReadingVault.thread)
        reader.follow("alex", in: vault.state.knowledgeBaseService)
        #expect(await live.press("Open \(ReadingVault.threadTitle)"))
        #expect(try await WindowEvents.wait { reader.stack.pages.isEmpty })
        #expect(reader.base == ReadingVault.thread)
        #expect(vault.state.requestedSidebar == nil)
        #expect(vault.state.pendingLabThread == nil)
    }

    // MARK: - On to the Knowledge Base

    @Test func aNoteLeadsOnToTheKnowledgeBase() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow("alex", in: vault.state.knowledgeBaseService)
        #expect(await live.press(LabListCopy.openInKB))
        #expect(try await WindowEvents.wait { vault.state.requestedSidebar == .knowledgeBase })
        #expect(vault.state.pendingKBNote == ReadingVault.alex)
        #expect(vault.state.pendingKBConnections == nil)

        vault.state.requestedSidebar = nil
        #expect(await live.press("Connections"))
        #expect(try await WindowEvents.wait { vault.state.pendingKBConnections == ReadingVault.alex })
        #expect(vault.state.requestedSidebar == .knowledgeBase)
    }

    /// The Knowledge Base takes a Connections request to its map, once the index is built.
    @Test func theKnowledgeBaseShowsRequestedConnections() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        let state = vault.state
        state.requestKBConnections(ReadingVault.alex)
        let live = await LiveAccessibilityTree(vault.environment(KnowledgeBaseView(
            pendingConnections: Binding(get: { state.pendingKBConnections }, set: { state.pendingKBConnections = $0 }))))
        defer { live.close() }
        live.window.orderBack(nil)
        #expect(try await WindowEvents.wait(upTo: 20_000) { state.pendingKBConnections == nil })
        #expect(state.knowledgeBaseService.state == .loaded)
        #expect(state.knowledgeBaseService.overviewPane == .map)
    }

    // MARK: - Nothing lost

    /// A half-typed comment and the scroll position are there after another note and Back.
    @Test func aHalfTypedCommentSurvivesAnotherNote() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow("alex", in: vault.state.knowledgeBaseService)
        let web = try await NotePage.showing("Works on", in: live.window)
        let opened = try await web.evaluateJavaScript("""
        (() => { const p = document.querySelector('#doc p'); const r = document.createRange(); r.selectNodeContents(p);
                 const s = window.getSelection(); s.removeAllRanges(); s.addRange(r);
                 document.dispatchEvent(new KeyboardEvent('keydown', { key: 'm', metaKey: true, shiftKey: true }));
                 document.getElementById('composer-text').value = 'Half a thought';
                 window.scrollTo(0, 700);
                 return !document.getElementById('composer').hidden; })()
        """)
        #expect(opened as? Bool == true)
        let scrolled = try await web.evaluateJavaScript("window.scrollY") as? Double ?? 0
        #expect(scrolled > 0)

        try await NotePage.click("the-demo", in: web)
        _ = try await NotePage.showing("Owned by", in: live.window)
        #expect(reader.stack.pages == [.note(ReadingVault.alex), .note(ReadingVault.demo)])
        reader.back()
        #expect(try await WindowEvents.wait { NotePage.all(in: live.window).count == 1 })

        let same = try await NotePage.showing("Works on", in: live.window)
        #expect(same === web)
        #expect(try await same.evaluateJavaScript("document.getElementById('composer-text').value") as? String == "Half a thought")
        #expect(try await same.evaluateJavaScript("document.getElementById('composer').hidden") as? Bool == false)
        #expect(try await same.evaluateJavaScript("window.scrollY") as? Double == scrolled)
    }

    /// Back closes the note with an in-place fix still open: the fix is saved, as in the
    /// Knowledge Base.
    @Test func backSavesAnInPlaceFix() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow("regeneration-cost-notes", in: vault.state.knowledgeBaseService)
        let web = try await NotePage.showing("Measured by", in: live.window)
        let typed = try await web.evaluateJavaScript("""
        (() => { document.querySelector('#doc p').dispatchEvent(new MouseEvent('dblclick', { bubbles: true, cancelable: true }));
                 const t = document.querySelector('.block-editor textarea'); if (!t) return false;
                 t.value = 'Measured twice.'; t.dispatchEvent(new Event('input')); return true; })()
        """)
        #expect(typed as? Bool == true)
        try await Task.sleep(for: .milliseconds(500))
        #expect(await live.press(LabListCopy.back))
        #expect(try await WindowEvents.wait(upTo: 15_000) {
            (try? String(contentsOf: vault.url(ReadingVault.cost), encoding: .utf8))?.contains("Measured twice.") == true })
        #expect(reader.stack.pages.isEmpty)
    }

    @Test func aNoteThatIsGoneSaysSoWithBack() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow("the-demo", in: vault.state.knowledgeBaseService)
        _ = try await NotePage.showing("Owned by", in: live.window)
        try FileManager.default.removeItem(at: vault.url(ReadingVault.demo))
        await vault.state.knowledgeBaseService.reparseAndWait()
        let nodes = await live.elements(until: { $0.shows(LabListCopy.noteMissing) })
        #expect(nodes.shows(LabListCopy.noteMissing))
        #expect(reader.missedClick == nil)
        #expect(await live.press(LabListCopy.back))
        #expect(try await WindowEvents.wait { reader.stack.pages.isEmpty })
    }

    /// A note marked private while it is open gets its lock at the next scan.
    @Test func aNoteMadePrivateWhileOpenGetsItsLock() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let privacy = vault.state.knowledgeBasePrivacy
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow("the-demo", in: vault.state.knowledgeBaseService)
        _ = try await NotePage.showing("Owned by", in: live.window)
        #expect(try await WindowEvents.wait {
            vault.runner.calls(to: "false").contains { $0.starts(with: ["kb", "classify"]) } })
        try await Task.sleep(for: .milliseconds(300))
        #expect(!privacy.privatePaths.contains(ReadingVault.demo))

        vault.answers.markPrivate()
        try "---\ntype: project\nvisibility: private\n---\n# The demo\n\nOwned by [[alex]].\n"
            .write(to: vault.url(ReadingVault.demo), atomically: true, encoding: .utf8)
        await vault.state.knowledgeBaseService.reparseAndWait()
        #expect(try await WindowEvents.wait { privacy.privatePaths.contains(ReadingVault.demo) })
        #expect(await live.elements(until: { $0.shows(KBTrustLine.privateWords) }).shows(KBTrustLine.privateWords))
    }

    // MARK: - Unread replies

    /// Through the Lab page itself: a reply that lands under an open note is unread until Back.
    @Test func aReplyUnderAnOpenNoteIsUnreadUntilBack() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let state = vault.state
        await state.labService.refresh()
        let reader = LabReader(base: ReadingVault.thread)
        let live = await vault.openLab(reader); defer { live.close() }
        #expect(try await WindowEvents.wait {
            state.labSeen.newestSeen(ReadingVault.thread) == ReadingVault.seenReply })

        reader.follow("alex", in: state.knowledgeBaseService)
        _ = try await NotePage.showing("Works on", in: live.window)
        let newer = "2026-11-22 09:30"
        vault.answers.reply(at: newer)
        await state.labService.refresh()
        #expect(try await WindowEvents.wait {
            state.labService.cachedThread(ReadingVault.thread).flatMap(LabThreadModel.newestReply) == newer })
        try await Task.sleep(for: .milliseconds(500))
        #expect(state.labSeen.newestSeen(ReadingVault.thread) == ReadingVault.seenReply)

        reader.back()
        #expect(try await WindowEvents.wait { state.labSeen.newestSeen(ReadingVault.thread) == newer })
    }

    @Test func aCoveredThreadLeavesRepliesUnread() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.state.labService.refresh()
        let shown = Shown(false)
        let live = await LiveAccessibilityTree(vault.environment(ThreadHarness(shown: shown)))
        defer { live.close() }
        live.window.orderFrontRegardless()
        #expect(try await WindowEvents.wait(upTo: 15_000) {
            vault.state.labService.cachedThread(ReadingVault.thread) != nil })
        try await Task.sleep(for: .milliseconds(500))
        #expect(vault.state.labSeen.newestSeen(ReadingVault.thread) == nil)
        shown.isShown = true
        #expect(try await WindowEvents.wait {
            vault.state.labSeen.newestSeen(ReadingVault.thread) == ReadingVault.seenReply })
    }

    /// A read that began while the page showed and lands after a note covered it.
    @Test func aReadThatLandsUnderANoteLeavesRepliesUnread() async throws {
        let gate = Gate()
        let vault = try ReadingVault(show: { await gate.pass() }); defer { vault.tearDown() }
        let shown = Shown(true)
        let live = await LiveAccessibilityTree(vault.environment(ThreadHarness(shown: shown)))
        defer { live.close() }
        live.window.orderFrontRegardless()
        for _ in 0..<200 where await gate.arrivals == 0 { try await Task.sleep(for: .milliseconds(50)) }
        #expect(await gate.arrivals > 0)
        shown.isShown = false
        try await Task.sleep(for: .milliseconds(500))
        await gate.open()
        #expect(try await WindowEvents.wait(upTo: 15_000) {
            vault.state.labService.cachedThread(ReadingVault.thread) != nil })
        try await Task.sleep(for: .milliseconds(500))
        #expect(vault.state.labSeen.newestSeen(ReadingVault.thread) == nil)
    }

    // MARK: - Names

    @Test func aNoteIsCalledByItsTopHeading() {
        let path = "knowledge-base/topics/2026-11-19-length-notes.md"
        #expect(LabNoteTitle.of(path, text: "---\ntitle: x\n# not this\n---\n\n# Why **length** misleads\n") == "Why length misleads")
        #expect(LabNoteTitle.of(path, text: "```\n# a comment\n```\n# The heading\n") == "The heading")
        #expect(LabNoteTitle.of(path, text: "No heading.\n") == LabThreadModel.sourceName(path))
        #expect(LabNoteTitle.of(path, text: nil) == LabThreadModel.sourceName(path))
    }
}
