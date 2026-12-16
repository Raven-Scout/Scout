import AppKit
import Combine
import os
import SwiftUI
import Testing
@testable import Scout

/// A run can add or remove a comment above the one being edited or deleted.
/// `scoutctl` reaches a comment by its place (`--index`), so Save or Delete
/// must never go out for whichever comment sits there now. Tagged tasks count
/// too: the tag finds the task, not the comment.
///
/// Every fixture is invented.
@MainActor
@Suite("Comments that move under an open editor", .serialized, .timeLimit(.minutes(5)))
struct CommentShiftTests {
    static let day = ActionItemsDay.date(fromStem: "2026-04-20")!
    private static let fileName = "action-items-2026-04-20.md"

    nonisolated static func dayText(tag: String?, _ comments: [String], done: Bool = false) -> String {
        let marker = tag.map { "[#\($0)] " } ?? ""
        return "# Action items\n\n## 🔴 Urgent\n\n- [\(done ? "x" : " ")] \(marker)**Draft the demo outline**\n"
            + comments.map { "  - \($0)\n" }.joined()
    }

    /// The day file, the page's reader and writer over it, and a runner that
    /// records what `scoutctl` would have been asked.
    @MainActor
    final class Fixture {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("comment-shift-\(UUID().uuidString)")
        let runner = RecordingRunner()
        let docs: ActionItemsDocumentService
        let writer: ActionItemsWriter
        /// This fixture's own: the app's would carry a draft into the next test.
        let drafts = CommentDraftStore()
        let opener = CardOpener()
        /// Every write the card asked for, and how it ended: says in a failure
        /// whether the click reached the writer and whether that refused it.
        private(set) var writes: [String] = []
        /// The card's height, which tells whether a row came or went.
        var cardHeight: CGFloat = 0
        private let tag: String?

        init(tag: String?, comments: [String], git: (any GitServiceProtocol)? = nil) async throws {
            self.tag = tag
            let dir = root.appendingPathComponent("action-items")
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            docs = ActionItemsDocumentService(directory: dir, fileEvents: NoopFS(), drafts: drafts)
            writer = ActionItemsWriter(
                scoutctl: URL(fileURLWithPath: "/usr/local/bin/scoutctl"),
                actionItemsDirectory: dir, scoutDirectory: root, runner: runner, gitService: git)
            try rewrite(comments)
            await docs.load(date: CommentShiftTests.day)
        }

        deinit { try? FileManager.default.removeItem(at: root) }

        /// A scheduled run rewrites the task's comments.
        func rewrite(_ comments: [String], done: Bool = false, newTag: String? = nil) throws {
            try CommentShiftTests.dayText(tag: newTag ?? tag, comments, done: done).write(to: dayFile, atomically: true, encoding: .utf8)
        }

        var dayFile: URL { root.appendingPathComponent("action-items/\(CommentShiftTests.fileName)") }

        var task: ActionTask? {
            guard case .loaded(let doc) = docs.state else { return nil }
            return doc.sections.first?.tasks.first
        }

        var board: [ActionBoardColumn] {
            guard case .loaded(let doc) = docs.state else { return [] }
            return ActionBoardColumn.board(from: doc.sections)
        }

        /// What `ActionItemsView.handleOp` does with a card's write.
        func write(_ op: WriteOp) async throws {
            let write = writes.count
            writes.append("\(op): under way")
            do {
                _ = try await writer.submit(op, displayedDate: CommentShiftTests.day, shownDigest: docs.shownDigest)
                writes[write] = "\(op): done"
                await docs.reparseCurrent()
            } catch {
                writes[write] = "\(op): \(error)"
                await docs.reparseCurrent()
                throw error
            }
        }
    }

    /// Opens or closes the card the way Return on it does.
    @MainActor
    final class CardOpener: ObservableObject {
        @Published private(set) var request: ActionItemsKeyboardContext.ToggleRequest?

        func toggle(_ task: ActionTask) { request = .init(id: task.id, serial: (request?.serial ?? 0) + 1) }
    }

    /// A commit that takes until `finish()`.
    final class SlowGit: GitServiceProtocol, @unchecked Sendable {
        private let gate = AsyncStream<Void>.makeStream()
        private let begun = OSAllocatedUnfairLock(initialState: false)

