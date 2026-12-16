import AppKit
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
@Suite("Comments that move under an open editor", .serialized)
struct CommentShiftTests {
    private static let day = ActionItemsDay.date(fromStem: "2026-04-20")!
    private static let fileName = "action-items-2026-04-20.md"

    nonisolated private static func dayText(tag: String?, _ comments: [String]) -> String {
        let marker = tag.map { "[#\($0)] " } ?? ""
        return "# Action items\n\n## 🔥 Urgent\n\n- [ ] \(marker)**Draft the demo outline**\n"
            + comments.map { "  - \($0)\n" }.joined()
    }

    /// The day file, the page's reader and writer over it, and a runner that
    /// records what `scoutctl` would have been asked.
    @MainActor
    private final class Fixture {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("comment-shift-\(UUID().uuidString)")
        let runner = RecordingRunner()
        let docs: ActionItemsDocumentService
        let writer: ActionItemsWriter
        private let tag: String?

        init(tag: String?, comments: [String], git: (any GitServiceProtocol)? = nil) async throws {
            self.tag = tag
            let dir = root.appendingPathComponent("action-items")
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            docs = ActionItemsDocumentService(directory: dir, fileEvents: NoopFS())
            writer = ActionItemsWriter(
                scoutctl: URL(fileURLWithPath: "/usr/local/bin/scoutctl"),
                actionItemsDirectory: dir, scoutDirectory: root, runner: runner, gitService: git)
            try rewrite(comments)
            await docs.load(date: CommentShiftTests.day)
        }

        deinit { try? FileManager.default.removeItem(at: root) }

        /// A scheduled run rewrites the task's comments.
        func rewrite(_ comments: [String]) throws {
            try CommentShiftTests.dayText(tag: tag, comments).write(to: dayFile, atomically: true, encoding: .utf8)
        }

        var dayFile: URL { root.appendingPathComponent("action-items/\(CommentShiftTests.fileName)") }

        var task: ActionTask? {
            guard case .loaded(let doc) = docs.state else { return nil }
            return doc.sections.first?.tasks.first
        }

        /// What `ActionItemsView.handleOp` does with a card's write.
        func write(_ op: WriteOp) async throws {
            do {
                _ = try await writer.submit(op, displayedDate: CommentShiftTests.day, shownDigest: docs.shownDigest)
                await docs.reparseCurrent()
            } catch {
                await docs.reparseCurrent()
                throw error
            }
        }
    }

    /// A commit that takes until `finish()`.
    private final class SlowGit: GitServiceProtocol, @unchecked Sendable {
        private let gate = AsyncStream<Void>.makeStream()
        private let begun = AsyncStream<Void>.makeStream()

        func commitPaths(_ relPaths: [String], message: String) async throws {
            begun.continuation.finish()
            for await _ in gate.stream {}
        }

        func started() async { for await _ in begun.stream {} }
        func finish() { gate.continuation.finish() }
    }

    /// The card the List and the Board share, following the file as the page does.
    private struct CardProbe: View {
        let fixture: Fixture
        @ObservedObject var docs: ActionItemsDocumentService

        var body: some View {
            VStack(spacing: 0) {
                if let task = fixture.task {
                    TaskCardView(task: task, kind: .urgent, displayedDate: CommentShiftTests.day,
                                 scoutDirectory: fixture.root, startsExpanded: true,
                                 onOp: { op, _ in try await fixture.write(op) })
                }
                Spacer(minLength: 0)
            }
            .frame(width: 600, height: 500)
            // The test host is never the active app, so its window never reads
            // as key, and hover controls show only in the key window.
            .environment(\.controlActiveState, .key)
        }
    }

    // MARK: - Driving the card

