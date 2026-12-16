import AppKit
import SwiftUI
import Testing
@testable import Scout

/// A write that returns only when the test says so.
@MainActor
private final class HeldWrite {
    private var continuation: CheckedContinuation<Void, Error>?
    private(set) var started = false

    func run() async throws {
        try await withCheckedThrowingContinuation {
            continuation = $0
            started = true
        }
    }

    func waitUntilStarted() async {
        while !started { await Task.yield() }
    }

    func finish(_ error: Error? = nil) {
        if let error { continuation?.resume(throwing: error) } else { continuation?.resume() }
        continuation = nil
    }
}

private struct Refused: Error {}

@MainActor
@Suite("The Board's details panel during a write")
struct BoardPanelTests {
    private typealias F = BoardFixture

    private let first = F.task("Reply to Priya", tag: "IOTA")
    private let second = F.task("Draft the rollout note", tag: "NTX")
    private let done = WriteOp.markDone(subject: "Reply to Priya", shortPrefix: "IOTA")
    private let comment = WriteOp.addComment(subject: "Reply to Priya", shortPrefix: "IOTA", text: "t", author: "alex")

    private var columns: [ActionBoardColumn] { ActionBoardColumn.columns(from: [F.section(.urgent, [first, second])]) }

    private func item(_ task: ActionTask) throws -> OpenBoardItem {
        try #require(OpenBoardItem(taskID: task.id, in: columns))
    }

    /// Starts `op` from `item`'s panel and waits until the write is under way.
    /// The task returns whether the card was told of a failure.
    private func start(
        _ op: WriteOp, from item: OpenBoardItem, on panel: BoardPanel, write: HeldWrite,
        settle: @escaping () -> Void = {}, report: @escaping (Error) -> Void = { _ in }
    ) async -> Task<Bool, Never> {
        let task = Task { @MainActor in
            do {
                try await panel.perform(op, from: item.id, write: { try await write.run() }, settle: settle, report: report)
                return false
            } catch {
                return true
            }
        }
        await write.waitUntilStarted()
        return task
    }

    @Test("Done closes its own panel when the write lands")
    func doneCloses() async throws {
        let panel = BoardPanel(), write = HeldWrite()
        let open = try item(first)
        panel.item = open
        let running = await start(done, from: open, on: panel, write: write)
        #expect(panel.isSaving)
        #expect(panel.item?.id == open.id)
        write.finish()
        _ = await running.value
        #expect(panel.item == nil)
        #expect(!panel.isSaving)
    }

    @Test("a panel opened while another item's Done is being written stays open, with its draft")
    func secondPanelMidWrite() async throws {
        let panel = BoardPanel(), write = HeldWrite()
        let a = try item(first), b = try item(second)
        panel.item = a
        let running = await start(done, from: a, on: panel, write: write)
        panel.item = nil
        panel.item = b
        panel.hasDraft = true
        #expect(!panel.isSaving, "the write is the first panel's")
        write.finish()
        _ = await running.value
        #expect(panel.item?.id == b.id)
        #expect(panel.hasDraft)
    }

    @Test("a write that fails after its panel closed is reported, also under another panel")
    func failureAfterClose() async throws {
        for reopened in [false, true] {
            let panel = BoardPanel(), write = HeldWrite()
            let a = try item(first), b = try item(second)
            panel.item = a
            var reported = 0
            let running = await start(comment, from: a, on: panel, write: write, report: { _ in reported += 1 })
            panel.item = reopened ? b : nil
            write.finish(Refused())
            #expect(await running.value, "the card hears of it too")
            #expect(reported == 1)
            #expect(panel.item?.id == (reopened ? b.id : nil))
        }
    }

    @Test("a failure with the panel still open is the card's to show; one that took the item away is reported")
    func failureWhileOpen() async throws {
        for gone in [false, true] {
            let panel = BoardPanel(), write = HeldWrite()
            let a = try item(first)
            panel.item = a
            var reported = 0
            let left = gone ? [] : columns
            let running = await start(done, from: a, on: panel, write: write,
                                      settle: { panel.follow(in: left) }, report: { _ in reported += 1 })
            // The page reads the file again while the write is still out.
            panel.follow(in: left)
            #expect(panel.item?.id == a.id, "the panel waits for the outcome")
            write.finish(Refused())
            #expect(await running.value)
            #expect(reported == (gone ? 1 : 0))
            #expect(panel.item?.id == (gone ? nil : a.id))
        }
    }

    @Test("an item that leaves the file closes its panel, but not over an unsaved comment")
    func vanishedItemKeepsADraft() throws {
        let panel = BoardPanel()
        panel.item = try item(first)
        panel.hasDraft = true
        panel.follow(in: [])
        #expect(panel.item?.task.subject == "Reply to Priya")
        #expect(panel.staysBecause != nil)
        panel.hasDraft = false
        #expect(panel.staysBecause == nil)
        panel.follow(in: [])
        #expect(panel.item == nil)
    }

    @Test("another item's panel starts without a draft")
    func draftBelongsToItsPanel() throws {
        let panel = BoardPanel()
        panel.item = try item(first)
        panel.hasDraft = true
        panel.follow(in: columns)
        #expect(panel.hasDraft, "the same panel, followed through a new file")
        panel.item = try item(second)
        #expect(!panel.hasDraft)
    }