        func commitPaths(_ relPaths: [String], message: String) async throws {
            begun.withLock { $0 = true }
            for await _ in gate.stream {}
        }

        var hasStarted: Bool { begun.withLock { $0 } }
        func finish() { gate.continuation.finish() }
    }

    /// The card the List and the Board share, following the file as the page does.
    private struct CardProbe: View {
        let fixture: Fixture
        @ObservedObject var docs: ActionItemsDocumentService
        @ObservedObject var opener: CardOpener

        var body: some View {
            VStack(spacing: 0) {
                if let task = fixture.task {
                    TaskCardView(task: task, kind: .urgent, displayedDate: CommentShiftTests.day,
                                 scoutDirectory: fixture.root, startsExpanded: true, drafts: fixture.drafts,
                                 onOp: { op, _ in try await fixture.write(op) })
                        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { fixture.cardHeight = $0 }
                        // As the page's lists have it: another item, another card.
                        .id(task.id)
                }
                Spacer(minLength: 0)
            }
            .frame(width: 600, height: 500)
            .environment(\.actionItemsKeyboard, ActionItemsKeyboardContext(toggleRequest: opener.request))
            // The test host is never the active app, so its window never reads
            // as key, and hover controls show only in the key window.
            .environment(\.controlActiveState, .key)
        }
    }

    /// The Board's details panel over the same file, wired as
    /// `ActionItemsView` wires it.
    struct PanelProbe: View {
        let fixture: Fixture
        @ObservedObject var panel: BoardPanel

        var body: some View {
            VStack(spacing: 0) {
                if let item = panel.item {
                    BoardItemSheet(
                        item: item, displayedDate: CommentShiftTests.day, scoutDirectory: fixture.root, fields: .init(),
                        isSaving: panel.isSaving, isGone: panel.isGone, hasDraft: panel.hasDraft,
                        onDraft: { panel.hasDraft = $0 }, drafts: fixture.drafts, onClose: { panel.item = nil },
                        onOp: { op, _ in
                            try await panel.perform(op, from: item, board: { fixture.board }) {
                                try await fixture.write(op)
                            } report: { _ in }
                        })
                        .id(item.id)
                }
                Spacer(minLength: 0)
            }
            .frame(width: BoardItemSheet.width, height: 600)
            .environment(\.controlActiveState, .key)
        }
    }

    /// Comments on their own, with saves that end when the test says so.
    @MainActor
    private final class HeldSaves: ObservableObject {
        @Published var comments: [TaskComment]
        var height: CGFloat = 0
        private(set) var started = 0
        private var held: CheckedContinuation<Bool, Never>?

        init(_ comments: [TaskComment]) { self.comments = comments }

        func save() async -> Bool {
            started += 1
            return await withCheckedContinuation { held = $0 }
        }

        func finish(landed: Bool) {
            held?.resume(returning: landed)
            held = nil
        }
    }

    private struct ListProbe: View {
        @ObservedObject var saves: HeldSaves

        var body: some View {
            VStack(spacing: 0) {
                VStack(spacing: 0) {
                    // The trash puts the pencil where a card has it.
                    CommentListView(comments: saves.comments, onEdit: { _, _ in { await saves.save() } },
                                    onDelete: { _ in nil })
                }
                .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { saves.height = $0 }
                Spacer(minLength: 0)
            }
            .frame(width: 600, height: 300)
            .environment(\.controlActiveState, .key)
        }
    }

    // MARK: - Driving the card

    func open(_ fixture: Fixture) async throws -> NSWindow {
        try await open(CardProbe(fixture: fixture, docs: fixture.docs, opener: fixture.opener), size: CGSize(width: 600, height: 500))
    }

    func open<V: View>(_ view: V, size: CGSize) async throws -> NSWindow {
        let window = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = NSHostingView(rootView: view)
        window.makeKeyAndOrderFront(nil)
        try await settle(400)
        return window
    }

    /// Waits for scoutctl's `count`th call, for up to 5 s.
    func wait(forCall count: Int, of fixture: Fixture) async throws {
        for _ in 0..<100 where await fixture.runner.calls.count < count { try await settle(50) }
    }

