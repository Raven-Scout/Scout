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

        init(tag: String?, comments: [String]) async throws {
            self.tag = tag
            let dir = root.appendingPathComponent("action-items")
            try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            docs = ActionItemsDocumentService(directory: dir, fileEvents: NoopFS())
            writer = ActionItemsWriter(
                scoutctl: URL(fileURLWithPath: "/usr/local/bin/scoutctl"),
                actionItemsDirectory: dir, scoutDirectory: root, runner: runner, gitService: nil)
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
            for _ in 0..<30 where editor(in: window) != nil { try await settle(100) }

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
            for _ in 0..<30 where await fixture.runner.calls.isEmpty { try await settle(100) }

            #expect(await fixture.runner.calls.count == 1)
            let call = try #require(await fixture.runner.calls.first, "Delete sent nothing")
            let index = try #require(call.arguments.firstIndex(of: "--index"))
            #expect(call.arguments[index + 1] == "2", "Delete took the run's comment")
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

    @Test("a task that left the file is scoutctl's to report")
    func theTaskIsGone() async throws {
        let fixture = try await Fixture(tag: "QZX7", comments: ["alex: first"])
        let selector = try #require(fixture.task?.commentSelector(at: 1))
        try Self.dayText(tag: "WVB2", ["sam: other"]).write(to: fixture.dayFile, atomically: true, encoding: .utf8)
        try await fixture.writer.submit(
            .deleteComment(subject: "x", shortPrefix: "QZX7", selector: selector),
            displayedDate: Self.day, shownDigest: fixture.docs.shownDigest)
        #expect(await fixture.runner.calls.count == 1)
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
        let after = CommentListView.rows(
            for: [comment("new", at: 1), comment("ok", at: 2), comment("ok", at: 3)], editing: [before[0], before[1]])
        #expect(after.map(\.comment.text) == ["new", "ok", "ok", "a"])
        #expect(after.map(\.index) == [1, 2, 3, nil])
        #expect(after[1...].map(\.id) == [before[1].id, before[2].id, before[0].id])

        // Still there, but scoutctl can't reach it any more.
        #expect(CommentListView.rows(for: [comment("a", at: nil)], editing: [before[0]]).map(\.index) == [nil])
    }
}
