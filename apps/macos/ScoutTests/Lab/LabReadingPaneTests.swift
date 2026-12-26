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

/// Git for the note writer, counting its commits. It can keep the first one waiting until
/// `release`: the note is on disk by then, and its save isn't over. That commit can also fail.
private actor HeldCommits: GitServiceProtocol {
    struct Refused: Error {}

    private(set) var count = 0
    private let holdsFirst: Bool
    private let failsFirst: Bool
    private var held: CheckedContinuation<Void, Never>?

    init(holdsFirst: Bool = false, failsFirst: Bool = false) {
        self.holdsFirst = holdsFirst
        self.failsFirst = failsFirst
    }

    func commitPaths(_ relPaths: [String], message: String) async throws {
        count += 1
        guard count == 1 else { return }
        if holdsFirst { await withCheckedContinuation { held = $0 } }
        if failsFirst { throw Refused() }
    }

    /// Lets the first commit go; false when it never began.
    func release() async -> Bool {
        for _ in 0..<100 where held == nil { try? await Task.sleep(for: .milliseconds(50)) }
        guard let held else { return false }
        self.held = nil
        held.resume()
        return true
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
    let writerBox: KnowledgeBaseWriterBox
    let runner = RuleBasedRunner()
    let answers = Answers()

    /// `show`, when given, runs before each `lab show` is answered. `uses` is what `lab uses`
    /// answers, if anything. `extra` adds notes by path, and `thread` replaces the thread's page.
    /// `git` takes the commits of saved notes.
    init(show: (@Sendable () async -> Void)? = nil, uses: String? = nil,
         extra: [String: String] = [:], thread page: String? = nil, git: HeldCommits? = nil) throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("lab-reading-\(UUID().uuidString)", isDirectory: true)
            .resolvingSymlinksInPath()
        let filler = (1...150).map { "Line \($0) of the note." }.joined(separator: "\n\n")
        let notes = [
            Self.alex: "---\ntype: person\n---\n# Alex\n\nWorks on [[the-demo]], not on [[no-such-note]].\n\n\(filler)\n",
            Self.demo: "---\ntype: project\n---\n# The demo\n\nOwned by [[alex]], studied in [[summary-drift]]. Tracked as [#XI7391].\n",
            Self.cost: "# What a refresh costs\n\nMeasured by [[alex]].\n",
            "action-items/action-items-2026-04-27.md": "# A day\n",
            Self.front: "# Keeping cached summaries honest\n\nA thread.\n",
        ]
        for (path, text) in notes.merging(extra, uniquingKeysWith: { $1 }) {
            let url = root.appendingPathComponent(path)
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try text.write(to: url, atomically: true, encoding: .utf8)
        }
        let answers = answers
        let list = try labFixture("lab-list"), thread = try page ?? labFixture("lab-thread")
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
        if let git {
            writerBox = KnowledgeBaseWriterBox(writer: KnowledgeBaseFileWriter(scoutDirectory: root, gitService: git))
        } else {
            writerBox = state.knowledgeBaseWriterBox
        }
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
        // The page reads the notes again when it appears, as nothing watches this vault. A link
        // followed meanwhile waits, and only the last one is kept.
        await state.knowledgeBaseService.scanSettled()
        return live
    }

    func environment(_ view: some View) -> some View {
        view.environmentObject(state)
            .environmentObject(state.labService)
            .environmentObject(state.vaultUndo)
            .environmentObject(state.knowledgeBaseService)
            .environmentObject(writerBox)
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
        var states: [String] = []
        for web in all(in: window) { states.append(await state(of: web)) }
        let seen = states.isEmpty ? "no web page in the window" : states.joined(separator: "\n")
        return try #require(nil as WKWebView?, "no note page came to show \(text):\n\(seen)")
    }

    /// Where a page is, for a test that timed out waiting for it.
    private static func state(of web: WKWebView) async -> String {
        let reader: String
        do {
            let answer = try await web.evaluateJavaScript("""
            window.kbReaderState ? JSON.stringify(window.kbReaderState()).slice(0, 300)
                                 : 'no kbReaderState, document ' + document.readyState
            """)
            reader = answer as? String ?? "nothing"
        } catch {
            reader = "JavaScript error: \(error)"
        }
        return "url \(web.url?.absoluteString ?? "none"), isLoading \(web.isLoading), reader: \(reader)"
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

    /// A title that wraps: its second line starts where the first does.
    @Test func aWrappedTitleIsLeftAligned() throws {
        let source = LabEvidence(target: "b", why: "", line: 1, title: "Measuring summaries of long notes again",
                                 path: "knowledge-base/topics/b.md")
        let renderer = ImageRenderer(content: LabSourceRow(evidence: source, now: Date()) { _ in }
            .frame(width: 215, alignment: .leading).environment(\.colorScheme, .light))
        let image = NSBitmapImageRep(cgImage: try #require(renderer.cgImage))
        // The leftmost drawn pixel of each line of text; blank rows of pixels part the lines.
        var lines: [Int] = []
        var inLine = false
        for y in 0..<image.pixelsHigh {
            let left = (0..<image.pixelsWide).first { (image.colorAt(x: $0, y: y)?.alphaComponent ?? 0) > 0.3 }
            if let left {
                if inLine { lines[lines.count - 1] = min(lines[lines.count - 1], left) } else { lines.append(left) }
            }
            inLine = left != nil
        }
        try #require(lines.count == 2, "the title didn't wrap once: \(lines)")
        #expect(abs(lines[0] - lines[1]) <= 3, "the lines start at \(lines)")
    }

    /// A title is a note's heading as written: its markdown is not shown in a link.
    @Test func titlesShowNoMarkdown() async throws {
        let ref = LabNoteRef(path: "knowledge-base/topics/a.md", title: "Why **length** misleads")
        let line = LabChangeLine(date: "2026-11-21", label: "A finding", headline: nil, verdict: nil, ref: nil, refs: [ref])
        let source = LabEvidence(target: "b", why: "", line: 1, title: "What a `refresh` costs",
                                 path: "knowledge-base/topics/b.md")
        var opened: [String] = []
        let live = await LiveAccessibilityTree(VStack {
            LabChangeRow(line: line, now: Date()) { opened.append($0) }
            LabSourceRow(evidence: source, now: Date()) { opened.append($0) }
            KBEditorView.labUsesView([LabUse(slug: "s", title: "Keeping *caches* honest")]) { opened.append($0) }
        }, size: CGSize(width: 600, height: 300))
        defer { live.close() }
        #expect(await live.press("Open Why length misleads", timeout: .seconds(5)))
        #expect(await live.press("Open What a refresh costs", timeout: .seconds(5)))
        #expect(await live.press("Open Keeping caches honest", timeout: .seconds(5)))
        #expect(try await WindowEvents.wait { opened == [ref.path, "knowledge-base/topics/b.md", "s"] })
    }

    /// The fixture thread with its second source's `path` null (as the engine sends for a name
    /// two notes share), or with no `path` key at all (as an older engine does). `target`
    /// replaces the name it links.
    private func page(sourcePathIsNull: Bool, target: String? = nil) throws -> String {
        var thread = try #require(JSONSerialization.jsonObject(with: Data(labFixture("lab-thread").utf8)) as? [String: Any])
        var rows = try #require(thread["evidence"] as? [[String: Any]])
        for key in ["title", "as_of", "path"] { rows[1][key] = sourcePathIsNull ? NSNull() : nil }
        if let target { rows[1]["target"] = target }
        thread["evidence"] = rows
        return String(decoding: try JSONSerialization.data(withJSONObject: thread), as: UTF8.self)
    }

    private static let namesake = "knowledge-base/projects/regeneration-cost-notes.md"

    /// Two notes answer to the source's name: neither is opened, and the name is still there to
    /// read. A vault file of that name outside the notes changes nothing.
    @Test func aSourceNameTwoNotesShareIsPlainText() async throws {
        let vault = try ReadingVault(extra: [Self.namesake: "# Another note\n",
                                              "action-items/regeneration-cost-notes.md": "# A list\n"], thread: page(sourcePathIsNull: true))
        defer { vault.tearDown() }
        await vault.loadNotes()
        await vault.state.labService.refresh()
        let reader = LabReader(base: ReadingVault.thread)
        let live = await vault.openLab(reader); defer { live.close() }
        #expect(vault.state.knowledgeBaseService.index.existsInVault("regeneration-cost-notes"))
        let name = LabThreadModel.sourceName("regeneration-cost-notes")
        let nodes = await live.elements(until: { $0.shows(name) })
        #expect(nodes.contains { $0.label == name || $0.value == name })
        #expect(nodes.shows("Open Why length misleads"))
        #expect(!nodes.shows("Open \(name)"))
        #expect(await !live.press("Open \(name)", timeout: .seconds(3)))
        #expect(reader.stack.pages.isEmpty)
    }

    /// A source outside the notes has no path either, and opens in Obsidian as its link in a
    /// note does. The Lab reads the notes itself here, so the row also has to catch up with them.
    @Test func aSourceOutsideTheNotesOpensInObsidian() async throws {
        let day = "action-items-2026-04-27"
        let vault = try ReadingVault(thread: page(sourcePathIsNull: true, target: day)); defer { vault.tearDown() }
        await vault.state.labService.refresh()
        var opened: [String] = []
        let reader = LabReader(base: ReadingVault.thread, openInObsidian: { opened.append($0) })
        let live = await vault.openLab(reader); defer { live.close() }
        #expect(await live.press("Open \(LabThreadModel.sourceName(day))"))
        #expect(try await WindowEvents.wait { opened == [day] })
        #expect(reader.stack.pages.isEmpty && reader.missedClick == nil)
    }

    /// An older engine sends no path: the app finds the note by its name.
    @Test func aSourceWithoutAPathOpensByName() async throws {
        let vault = try ReadingVault(thread: page(sourcePathIsNull: false)); defer { vault.tearDown() }
        await vault.loadNotes()
        await vault.state.labService.refresh()
        let reader = LabReader(base: ReadingVault.thread)
        let live = await vault.openLab(reader); defer { live.close() }
        #expect(await live.press("Open \(LabThreadModel.sourceName("regeneration-cost-notes"))"))
        #expect(try await WindowEvents.wait { reader.stack.pages == [.note(ReadingVault.cost)] })
    }

    /// A row with a date and no note still says its date.
    @Test func aPlainSourceKeepsItsDate() async throws {
        let now = try #require(ISO8601DateFormatter().date(from: "2026-12-20T12:00:00Z"))
        let row = try JSONDecoder().decode(LabEvidence.self, from: Data(
            #"{"target":"length-notes","why":"","line":1,"title":null,"as_of":"2026-11-19","path":null}"#.utf8))
        let live = await LiveAccessibilityTree(LabSourceRow(evidence: row, now: now) { _ in },
                                               size: CGSize(width: 600, height: 200))
        defer { live.close() }
        let day = try #require(LabListModel.relativeDay("2026-11-19", now: now))
        let nodes = await live.elements(until: { $0.shows(day) })
        #expect(nodes.shows("Length notes") && nodes.shows(day))
        #expect(!nodes.shows("Open Length notes"))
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
        // The name may be another name of a note that exists, so it isn't called missing.
        let message = "Couldn't find a note named “no-such-note”."
        // Clicked again while it reads: a slow reader could otherwise find it already gone.
        let nodes = await live.elements(until: { nodes in
            if nodes.shows(message) { return true }
            reader.follow("topics/no-such-note#Part", in: vault.state.knowledgeBaseService)
            return false
        })
        #expect(nodes.shows(message))
        #expect(!nodes.shows(LabListCopy.noteMissing))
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

    /// A `[#TAG]` chip in a note opened here searches the Knowledge Base for the tag.
    @Test func aTagLeadsOnToTheKnowledgeBaseSearch() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow("the-demo", in: vault.state.knowledgeBaseService)
        let web = try await NotePage.showing("Owned by", in: live.window)
        let clicked = try await web.evaluateJavaScript(
            "(() => { const a = document.querySelector('#doc a.tag'); if (!a) return false; a.click(); return true; })()")
        try #require(clicked as? Bool == true, "no tag in the note")
        #expect(try await WindowEvents.wait { vault.state.requestedSidebar == .knowledgeBase })
        #expect(vault.state.pendingKBTag == "XI7391")
        #expect(reader.stack.pages == [.note(ReadingVault.demo)])
    }

    @Test func theKnowledgeBaseSearchesForARequestedTag() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        let state = vault.state
        state.requestKBTag("XI7391")
        let live = await LiveAccessibilityTree(vault.environment(KnowledgeBaseView(
            pendingTag: Binding(get: { state.pendingKBTag }, set: { state.pendingKBTag = $0 }))))
        defer { live.close() }
        live.window.orderBack(nil)
        #expect(try await WindowEvents.wait { state.pendingKBTag == nil })
        let nodes = await live.elements(until: { $0.contains { $0.value == "#XI7391" } })
        #expect(nodes.contains { $0.value == "#XI7391" })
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
        _ = try await openFix("Measured twice.", in: live, reader, vault)
        #expect(await live.press(LabListCopy.back))
        #expect(try await saved("Measured twice.", vault))
        #expect(reader.stack.pages.isEmpty)
    }

    /// Another page over the note ("Linked from", "Used in the Lab") saves an open fix too, and
    /// the fix is still open on the way back.
    @Test func coveringANoteSavesAnInPlaceFix() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        let web = try await openFix("Measured twice.", in: live, reader, vault)
        reader.follow("alex", in: vault.state.knowledgeBaseService)
        #expect(try await saved("Measured twice.", vault))
        #expect(reader.stack.pages == [.note(ReadingVault.cost), .note(ReadingVault.alex)])

        reader.back()
        #expect(try await WindowEvents.wait { NotePage.all(in: live.window).count == 1 })
        #expect(try await web.evaluateJavaScript("document.querySelector('.block-editor textarea')?.value ?? ''")
            as? String == "Measured twice.")

        // Discard takes back what covering the note saved.
        try await press("discard", in: web)
        #expect(try await onDisk(Self.costText, vault))
    }

    private static let costText = "# What a refresh costs\n\nMeasured by [[alex]].\n"

    /// Discard with nothing saved yet leaves the file alone.
    @Test func discardingAFixWritesNothing() async throws {
        let git = HeldCommits()
        let vault = try ReadingVault(git: git); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        let before = try FileManager.default.attributesOfItem(atPath: vault.url(ReadingVault.cost).path)
        let web = try await openFix("Measured twice.", in: live, reader, vault)
        try await press("discard", in: web)
        _ = try await NotePage.showing("Measured by", in: live.window)
        try await Task.sleep(for: .milliseconds(500))
        let after = try FileManager.default.attributesOfItem(atPath: vault.url(ReadingVault.cost).path)
        // A save replaces the file, so its number would change with its date.
        #expect(after[.systemFileNumber] as? Int == before[.systemFileNumber] as? Int)
        #expect(after[.modificationDate] as? Date == before[.modificationDate] as? Date)
        #expect(await git.count == 0)
    }

    /// The original text comes back while the covering save is still being written: by Discard,
    /// or typed again and finished with Done. It is saved after that save, even one whose
    /// commit failed.
    @Test(arguments: ["discard", "done"], [false, true])
    func theOriginalPutBackDuringASaveIsSavedAfterIt(button: String, commitFails: Bool) async throws {
        let git = HeldCommits(holdsFirst: true, failsFirst: commitFails)
        let vault = try ReadingVault(git: git); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        let web = try await openFix("Measured twice.", in: live, reader, vault)
        reader.follow("alex", in: vault.state.knowledgeBaseService)
        #expect(try await saved("Measured twice.", vault))
        reader.back()
        #expect(try await WindowEvents.wait { NotePage.all(in: live.window).count == 1 })

        if button == "done" { try await type("Measured by [[alex]].", in: web) }
        try await press(button, in: web)
        _ = try await NotePage.showing("Measured by", in: live.window)
        try await Task.sleep(for: .milliseconds(300))
        #expect(try String(contentsOf: vault.url(ReadingVault.cost), encoding: .utf8).contains("Measured twice."))
        #expect(await git.release())
        #expect(try await onDisk(Self.costText, vault))
    }

    private func onDisk(_ text: String, _ vault: ReadingVault) async throws -> Bool {
        try await WindowEvents.wait(upTo: 15_000) {
            (try? String(contentsOf: vault.url(ReadingVault.cost), encoding: .utf8)) == text }
    }

    /// Presses a button of the open edit: "done" or "discard".
    private func press(_ button: String, in web: WKWebView) async throws {
        let pressed = try await web.evaluateJavaScript("""
        (() => { const b = document.querySelector('.block-editor [data-act="\(button)"]');
                 if (!b) return false; b.click(); return true; })()
        """)
        try #require(pressed as? Bool == true, "no \(button) button: no edit is open")
    }

    /// Replaces the text of the open edit.
    private func type(_ text: String, in web: WKWebView) async throws {
        let typed = try await web.evaluateJavaScript("""
        (() => { const t = document.querySelector('.block-editor textarea'); if (!t) return false;
                 t.value = '\(text)'; t.dispatchEvent(new Event('input')); return true; })()
        """)
        try #require(typed as? Bool == true, "no edit is open")
    }

    private func saved(_ text: String, _ vault: ReadingVault) async throws -> Bool {
        try await WindowEvents.wait(upTo: 15_000) {
            (try? String(contentsOf: vault.url(ReadingVault.cost), encoding: .utf8))?.contains(text) == true }
    }

    /// Opens the cost note and types `text` over its paragraph, leaving the edit open.
    private func openFix(_ text: String, in live: LiveAccessibilityTree, _ reader: LabReader,
                         _ vault: ReadingVault) async throws -> WKWebView {
        reader.follow("regeneration-cost-notes", in: vault.state.knowledgeBaseService)
        let web = try await NotePage.showing("Measured by", in: live.window)
        let typed = try await web.evaluateJavaScript("""
        (() => { document.querySelector('#doc p').dispatchEvent(new MouseEvent('dblclick', { bubbles: true, cancelable: true }));
                 const t = document.querySelector('.block-editor textarea'); if (!t) return false;
                 t.value = '\(text)'; t.dispatchEvent(new Event('input')); return true; })()
        """)
        #expect(typed as? Bool == true)
        try await Task.sleep(for: .milliseconds(500))
        return web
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

    // MARK: - Keys

    private func editors(in view: NSView?) -> [NSTextView] {
        guard let view else { return [] }
        if let text = view as? NSTextView, !text.isFieldEditor { return [text] }
        return view.subviews.flatMap { editors(in: $0) }
    }

    /// Whether `view`, or something in it, has the window's keys.
    private func hasTheKeys(_ view: NSView, in window: NSWindow) -> Bool {
        (window.firstResponder as? NSView)?.isDescendant(of: view) == true
    }

    /// Whether the keys are anywhere in a covered page: SwiftUI puts its views in one with no
    /// opacity.
    private func onACoveredPage(_ window: NSWindow) -> Bool {
        var view = window.firstResponder as? NSView
        while let next = view {
            if next.alphaValue == 0 { return true }
            view = next.superview
        }
        return false
    }

    private func holder(_ window: NSWindow) -> String {
        window.firstResponder.map { String(describing: Swift.type(of: $0)) } ?? "nothing"
    }

    /// The thread page with "Half a thought" typed in its comment box, which has the keys.
    private func openDraft(_ vault: ReadingVault, _ reader: LabReader) async throws
        -> (live: LiveAccessibilityTree, box: NSTextView) {
        await vault.loadNotes()
        await vault.state.labService.refresh()
        let live = await vault.openLab(reader)
        #expect(await live.press("Comment on this thread"))
        #expect(try await WindowEvents.wait { !editors(in: live.window.contentView).isEmpty })
        let box = try #require(editors(in: live.window.contentView).first, "no comment box")
        try await KeyWindowGate.run {
            live.window.makeFirstResponder(box)
            WindowEvents.type("Half a thought", in: live.window)
            try await Task.sleep(for: .milliseconds(300))
        }
        try #require(box.string == "Half a thought" && hasTheKeys(box, in: live.window))
        return (live, box)
    }

    /// A note over a half-typed comment: the box gives up the keys and keeps the draft.
    @Test func aCoveredCommentBoxGivesUpTheKeys() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        let reader = LabReader(base: ReadingVault.thread)
        let (live, box) = try await openDraft(vault, reader); defer { live.close() }
        try await KeyWindowGate.run {
            reader.follow("alex", in: vault.state.knowledgeBaseService)
            _ = try await NotePage.showing("Works on", in: live.window)
            #expect(!hasTheKeys(box, in: live.window), "the keys are on \(holder(live.window))")
            WindowEvents.type("zz", in: live.window)
            try await Task.sleep(for: .milliseconds(300))
            #expect(box.string == "Half a thought")

            reader.back()
            #expect(try await WindowEvents.wait { NotePage.all(in: live.window).isEmpty })
            try await Task.sleep(for: .milliseconds(300))
            #expect(editors(in: live.window.contentView).map(\.string) == ["Half a thought"])
            // The box is the same one, and takes the keys again.
            #expect(live.window.makeFirstResponder(box))
            WindowEvents.type("!", in: live.window)
            try await Task.sleep(for: .milliseconds(300))
            #expect(box.string == "Half a thought!" && !box.isHiddenOrHasHiddenAncestor)
        }
    }

    /// A note that has the keys gives them up when another opens over it, also while another
    /// window is the key one.
    @Test func aCoveredNoteGivesUpTheKeys() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        await vault.loadNotes()
        let reader = LabReader()
        let live = await vault.openLab(reader); defer { live.close() }
        reader.follow("alex", in: vault.state.knowledgeBaseService)
        let web = try await NotePage.showing("Works on", in: live.window)
        try await KeyWindowGate.run {
            let other = NSWindow(contentRect: CGRect(x: 0, y: 0, width: 200, height: 100), styleMask: [.titled],
                                 backing: .buffered, defer: false)
            other.isReleasedWhenClosed = false
            other.makeKeyAndOrderFront(nil)
            defer { other.close() }
            live.window.makeFirstResponder(web)
            try #require(hasTheKeys(web, in: live.window))
            reader.follow("the-demo", in: vault.state.knowledgeBaseService)
            _ = try await NotePage.showing("Owned by", in: live.window)
            #expect(!hasTheKeys(web, in: live.window), "the keys are on \(holder(live.window))")
        }
    }

    /// Two notes over a half-typed comment: Tab, either way round, stops only on what shows.
    @Test(.enabled(if: WindowEvents.keyboardNavigationOn, "needs Keyboard navigation on"))
    func tabNeverReachesACoveredPage() async throws {
        let vault = try ReadingVault(); defer { vault.tearDown() }
        let reader = LabReader(base: ReadingVault.thread)
        let (live, box) = try await openDraft(vault, reader); defer { live.close() }
        reader.follow("regeneration-cost-notes", in: vault.state.knowledgeBaseService)
        let covered = try await NotePage.showing("Measured by", in: live.window)
        reader.follow("the-demo", in: vault.state.knowledgeBaseService)
        let top = try await NotePage.showing("Owned by", in: live.window)
        try await KeyWindowGate.run {
            live.window.makeKeyAndOrderFront(nil)
            for backwards in [false, true] {
                var stops: [String] = []
                var reachedTop = false
                var reachedCovered = false
                for _ in 0..<40 {
                    pressTab(backwards: backwards, in: live.window)
                    try await Task.sleep(for: .milliseconds(120))
                    stops.append(holder(live.window))
                    if hasTheKeys(top, in: live.window) { reachedTop = true }
                    if onACoveredPage(live.window) || hasTheKeys(covered, in: live.window) || hasTheKeys(box, in: live.window) {
                        reachedCovered = true
                        break
                    }
                }
                #expect(!reachedCovered, "Tab reached a covered page: \(stops)")
                #expect(reachedTop, "Tab never reached the note that shows: \(stops)")
            }
            #expect(box.string == "Half a thought")
        }
    }

    private func pressTab(backwards: Bool, in window: NSWindow) {
        let characters = backwards ? "\u{19}" : "\t"
        for type in [NSEvent.EventType.keyDown, .keyUp] {
            guard let event = NSEvent.keyEvent(
                with: type, location: .zero, modifierFlags: backwards ? .shift : [],
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
                characters: characters, charactersIgnoringModifiers: characters, isARepeat: false, keyCode: 48)
            else { continue }
            window.sendEvent(event)
        }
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