    /// Waits for a landed save to close its editor. Up to 20 s: on a busy CI
    /// machine 5 s wasn't always enough.
    func editorCloses(in window: NSWindow) async throws -> Bool {
        try await WindowEvents.wait(upTo: 20_000) { editor(in: window) == nil }
    }

    /// For a check that nothing happened, which has no moment to wait for.
    func settle(_ ms: Int = 200) async throws { try await Task.sleep(for: .milliseconds(ms)) }

    /// Puts the pointer over the content, as far as the window can tell: a
    /// comment's pencil and trash show only under it.
    private func hover(x: CGFloat, top: CGFloat, in window: NSWindow) {
        guard let view = window.contentView else { return }
        for area in view.trackingAreas {
            guard let event = NSEvent.enterExitEvent(
                with: .mouseEntered, location: NSPoint(x: x, y: view.bounds.height - top), modifierFlags: [],
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
                eventNumber: 0, trackingNumber: Int(bitPattern: Unmanaged.passUnretained(area).toOpaque()),
                userData: nil) else { continue }
            view.mouseEntered(with: event)
        }
    }

    func editor(in window: NSWindow) -> NSTextView? {
        guard let view = window.firstResponder as? NSTextView, view.isEditable, !view.isFieldEditor else { return nil }
        return view
    }

    /// Where to click the first comment's pencil and trash in a
    /// `TaskCardView`, from the card's top right corner. They sit at the right
    /// end of the row right under the one-line title.
    ///
    /// Each takes clicks on a few points only. The first place is the middle of
    /// those on macOS 26, the second one works on macOS 15 and is at their edge
    /// on 26. The pencil's stay clear of the trash, which starts at 36.
    private static let pencil = [CGPoint(x: 47.5, y: 62), CGPoint(x: 45, y: 60)]
    private static let trash = [CGPoint(x: 33, y: 62), CGPoint(x: 30, y: 60)]