    @Test("a search that no longer matches the open item leaves its panel open")
    func searchDoesNotCloseThePanel() throws {
        let source = [F.section(.urgent, [first, second])]
        let panel = BoardPanel()
        panel.item = OpenBoardItem(taskID: first.id, in: ActionBoardColumn.board(from: source))
        #expect(OpenBoardItem(taskID: first.id, in: ActionBoardColumn.board(from: source, search: "rollout")) == nil)
        panel.follow(in: ActionBoardColumn.board(from: source))
        #expect(panel.item?.task.id == first.id)
    }
}

/// Real key events into one in-process window; nothing reaches other apps.
@MainActor
@Suite("Keys in the Board's details panel", .serialized, .timeLimit(.minutes(1)))
struct BoardItemSheetKeyTests {
    private typealias F = BoardFixture

    private static let escape = (text: "\u{1B}", code: UInt16(53), flags: NSEvent.ModifierFlags())
    private static let undo = (text: "z", code: UInt16(6), flags: NSEvent.ModifierFlags.command)
    private static let redo = (text: "Z", code: UInt16(6), flags: NSEvent.ModifierFlags([.command, .shift]))

    private func window<V: View>(_ view: V, size: CGSize) async throws -> NSWindow {
        let window = NSWindow(contentRect: CGRect(origin: .zero, size: size),
                              styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = NSHostingView(rootView: view)
        window.makeKeyAndOrderFront(nil)
        window.contentView?.layoutSubtreeIfNeeded()
        try await Task.sleep(for: .milliseconds(300))
        return window
    }

    private func press(_ key: (text: String, code: UInt16, flags: NSEvent.ModifierFlags), in window: NSWindow) throws {
        let event = try #require(NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: key.flags, timestamp: ProcessInfo.processInfo.systemUptime,
            windowNumber: window.windowNumber, context: nil, characters: key.text,
            charactersIgnoringModifiers: key.text, isARepeat: false, keyCode: key.code))
        _ = window.performKeyEquivalent(with: event)
    }

    @Test("Esc closes the panel, but not over an unsaved comment or during a write; ⌘Z and ⇧⌘Z reach the page")
    func keys() async throws {
        let task = F.task("Reply to Priya", tag: "IOTA")
        let columns = ActionBoardColumn.columns(from: [F.section(.urgent, [task])])
        let item = try #require(OpenBoardItem(taskID: task.id, in: columns))
        try await KeyWindowGate.run {
            for (hasDraft, isSaving) in [(false, false), (true, false), (false, true)] {
                var closed = 0, undone = 0, redone = 0
                let window = try await window(
                    BoardItemSheet(
                        item: item, displayedDate: SmokeFixtures.day, scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                        fields: .init(), isSaving: isSaving, hasDraft: hasDraft,
                        onUndo: { undone += 1 }, onRedo: { redone += 1 }, onClose: { closed += 1 }, onOp: { _, _ in }),
                    size: CGSize(width: BoardItemSheet.width, height: 600))
                defer { window.close() }
                try press(Self.escape, in: window)
                try press(Self.undo, in: window)
                #expect(redone == 0, "⌘Z must never redo")
                try press(Self.redo, in: window)
                #expect(closed == (hasDraft || isSaving ? 0 : 1), "draft \(hasDraft), saving \(isSaving)")
                #expect(undone == (isSaving ? 0 : 1), "draft \(hasDraft), saving \(isSaving)")
                #expect(redone == (isSaving ? 0 : 1), "draft \(hasDraft), saving \(isSaving)")
            }
        }
    }

    @Test("while a comment is being typed, Esc does not close the panel")
    func escWhileTyping() {
        #expect(!BoardItemSheet.escCloses(editing: true, hasDraft: false, isSaving: false))
        #expect(BoardItemSheet.escCloses(editing: false, hasDraft: false, isSaving: false))
    }

    @Test("a typed comment still counts as unsaved once the focus has left its box")
    func draftOutlivesTheFocus() async throws {
        final class Seen { var button: CGRect?, focused = false, draft = false }
        try await KeyWindowGate.run {
            let seen = Seen()
            let composer = CommentComposerView(task: F.task("Reply to Priya"), displayedDate: SmokeFixtures.day) { _ in false }
                .onPreferenceChange(CommentEditorFocusedKey.self) { seen.focused = $0 }
                .onPreferenceChange(CommentDraftKey.self) { seen.draft = $0 }
                .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("composer")) } action: { frame in
                    if seen.button == nil { seen.button = frame }
                }
                .frame(width: 400, height: 200, alignment: .topLeading)
                .coordinateSpace(.named("composer"))
            let window = try await window(composer, size: CGSize(width: 400, height: 200))
            defer { window.close() }
            // One click: a second one could land on the open editor's Cancel.
            let button = try #require(seen.button, "Add comment never laid out")
            WindowEvents.click(atTop: button.midY, x: button.midX, in: window)
            try #require(try await WindowEvents.wait { seen.focused }, "the comment box never took the focus")
            #expect(!seen.draft)
            try #require(try await WindowEvents.wait { WindowEvents.editorHasTheKeys(in: window) })
            WindowEvents.type("hello", in: window)
            #expect(try await WindowEvents.wait { seen.draft })
            window.makeFirstResponder(nil)
            #expect(try await WindowEvents.wait { !seen.focused })
            #expect(seen.draft)
        }
    }
}