    private func open(_ fixture: Fixture) async throws -> NSWindow {
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 600, height: 500),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = NSHostingView(rootView: CardProbe(fixture: fixture, docs: fixture.docs))
        window.makeKeyAndOrderFront(nil)
        try await settle(400)
        return window
    }

    /// Waits until `condition` holds, for up to 5 s.
    private func wait(until condition: () async -> Bool) async throws {
        for _ in 0..<100 {
            if await condition() { return }
            try await settle(50)
        }
    }

    private func settle(_ ms: Int = 200) async throws { try await Task.sleep(for: .milliseconds(ms)) }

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

    private func editor(in window: NSWindow) -> NSTextView? {
        guard let view = window.firstResponder as? NSTextView, view.isEditable, !view.isFieldEditor else { return nil }
        return view
    }

    /// Clicks the first comment's button at `x`. Its row starts right under
    /// the card's one-line title.
    private func clickFirstRow(x: CGFloat, in window: NSWindow, until hit: () -> Bool) async throws {
        let top: CGFloat = 60
        hover(x: x, top: top, in: window)
        try await settle()
        WindowEvents.click(atTop: top, x: x, in: window)
        for _ in 0..<20 where !hit() { try await settle(100) }
        try #require(hit(), "the click didn't reach the comment's button")
    }


    private static let pencilX: CGFloat = 555
    private static let trashX: CGFloat = 570

    // MARK: - After the page reloaded

    @Test("an open editor never saves over a comment that moved into its place", arguments: ["QZX7", nil])
    func saveAfterAReload(tag: String?) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: tag, comments: ["alex: first"])
            let window = try await open(fixture)
            defer { window.close() }
            try await clickFirstRow(x: Self.pencilX, in: window) { editor(in: window)?.string == "first" }
            WindowEvents.type("!", in: window)
            try await settle()
            let typed = try #require(editor(in: window)?.string)
            try #require(typed != "first")

            try fixture.rewrite(["scout: added by a run", "alex: first"])
            await fixture.docs.reparseCurrent()
            try await settle()
            #expect(editor(in: window)?.string == typed, "the reload dropped the typed text")
            fixture.runner.onCall = { [url = fixture.dayFile] _ in
                try? Self.dayText(tag: tag, ["scout: added by a run", "alex: \(typed)"])
                    .write(to: url, atomically: true, encoding: .utf8)
            }
            #expect(WindowEvents.commit(in: window), "⌘↵ reached no Save")
            try await wait { editor(in: window) == nil }

            #expect(await fixture.runner.calls.count == 1)
            let call = try #require(await fixture.runner.calls.first, "Save sent nothing")
            let index = try #require(call.arguments.firstIndex(of: "--index"))
            #expect(call.arguments[index + 1] == "2", "Save went to the run's comment")
            #expect(call.arguments.last == typed)
            #expect(fixture.task?.comments.map(\.text) == ["added by a run", typed])
            #expect(editor(in: window) == nil, "the saved comment's editor stayed open")
        }
    }

    @Test("a comment that was removed or reworded keeps its editor and the typed text, and saves nothing",
          arguments: ["QZX7", nil], [[], ["alex: first, reworded"]])
    func theCommentIsGone(tag: String?, after: [String]) async throws {
        try await KeyWindowGate.run {
            let fixture = try await Fixture(tag: tag, comments: ["alex: first"])
            let window = try await open(fixture)
            defer { window.close() }
            try await clickFirstRow(x: Self.pencilX, in: window) { editor(in: window)?.string == "first" }
            WindowEvents.type("!", in: window)
            try await settle()
            let typed = try #require(editor(in: window)?.string)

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
            try await clickFirstRow(x: Self.trashX, in: window) { window.attachedSheet != nil }

            try fixture.rewrite(["scout: added by a run", "alex: first"])
            await fixture.docs.reparseCurrent()
            try await settle()
            let sheet = try #require(window.attachedSheet, "the question closed")
            let delete = try #require(Self.button("Delete", in: sheet.contentView))
            delete.performClick(nil)
            try await wait { await !fixture.runner.calls.isEmpty }

            #expect(await fixture.runner.calls.count == 1)
            let call = try #require(await fixture.runner.calls.first, "Delete sent nothing")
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
            try await clickFirstRow(x: Self.trashX, in: window) { window.attachedSheet != nil }

            try fixture.rewrite(after)
            await fixture.docs.reparseCurrent()
            try await settle()
            // The question goes with its row. One still up has nothing to delete.
            Self.button("Delete", in: window.attachedSheet?.contentView)?.performClick(nil)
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
            try await clickFirstRow(x: Self.pencilX, in: window) { editor(in: window)?.string == "first" }
            WindowEvents.type("!", in: window)
            try await settle()
            let typed = try #require(editor(in: window)?.string)

            #expect(WindowEvents.commit(in: window))
            try await wait { await fixture.runner.calls.count == 1 }
            try await settle()
            #expect(editor(in: window)?.string == typed, "the failed save took the text")

            #expect(WindowEvents.commit(in: window), "Save stayed off after the failure")
            try await wait { await fixture.runner.calls.count == 2 }
            #expect(await fixture.runner.calls.count == 2)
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
            try await clickFirstRow(x: Self.pencilX, in: window) { editor(in: window)?.string == "first" }
            WindowEvents.type("!", in: window)
            try await settle()
            let open = try #require(editor(in: window))
            let (typed, place) = (open.string, open.convert(open.bounds, to: nil))
            fixture.runner.onCall = { [url = fixture.dayFile] _ in
                try? Self.dayText(tag: "QZX7", ["alex: \(typed)", "sam: second"])
                    .write(to: url, atomically: true, encoding: .utf8)
            }

            #expect(WindowEvents.commit(in: window))
            await git.started()
            await fixture.docs.reparseCurrent()
            try await settle()
            #expect(fixture.task?.comments.map(\.text) == [typed, "second"])
            let during = try #require(editor(in: window), "the editor closed before the save was done")
            #expect(during.convert(during.bounds, to: nil) == place, "the editor moved")

            git.finish()
            try await wait { editor(in: window) == nil }
            #expect(editor(in: window) == nil)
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
        try "# Action items\n\n## 🔥 Urgent\n\n\(now)".write(to: fixture.dayFile, atomically: true, encoding: .utf8)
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

        ## 🔥 Urgent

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
        let first = CommentListView.Editor(row: before[0], above: nil, offset: 0)
        let second = CommentListView.Editor(row: before[1], above: before[0].id, offset: 1)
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
        var editor = CommentListView.Editor(row: before[1], above: before[0].id, offset: 1)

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

    @Test func aCopyThatIsLeftKeepsTheEditor() {
        func ok(_ index: Int) -> TaskComment { TaskComment(author: "alex", timestamp: "", text: "ok", engineIndex: index) }
        let before = CommentListView.rows(for: [ok(1), ok(2)])
        let editors = [
            CommentListView.Editor(row: before[1], above: before[0].id, offset: 1),
            CommentListView.Editor(row: before[0], above: nil, offset: 0),
        ]
        let left = CommentListView.rows(for: [ok(1)], editors: [editors[0]])
        #expect(left.map(\.id) == [before[1].id])
        #expect(left.map(\.index) == [1])
        // Both are being edited: the one left can't belong to both.
        #expect(CommentListView.rows(for: [ok(1)], editors: editors).map(\.index) == [1, nil])
    }
}