    /// Opens the first comment's editor and types one character into it.
    /// Returns the text then.
    func edit(card corner: CGPoint = CGPoint(x: 600, y: 0), in window: NSWindow) async throws -> String {
        let spots = Self.pencil.map { CGRect(x: corner.x - $0.x, y: corner.y + $0.y, width: 0, height: 0) }
        hover(x: spots[0].minX, top: spots[0].minY, in: window)
        try await settle()
        try #require(try await WindowEvents.openEditor(from: spots[0], spots[1], in: window),
                     "the click didn't reach the comment's pencil")
        let before = try #require(editor(in: window)?.string)
        WindowEvents.type("!", in: window)
        try #require(try await WindowEvents.wait { editor(in: window)?.string != before }, "nothing was typed")
        return try #require(editor(in: window)?.string)
    }

    /// Opens the first comment's delete question.
    private func askToDelete(in window: NSWindow) async throws {
        let spots = Self.trash.map { CGPoint(x: 600 - $0.x, y: $0.y) }
        hover(x: spots[0].x, top: spots[0].y, in: window)
        try await settle()
        for attempt in 0..<5 where window.attachedSheet == nil {
            let at = spots[attempt % spots.count]
            WindowEvents.click(atTop: at.y, x: at.x, in: window)
            try await WindowEvents.wait(upTo: 2000) { window.attachedSheet != nil }
        }
        try #require(window.attachedSheet != nil, "the click didn't reach the comment's trash")
    }

    /// Presses ⌘↵ until an enabled Save takes it: Save turns on a moment
    /// after the text is in the editor.
    func save(in window: NSWindow) async throws {
        try #require(try await WindowEvents.wait { WindowEvents.commit(in: window) }, "⌘↵ reached no Save")
    }

    /// The editor's frame in the window.
    private func place(in window: NSWindow) -> CGRect? {
        editor(in: window).map { $0.convert($0.bounds, to: nil) }
    }

    // MARK: - After the page reloaded

    @Test("an open editor never saves over a comment that moved into its place", arguments: ["QZX7", nil])
    func saveAfterAReload(tag: String?) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: tag, comments: ["alex: first"])
            let window = try await open(fixture)
            defer { window.close() }
            let typed = try await edit(in: window)
            let place = place(in: window)

            try fixture.rewrite(["scout: added by a run", "alex: first"])
            await fixture.docs.reparseCurrent()
            #expect(try await WindowEvents.wait { self.place(in: window) != place }, "the new comment never showed")
            #expect(editor(in: window)?.string == typed, "the reload dropped the typed text")
            fixture.runner.onCall = { [url = fixture.dayFile] _ in
                try? Self.dayText(tag: tag, ["scout: added by a run", "alex: \(typed)"])
                    .write(to: url, atomically: true, encoding: .utf8)
            }
            try await save(in: window)
            let closed = try await editorCloses(in: window)

            #expect(await fixture.runner.calls.count == 1)
            let call = try #require(await fixture.runner.calls.first, "Save sent nothing: \(fixture.writes)")
            let index = try #require(call.arguments.firstIndex(of: "--index"))
            #expect(call.arguments[index + 1] == "2", "Save went to the run's comment")
            #expect(call.arguments.last == typed)
            #expect(fixture.task?.comments.map(\.text) == ["added by a run", typed])
            #expect(closed, "the saved comment's editor stayed open: \(fixture.writes)")
        }
    }

    @Test("in the Board's details panel, Save reaches the comment that was opened", arguments: ["QZX7", nil])
    func saveInTheBoardsPanel(tag: String?) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: tag, comments: ["alex: first"])
            let panel = BoardPanel()
            let task = try #require(fixture.task)
            panel.item = try #require(OpenBoardItem(taskID: task.id, in: fixture.board), "the Board doesn't hold the task")
            let window = try await open(PanelProbe(fixture: fixture, panel: panel),
                                        size: CGSize(width: BoardItemSheet.width, height: 600))
            defer { window.close() }
            // The card starts 56 points down, under the panel's own title row.
            // Its title is 7 points less tall than in the List: it doesn't fold.
            let typed = try await edit(card: CGPoint(x: BoardItemSheet.width - 20, y: 49), in: window)
            #expect(try await WindowEvents.wait { panel.hasDraft })
            let place = place(in: window)

            try fixture.rewrite(["scout: added by a run", "alex: first"])
            await fixture.docs.reparseCurrent()
            panel.follow(in: fixture.board)
            #expect(!panel.isGone)
            #expect(try await WindowEvents.wait { self.place(in: window) != place }, "the new comment never showed")
            #expect(editor(in: window)?.string == typed, "the reload dropped the typed text")
            fixture.runner.onCall = { [url = fixture.dayFile] _ in
                try? Self.dayText(tag: tag, ["scout: added by a run", "alex: \(typed)"])
                    .write(to: url, atomically: true, encoding: .utf8)
            }
            try await save(in: window)
            #expect(try await editorCloses(in: window), "the saved comment's editor stayed open: \(fixture.writes)")

            #expect(await fixture.runner.calls.count == 1)
            let call = try #require(await fixture.runner.calls.first, "Save sent nothing: \(fixture.writes)")
            let index = try #require(call.arguments.firstIndex(of: "--index"))
            #expect(call.arguments[index + 1] == "2", "Save went to the run's comment")
            #expect(panel.item?.task.comments.map(\.text) == ["added by a run", typed])
            #expect(try await WindowEvents.wait { !panel.hasDraft && !panel.isSaving })
        }
    }

    @Test("a comment that was removed or reworded keeps its editor and the typed text, and saves nothing",
          arguments: ["QZX7", nil], [[], ["alex: first, reworded"]])
    func theCommentIsGone(tag: String?, after: [String]) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: tag, comments: ["alex: first"])
            let window = try await open(fixture)
            defer { window.close() }
            let typed = try await edit(in: window)

            try fixture.rewrite(after)
            await fixture.docs.reparseCurrent()
            try await settle()
            #expect(!WindowEvents.commit(in: window), "Save is still on")
            try await settle(400)
            #expect(await fixture.runner.calls.isEmpty)
            #expect(editor(in: window)?.string == typed, "the typed text is gone")
        }
    }

    @Test("a delete never takes a comment that moved into its place", arguments: ["QZX7", nil])
    func deleteAfterAReload(tag: String?) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: tag, comments: ["alex: first"])
            let window = try await open(fixture)
            defer { window.close() }
            try await askToDelete(in: window)

            try fixture.rewrite(["scout: added by a run", "alex: first"])
            await fixture.docs.reparseCurrent()
            try await settle()
            let sheet = try #require(window.attachedSheet, "the question closed")
            let delete = try #require(Self.button("Delete", in: sheet.contentView))
            delete.performClick(nil)
            try await wait(forCall: 1, of: fixture)

            #expect(await fixture.runner.calls.count == 1)
            let call = try #require(await fixture.runner.calls.first, "Delete sent nothing: \(fixture.writes)")
            let index = try #require(call.arguments.firstIndex(of: "--index"))
            #expect(call.arguments[index + 1] == "2", "Delete took the run's comment")
        }
    }

    @Test("the delete question takes nothing when its comment is gone",
          arguments: ["QZX7", nil], [[], ["sam: second"]])
    func deleteAfterTheCommentIsGone(tag: String?, after: [String]) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: tag, comments: ["alex: first"])
            let window = try await open(fixture)
            defer { window.close() }
            try await askToDelete(in: window)

            try fixture.rewrite(after)
            await fixture.docs.reparseCurrent()
            try await settle()
            // The question stays until it is answered: its row going away under
            // it closed the sheet during layout, and that crashed AppKit.
            let sheet = try #require(window.attachedSheet, "the question closed with its row")
            try #require(Self.button("Delete", in: sheet.contentView)).performClick(nil)
            #expect(try await WindowEvents.wait { window.attachedSheet == nil })
            try await settle(400)
            #expect(await fixture.runner.calls.isEmpty)
        }
    }

    // MARK: - While a save runs

    @Test("a failed save keeps the editor and the text, and the next one can land")
    func aFailedSaveKeepsTheText() async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: "QZX7", comments: ["alex: first"])
            fixture.runner.scripted = [ProcessResult(exitCode: 1, stdout: Data(), stderr: Data("no".utf8))]
            let window = try await open(fixture)
            defer { window.close() }
            let typed = try await edit(in: window)

            try await save(in: window)
            try await wait(forCall: 1, of: fixture)
            try #require(await fixture.runner.calls.count == 1, "Save sent nothing: \(fixture.writes)")
            try await settle()
            #expect(editor(in: window)?.string == typed, "the failed save took the text")

            try await save(in: window)
            try await wait(forCall: 2, of: fixture)
            #expect(await fixture.runner.calls.count == 2, "\(fixture.writes)")
        }
    }

    @Test("Cancel during a save that then fails leaves no row behind")
    func cancelDuringAFailingSave() async throws {
        try await KeyWindowGate.run {
            let saves = HeldSaves([TaskComment(author: "alex", timestamp: "", text: "first", engineIndex: 1)])
            defer { saves.finish(landed: false) }
            let window = try await open(ListProbe(saves: saves), size: CGSize(width: 600, height: 300))
            defer { window.close() }
            // Only the list's own padding is around the row.
            _ = try await edit(card: CGPoint(x: 614, y: -42), in: window)
            try await save(in: window)
            try #require(try await WindowEvents.wait { saves.started == 1 }, "Save did nothing")

            // Cancel is left of Save, which is off now: a click there does nothing.
            for x in stride(from: CGFloat(580), to: 380, by: -15) where editor(in: window) != nil {
                WindowEvents.click(atTop: saves.height - 22, x: x, in: window)
                try await settle(150)
            }
            try #require(editor(in: window) == nil, "no click reached Cancel")
            saves.finish(landed: false)
            try await settle()

            saves.comments = []
            #expect(try await WindowEvents.wait { saves.height == 0 }, "the comment's row stayed on screen")
        }
    }

    @Test("a reload while the save is still being committed leaves the editor in its place")
    func aReloadDuringTheCommit() async throws {
        try await KeyWindowGate.run {
            let git = SlowGit()
            defer { git.finish() }
            let fixture = try await Fixture(tag: "QZX7", comments: ["alex: first", "sam: second"], git: git)
            let window = try await open(fixture)
            defer { window.close() }
            let typed = try await edit(in: window)
            let place = place(in: window)
            let height = fixture.cardHeight
            fixture.runner.onCall = { [url = fixture.dayFile] _ in
                try? Self.dayText(tag: "QZX7", ["alex: \(typed)", "sam: second"])
                    .write(to: url, atomically: true, encoding: .utf8)
            }

            try await save(in: window)
            try #require(try await WindowEvents.wait { git.hasStarted }, "nothing was committed: \(fixture.writes)")
            await fixture.docs.reparseCurrent()
            try await settle()
            #expect(fixture.task?.comments.map(\.text) == [typed, "second"])
            #expect(editor(in: window) != nil, "the editor closed before the save was done")
            #expect(self.place(in: window) == place, "the editor moved")
            #expect(fixture.cardHeight == height, "the old comment got a row of its own")

            git.finish()
            #expect(try await editorCloses(in: window), "the saved comment's editor stayed open: \(fixture.writes)")
        }
    }

    private static func button(_ title: String, in view: NSView?) -> NSButton? {
        guard let view else { return nil }
        if let button = view as? NSButton, button.title == title { return button }
        return view.subviews.lazy.compactMap { self.button(title, in: $0) }.first
    }

    // MARK: - Before the page noticed

    @Test("a comment that moved in the file is refused before scoutctl runs", arguments: ["QZX7", nil])
    func movedOnDiskOnly(tag: String?) async throws {
        let fixture = try await Fixture(tag: tag, comments: ["alex: first", "sam: second"])
        let task = try #require(fixture.task)
        let selector = try #require(task.commentSelector(at: 1))
        try fixture.rewrite(["scout: added by a run", "alex: first", "sam: second"])

        let ops: [WriteOp] = [
            .editComment(subject: task.matchableSubject, shortPrefix: tag, selector: selector, newText: "mine"),
            .deleteComment(subject: task.matchableSubject, shortPrefix: tag, selector: selector),
        ]
        for op in ops {
            await #expect(throws: ActionItemsWriterError.stale(file: Self.fileName)) {
                try await fixture.writer.submit(op, displayedDate: Self.day, shownDigest: fixture.docs.shownDigest)
            }
        }
        #expect(await fixture.runner.calls.isEmpty)
    }

    @Test("a change that leaves the comment in its place doesn't refuse a tagged item's write")
    func anotherLineChanged() async throws {
        let fixture = try await Fixture(tag: "QZX7", comments: ["alex: first"])
        let selector = try #require(fixture.task?.commentSelector(at: 1))
        try fixture.rewrite(["alex: first", "scout: added by a run"])
        try await fixture.writer.submit(
            .editComment(subject: "x", shortPrefix: "QZX7", selector: selector, newText: "mine"),
            displayedDate: Self.day, shownDigest: fixture.docs.shownDigest)
        #expect(await fixture.runner.calls.count == 1)
    }

    /// scoutctl still finds a `- [#TAG]` bullet without a checkbox; the app
    /// doesn't, so it can't tell which comment is at the index.
    @Test("a task the app can't find is refused", arguments: [
        "- [ ] [#WVB2] **Another item**\n  - sam: other\n",
        "- [#QZX7] **Draft the demo outline**\n  - scout: added by a run\n  - alex: first\n",
    ])
    func theTaskIsGone(now: String) async throws {
        let fixture = try await Fixture(tag: "QZX7", comments: ["alex: first"])
        let selector = try #require(fixture.task?.commentSelector(at: 1))
        try "# Action items\n\n## 🔴 Urgent\n\n\(now)".write(to: fixture.dayFile, atomically: true, encoding: .utf8)
        await #expect(throws: ActionItemsWriterError.stale(file: Self.fileName)) {
            try await fixture.writer.submit(
                .deleteComment(subject: "x", shortPrefix: "QZX7", selector: selector),
                displayedDate: Self.day, shownDigest: fixture.docs.shownDigest)
        }
        #expect(await fixture.runner.calls.isEmpty)
    }

    /// Every comment the page offers an edit for, in the places it finds
    /// tasks: a child, a done item, a closed block, a twin without a tag.
    @Test func anUnchangedFileIsNeverRefused() async throws {
        let fixture = try await Fixture(tag: nil, comments: [])
        try """
        # Action items

        ## 🔴 Urgent

        - [ ] [#QZX7] **Draft the demo outline** — with a body
          - block: 2026-04-20 10:00-10:45 (event: abc123)
          - alex: first
          - scout: second
          - [ ] [#WVB2] A child
            - sam: on the child
        - [ ] 🔴 **Call the venue** _(today)_
          - priya: no tag here
        - [ ] 🔴 **Call the venue** _(tomorrow)_
          - priya: nor here

        ## ✅ Done

        - [x] ~~**Send the note**~~
          - alex: sent

        ## 👀 Watching

        <details><summary>Parked</summary>

        - [ ] **Parked item**
          - sam: later

        </details>
        """.write(to: fixture.dayFile, atomically: true, encoding: .utf8)
        await fixture.docs.reparseCurrent()
        guard case .loaded(let day) = fixture.docs.state else { return #expect(Bool(false), "not loaded") }

        var sent = 0
        for task in day.sections.flatMap(ActionItemsPage.allTasks) {
            for index in task.comments.indices {
                guard let selector = task.commentSelector(at: index + 1) else { continue }
                try await fixture.writer.submit(
                    .editComment(subject: task.matchableSubject, shortPrefix: task.shortPrefix,
                                 selector: selector, newText: "mine"),
                    displayedDate: Self.day, shownDigest: fixture.docs.shownDigest)
                sent += 1
            }
        }
        #expect(sent >= 6, "the day offers fewer edits than it was written to")
        #expect(await fixture.runner.calls.count == sent)
    }

    @Test("a file that changes during the check is checked again", arguments: ["QZX7", nil])
    func aChangeDuringTheCheck(tag: String?) async throws {
        let fixture = try await Fixture(tag: tag, comments: ["alex: first"])
        let task = try #require(fixture.task)
        let op = WriteOp.deleteComment(subject: task.matchableSubject, shortPrefix: tag,
                                       selector: try #require(task.commentSelector(at: 1)))
        let shown = FileSnapshot.text(fixture.dayFile, Self.dayText(tag: tag, ["alex: first"]))
        let below = FileSnapshot.text(fixture.dayFile, Self.dayText(tag: tag, ["alex: first", "sam: second"]))
        let above = FileSnapshot.text(fixture.dayFile, Self.dayText(tag: tag, ["sam: second", "alex: first"]))
        /// What the writer gets when the file reads like `reads`, one by one.
        func baseline(_ reads: [FileSnapshot]) async throws -> FileSnapshot? {
            var left = reads
            return try await ActionItemsWriter.baseline(for: op, of: fixture.dayFile, shownDigest: nil) {
                left.count > 1 ? left.removeFirst() : left.first
            }
        }
        let stale = ActionItemsWriterError.stale(file: Self.fileName)

        #expect(try await baseline([shown]) == shown)
        #expect(try await baseline([shown, below]) == below, "undo needs the bytes that were checked last")
        await #expect(throws: stale) { try await baseline([shown, above]) }
        await #expect(throws: stale) { try await baseline([shown, below, shown, below, shown]) }

        // A file that can't be read, or is gone, can't be checked.
        let gone = FileSnapshot.text(fixture.dayFile, nil)
        await #expect(throws: stale) { try await baseline([]) }
        await #expect(throws: stale) { try await baseline([gone]) }
        await #expect(throws: stale) { try await baseline([shown, gone]) }
        let done = WriteOp.markDone(subject: task.matchableSubject, shortPrefix: tag)
        #expect(try await ActionItemsWriter.baseline(
            for: done, of: fixture.dayFile, shownDigest: nil, read: { nil }) == nil, "scoutctl reports it")
    }

    // MARK: - Rows

    @Test func aRowIsItsCommentNotItsPlace() {
        func comment(_ text: String, at index: Int?) -> TaskComment {
            TaskComment(author: "alex", timestamp: "", text: text, engineIndex: index)
        }
        let before = CommentListView.rows(for: [comment("a", at: 1), comment("ok", at: 2), comment("ok", at: 3)])
        #expect(before.map(\.index) == [1, 2, 3])
        #expect(Set(before.map(\.id)).count == 3, "two comments that read the same are two rows")

        // A run put one above and took "a" out, whose editor is open.
        let first = CommentListView.Editor(row: before[0], above: nil, offset: 0, copies: 1)
        let second = CommentListView.Editor(row: before[1], above: before[0].id, offset: 1, copies: 2)
        let after = CommentListView.rows(
            for: [comment("new", at: 1), comment("ok", at: 2), comment("ok", at: 3)], editors: [first, second])
        #expect(after.map(\.comment.text) == ["a", "new", "ok", "ok"])
        #expect(after.map(\.index) == [nil, 1, 2, 3])
        #expect([after[0], after[2], after[3]].map(\.id) == before.map(\.id))

        // Still there, but scoutctl can't reach it any more.
        #expect(CommentListView.rows(for: [comment("a", at: nil)], editors: [first]).map(\.index) == [nil])
    }

    @Test func aGoneCommentsEditorStaysWhereItWas() {
        func comment(_ text: String, at index: Int) -> TaskComment {
            TaskComment(author: "alex", timestamp: "", text: text, engineIndex: index)
        }
        let before = CommentListView.rows(for: [comment("a", at: 1), comment("b", at: 2), comment("c", at: 3)])
        var editor = CommentListView.Editor(row: before[1], above: before[0].id, offset: 1, copies: 1)

        // Under the comment it was under, also when a run put one on top.
        #expect(CommentListView.rows(
            for: [comment("new", at: 1), comment("a", at: 2), comment("c", at: 3)], editors: [editor]
        ).map(\.comment.text) == ["new", "a", "b", "c"])
        // Reworded by someone else: both show, and there is nothing to save to.
        let reworded = [comment("a", at: 1), comment("b2", at: 2), comment("c", at: 3)]
        #expect(CommentListView.rows(for: reworded, editors: [editor]).map(\.index) == [1, nil, 2, 3])
        // Reworded by this editor's own save: one row, the editor's.
        editor.saving = "b2"
        let saved = CommentListView.rows(for: reworded, editors: [editor])
        #expect(saved.map(\.comment.text) == ["a", "b2", "c"])
        #expect(saved[1].id == before[1].id)
    }

    /// Nothing says which of them a run took out, so none is written to.
    @Test func aCopyThatIsLeftIsNotTheEditors() {
        func comment(_ text: String, at index: Int) -> TaskComment {
            TaskComment(author: "alex", timestamp: "", text: text, engineIndex: index)
        }
        let all = [comment("ok", at: 1), comment("mid", at: 2), comment("ok", at: 3)]
        let before = CommentListView.rows(for: all)
        var top = CommentListView.Editor(row: before[0], above: nil, offset: 0, copies: 2)
        let bottom = CommentListView.Editor(row: before[2], above: before[1].id, offset: 2, copies: 2)
        func index(of editor: CommentListView.Editor, in comments: [TaskComment]) -> Int? {
            CommentListView.rows(for: comments, editors: [editor]).first { $0.id == editor.row.id }?.index
        }
        #expect(index(of: top, in: all) == 1)
        #expect(index(of: bottom, in: all) == 3)

        for left in [[comment("ok", at: 1), comment("mid", at: 2)], [comment("mid", at: 1), comment("ok", at: 2)]] {
            #expect(index(of: top, in: left) == nil)
            #expect(index(of: bottom, in: left) == nil)
            let both = CommentListView.rows(for: left, editors: [top, bottom])
            #expect(Set(both.map(\.id)).count == both.count, "two rows with one name")
            #expect(both.filter { $0.comment.text == "ok" }.allSatisfy { $0.index == nil })
        }
        // One more of them says as little.
        #expect(index(of: top, in: [comment("ok", at: 1)] + [comment("ok", at: 2), comment("mid", at: 3), comment("ok", at: 4)]) == nil)

        // The top one's own save: its editor stays, and the other is as it was.
        top.saving = "ok then"
        let saved = CommentListView.rows(
            for: [comment("ok then", at: 1), comment("mid", at: 2), comment("ok", at: 3)], editors: [top])
        #expect(saved.map(\.comment.text) == ["ok then", "mid", "ok"])
        #expect(saved.map(\.index) == [1, 2, 3])
        #expect(saved[0].id == before[0].id)
        #expect(Set(saved.map(\.id)).count == 3)
    }
}
