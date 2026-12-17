import AppKit
import Combine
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
        board: [ActionBoardColumn]? = nil, report: @escaping (Error) -> Void = { _ in }
    ) async -> Task<Bool, Never> {
        let columns = board ?? self.columns
        let task = Task { @MainActor in
            do {
                // The file as it was before the write, then as it is after.
                try await panel.perform(op, from: item, board: { write.started ? columns : self.columns },
                                        write: { try await write.run() }, report: report)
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
                                      board: left, report: { _ in reported += 1 })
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
        #expect(panel.isGone)
        panel.hasDraft = false
        #expect(panel.item == nil, "nothing left to keep it open for")
    }

    /// A run's end tags the items that lack one. Before, the panel looked for
    /// the untagged item only, found nothing, and kept its comment under the
    /// old key while the store had moved it to the tag: a Send was refused as
    /// gone, and Cancel left the moved copy behind.
    @Test("an untagged item that gets its tag keeps its panel, and the comment goes with it to the tag")
    func untaggedItemGetsItsTag() async throws {
        let date = SmokeFixtures.day, day = ActionItemsDay.stem(for: date)
        let plain = F.task("Ping Sam"), tagged = F.task("Ping Sam", tag: "TAG1", id: plain.id)
        let before = ActionBoardColumn.columns(from: [F.section(.todo, [plain])])
        let after = ActionBoardColumn.columns(from: [F.section(.todo, [tagged])])
        let store = CommentDraftStore(), panel = BoardPanel()
        store.reconcile(day: day, sections: [F.section(.todo, [plain])])
        panel.item = try #require(OpenBoardItem(taskID: plain.id, in: before))
        let old = CommentComposerView.draftKey(plain, date)
        store.editorOpened(old)
        store.update("typed", for: old, task: plain)
        panel.hasDraft = true

        // The page reconciles the drafts, then the panel follows its item.
        store.reconcile(day: day, sections: [F.section(.todo, [tagged])])
        panel.follow(in: after)
        let open = try #require(panel.item)
        #expect(!panel.isGone)
        #expect(open.task.shortPrefix == "TAG1")
        // The composer redraws under the item's new key.
        let new = CommentComposerView.draftKey(open.task, date)
        store.editorMoved(from: old, to: new)
        #expect(store.text(for: new) == "typed")
        #expect(store.text(for: old) == nil)

        var written = false
        let send = WriteOp.addComment(subject: "Ping Sam", shortPrefix: "TAG1", text: "typed", author: "alex")
        try await panel.perform(send, from: open, board: { after }, write: { written = true }, report: { _ in })
        #expect(written)
    }

    @Test("an untagged item that leaves the file is not followed to a namesake tagged before it")
    func untaggedItemIsNotSwappedForATaggedNamesake() throws {
        let plain = F.task("Ping Sam"), earlier = F.task("Ping Sam", tag: "TAG2")
        let panel = BoardPanel()
        panel.item = try #require(OpenBoardItem(
            taskID: plain.id, in: ActionBoardColumn.columns(from: [F.section(.todo, [plain, earlier])])))
        panel.hasDraft = true
        // `earlier` takes over the row, and with it the id the card had.
        let moved = F.task("Ping Sam", tag: "TAG2", id: plain.id)
        panel.follow(in: ActionBoardColumn.columns(from: [F.section(.todo, [moved])]))
        #expect(panel.isGone)
        #expect(panel.item?.task.shortPrefix == nil)
    }

    /// An untagged item with a typed comment, beside one whose title holds
    /// the first one's: the engine would match "Follow up" to it.
    private func followUps() throws -> (panel: BoardPanel, open: OpenBoardItem, other: ActionTask) {
        let item = F.task("Follow up"), other = F.task("Follow up with Sam")
        let panel = BoardPanel()
        let open = try #require(OpenBoardItem(
            taskID: item.id, in: ActionBoardColumn.columns(from: [F.section(.todo, [item, other])])))
        panel.item = open
        panel.hasDraft = true
        return (panel, open, other)
    }

    @Test("an untagged item that left the file, or was finished in it, is never written to: the engine would take its namesake")
    func vanishedItemIsNeverWritten() async throws {
        let ops: [WriteOp] = [
            .addComment(subject: "Follow up", shortPrefix: nil, text: "t", author: "alex"),
            .markDone(subject: "Follow up", shortPrefix: nil),
            .snooze(subject: "Follow up", shortPrefix: nil, until: SmokeFixtures.day, fromKind: "todo"),
            .editComment(subject: "Follow up", shortPrefix: nil, selector: .index(1), newText: "u"),
        ]
        for finished in [false, true] {
            for op in ops {
                let (panel, open, other) = try followUps()
                let runner = RecordingRunner()
                let writer = ActionItemsWriter(
                    scoutctl: URL(fileURLWithPath: "/usr/local/bin/scoutctl"),
                    actionItemsDirectory: URL(fileURLWithPath: "/tmp/Scout/action-items"),
                    scoutDirectory: URL(fileURLWithPath: "/tmp/Scout"), runner: runner, gitService: nil)
                let left = ActionBoardColumn.columns(from: [
                    F.section(.todo, [other]), F.section(.done, finished ? [F.task("Follow up", done: true)] : []),
                ])
                panel.follow(in: left)
                #expect(panel.isGone)
                await #expect(throws: (any Error).self) {
                    try await panel.perform(op, from: open, board: { left }, write: {
                        _ = try await writer.submit(op, displayedDate: SmokeFixtures.day)
                    }, report: { _ in })
                }
                #expect(await runner.calls.isEmpty, "\(op.verb) reached the engine")
                #expect(panel.item?.id == open.id)
                #expect(panel.hasDraft, "the comment is still there to copy")
            }
        }
    }

    @Test("a write whose item left the file before the panel heard of it is refused in the engine's own words, and reported")
    func vanishedUnderTheClick() async throws {
        let (panel, open, other) = try followUps()
        panel.hasDraft = false
        var written = false
        var reported: [WriteProblem] = []
        await #expect(throws: ActionItemsWriterError.self) {
            try await panel.perform(
                .markDone(subject: "Follow up", shortPrefix: nil), from: open,
                board: { ActionBoardColumn.columns(from: [F.section(.todo, [other])]) },
                write: { written = true }, report: { reported.append(.from($0, action: "save")) })
        }
        #expect(!written)
        #expect(panel.item == nil)
        #expect(reported.map(\.kind) == [.notFound])
    }

    @Test("a tagged item is written to wherever it went, and a finished item can be reopened")
    func writesThatStillHaveTheirRow() async throws {
        let tagged = F.task("Reply to Priya", done: true, tag: "IOTA"), plain = F.task("Follow up", done: true)
        let board = ActionBoardColumn.columns(from: [F.section(.done, [tagged, plain])])
        for op in [comment, .reopen(subject: "Follow up", shortPrefix: nil)] {
            let panel = BoardPanel()
            let open = try #require(OpenBoardItem(taskID: op.shortPrefix == nil ? plain.id : tagged.id, in: board))
            panel.item = open
            var written = false
            try await panel.perform(op, from: open, board: { board }, write: { written = true }, report: { _ in })
            #expect(written)
        }
    }

    @Test("an item that leaves the file during its own write closes the panel once the write lands")
    func vanishedDuringAWrite() async throws {
        let panel = BoardPanel(), write = HeldWrite()
        let open = try item(first)
        panel.item = open
        let running = await start(comment, from: open, on: panel, write: write, board: [])
        panel.follow(in: [])
        #expect(panel.item != nil, "the panel waits for the outcome")
        write.finish()
        #expect(await running.value == false)
        #expect(panel.item == nil)
    }

    @Test("Done and Snooze leave the panel open over an unsaved comment; Done on an untagged item waits for it")
    func finishingKeepsADraft() async throws {
        let snooze = WriteOp.snooze(subject: "Reply to Priya", shortPrefix: "IOTA", until: SmokeFixtures.day, fromKind: nil)
        for op in [done, snooze] {
            let panel = BoardPanel()
            let open = try item(first)
            panel.item = open
            panel.hasDraft = true
            try await panel.perform(op, from: open, board: { columns }, write: {}, report: { _ in })
            #expect(panel.item?.id == open.id)
            #expect(panel.hasDraft)
        }
        // Its comment box goes with Done, so the comment comes first.
        let (panel, open, other) = try followUps()
        var written = false
        await #expect(throws: UnsentCommentError.self) {
            try await panel.perform(.markDone(subject: "Follow up", shortPrefix: nil), from: open,
                                    board: { [open.column] }, write: { written = true }, report: { _ in })
        }
        #expect(!written)
        #expect(panel.item?.id == open.id)
        // Once the item is gone there is nothing to send the comment to.
        let error = await #expect(throws: ActionItemsWriterError.self) {
            try await panel.perform(
                .markDone(subject: "Follow up", shortPrefix: nil), from: open,
                board: { ActionBoardColumn.columns(from: [F.section(.todo, [other])]) },
                write: { written = true }, report: { _ in })
        }
        #expect(WriteProblem.from(try #require(error), action: "save").kind == .notFound)
        #expect(!written)
        #expect(panel.hasDraft)
    }

    @Test("a second write while the first is under way is dropped without a word")
    func doubleClick() async throws {
        let panel = BoardPanel(), write = HeldWrite()
        let open = try item(first)
        panel.item = open
        let running = await start(done, from: open, on: panel, write: write)
        var second = 0
        await #expect(throws: CancellationError.self) {
            try await panel.perform(done, from: open, board: { columns }, write: { second += 1 }, report: { _ in second += 1 })
        }
        #expect(second == 0)
        #expect(panel.isSaving, "the first one still is")
        write.finish()
        #expect(await running.value == false)
        #expect(panel.item == nil)
    }

    @Test("a comment's edit, which names the comment, is refused for a gone item, and the same one twice is sent once")
    func editNamingItsComment() async throws {
        let agreed = TaskComment(author: "alex", timestamp: "", text: "Agreed.", engineIndex: 1)
        func edit(_ shown: TaskComment) -> WriteOp {
            .editComment(subject: "Reply to Priya", shortPrefix: "IOTA", selector: .index(1, shown: shown), newText: "Agreed, Monday.")
        }
        let panel = BoardPanel(), write = HeldWrite()
        let open = try item(first)
        panel.item = open
        panel.hasDraft = true
        var written = 0

        let without = ActionBoardColumn.columns(from: [F.section(.urgent, [second])])
        await #expect(throws: BoardPanel.gone) {
            try await panel.perform(edit(agreed), from: open, board: { without }, write: { written += 1 }, report: { _ in })
        }
        #expect(panel.isGone, "kept for the typed text")
        panel.follow(in: columns)
        #expect(!panel.isGone)

        let running = await start(edit(agreed), from: open, on: panel, write: write)
        await #expect(throws: CancellationError.self) {
            try await panel.perform(edit(agreed), from: open, board: { columns }, write: { written += 1 }, report: { _ in })
        }
        let other = TaskComment(author: "sam", timestamp: "", text: "No.", engineIndex: 1)
        await #expect(throws: StillSavingError.self) {
            try await panel.perform(edit(other), from: open, board: { columns }, write: { written += 1 }, report: { _ in })
        }
        #expect(written == 0)
        write.finish()
        #expect(await running.value == false)
    }

    @Test("a different change while a save is under way is refused out loud, never lost without a word")
    func secondChange() async throws {
        let snooze = WriteOp.snooze(subject: "Reply to Priya", shortPrefix: "IOTA", until: SmokeFixtures.day, fromKind: "urgent")
        let another = WriteOp.addComment(subject: "Reply to Priya", shortPrefix: "IOTA", text: "u", author: "alex")
        for op in [done, snooze, another] {
            let panel = BoardPanel(), write = HeldWrite()
            let open = try item(first)
            panel.item = open
            let running = await start(comment, from: open, on: panel, write: write)
            var written = false, reported = false
            let error = await #expect(throws: StillSavingError.self) {
                try await panel.perform(op, from: open, board: { columns }, write: { written = true }, report: { _ in reported = true })
            }
            #expect(TaskCardView.inlineError(for: try #require(error)) == "Still saving. Try again in a moment.")
            #expect(!written)
            #expect(!reported, "its own card says it")
            #expect(panel.item?.id == open.id)
            write.finish()
            #expect(await running.value == false)
            // Trying again works.
            try await panel.perform(op, from: open, board: { columns }, write: { written = true }, report: { _ in })
            #expect(written)
        }
        #expect(TaskCardView.inlineError(for: CancellationError()) == nil)
    }

    private struct Host: View {
        @ObservedObject var panel: BoardPanel
        var body: some View {
            if let item = panel.item {
                BoardItemSheet(item: item, displayedDate: SmokeFixtures.day, scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                               fields: .init(), isSaving: panel.isSaving, onClose: {}, onOp: { _, _ in })
            }
        }
    }

    @Test("Done and Snooze are off while a comment is being saved, and on again after")
    func controlsOffWhileSaving() async throws {
        let panel = BoardPanel(), write = HeldWrite()
        let open = try item(first)
        panel.item = open
        func enabled() async -> [String: Bool] {
            let nodes = await AccessibilityTree.nodes(of: Host(panel: panel), size: CGSize(width: BoardItemSheet.width, height: 640))
            return Dictionary(nodes.filter { ["Done", "Snooze", "Add comment"].contains($0.label) }.map { ($0.label, $0.isEnabled) },
                              uniquingKeysWith: { $0 && $1 })
        }
        let running = await start(comment, from: open, on: panel, write: write)
        #expect(await enabled() == ["Done": false, "Snooze": false, "Add comment": true])
        write.finish()
        #expect(await running.value == false)
        #expect(await enabled() == ["Done": true, "Snooze": true, "Add comment": true])
    }

    @Test("saving an edited comment and deleting one are off while the panel saves")
    func commentButtonsOffWhileSaving() async throws {
        let comment = TaskComment(author: "alex", timestamp: "", text: "Agreed.", engineIndex: 1)
        for saving in [true, false] {
            func nodes(_ row: CommentRow) async -> [AccessibilityTree.Node] {
                await AccessibilityTree.nodes(of: row.environment(\.actionItemsSaving, saving), size: CGSize(width: 500, height: 160))
            }
            let hovered = await nodes(CommentRow(index: 1, comment: comment, onEdit: { _, _ in { true } }, onDelete: { _ in { true } }, hovering: true))
            #expect(hovered.first { $0.label == "Delete comment" }?.isEnabled == !saving, "\(hovered)")
            #expect(hovered.first { $0.label == "Edit comment" }?.isEnabled == true, "opening the editor is no write")
            let edited = await nodes(CommentRow(index: 1, comment: comment, onEdit: { _, _ in { true } }, onDelete: { _ in { true } }, draft: "Agreed, Monday."))
            #expect(edited.first { $0.label == "Save" }?.isEnabled == !saving, "\(edited)")
            #expect(edited.first { $0.label == "Cancel" }?.isEnabled == true)
        }
    }

    @Test("a write that hangs lets the panel close after a while, and one that returns does not count as slow")
    func slowWrite() async throws {
        let panel = BoardPanel(slowAfter: .milliseconds(100)), write = HeldWrite()
        let open = try item(first)
        panel.item = open
        let running = await start(comment, from: open, on: panel, write: write)
        #expect(try await WindowEvents.wait { panel.isSavingSlowly })
        #expect(panel.isSaving)
        write.finish()
        _ = await running.value
        #expect(!panel.isSavingSlowly)

        let quick = BoardPanel(slowAfter: .milliseconds(100))
        quick.item = open
        try await quick.perform(comment, from: open, board: { columns }, write: {}, report: { _ in })
        try await Task.sleep(for: .milliseconds(300))
        #expect(!quick.isSavingSlowly)
    }

    @Test("Done on a sub-task leaves its parent's panel open")
    func subtaskDoneKeepsThePanel() async throws {
        let parent = F.task("Plan the launch"), sub = F.task("Book the room", indent: 1)
        let board = ActionBoardColumn.columns(from: [F.section(.todo, [parent, sub])])
        let panel = BoardPanel()
        let open = try #require(OpenBoardItem(taskID: parent.id, in: board))
        panel.item = open
        try await panel.perform(.markDone(subject: "Book the room", shortPrefix: nil), from: open,
                                board: { board }, write: {}, report: { _ in })
        #expect(panel.item?.id == open.id)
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
/// The time limit counts the wait for `KeyWindowGate`, which a full run shares.
@MainActor
@Suite("Keys in the Board's details panel", .serialized, .timeLimit(.minutes(5)))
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

    private struct Page: View {
        let sheet: BoardItemSheet
        var body: some View { Color.clear.sheet(isPresented: .constant(true)) { sheet } }
    }

    @Test("the panel refuses ⌘Q only over a typed comment or a save that isn't slow")
    func quitting() async throws {
        let task = F.task("Reply to Priya", tag: "IOTA")
        let item = OpenBoardItem(task: task, column: try #require(
            ActionBoardColumn.columns(from: [F.section(.urgent, [task])]).first))
        // What a sheet does unless told otherwise: the reason for all this.
        #expect(NSWindow().preventsApplicationTerminationWhenModal)
        try await KeyWindowGate.run {
            for (hasDraft, isSaving, slow) in [(false, false, false), (true, false, false), (false, true, false), (false, true, true)] {
                let sheet = BoardItemSheet(
                    item: item, displayedDate: SmokeFixtures.day, scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                    fields: .init(), isSaving: isSaving, isSavingSlowly: slow, hasDraft: hasDraft, onClose: {}, onOp: { _, _ in })
                let window = try await window(Page(sheet: sheet), size: CGSize(width: 800, height: 700))
                defer { window.attachedSheet.map(window.endSheet); window.close() }
                #expect(try await WindowEvents.wait { window.attachedSheet != nil })
                let attached = try #require(window.attachedSheet)
                let blocks = hasDraft || (isSaving && !slow)
                #expect(try await WindowEvents.wait { attached.preventsApplicationTerminationWhenModal == blocks },
                        "draft \(hasDraft), saving \(isSaving), slow \(slow)")
            }
        }
    }

    @Test("the line beside Close says what the panel is waiting for")
    func statusLine() {
        func line(_ saving: Bool, _ slow: Bool, _ gone: Bool) -> String {
            BoardItemSheet.status(isSaving: saving, isSavingSlowly: slow, isGone: gone) ?? ""
        }
        #expect(line(false, false, false).isEmpty)
        #expect(line(true, false, false) == "Saving…")
        #expect(line(true, true, false).contains("You can close this"))
        #expect(line(false, false, true).contains("left the file"))
    }

    @Test("while a comment is being typed, Esc does not close the panel")
    func escWhileTyping() {
        #expect(!BoardItemSheet.escCloses(editing: true, hasDraft: false, isSaving: false))
        #expect(BoardItemSheet.escCloses(editing: false, hasDraft: false, isSaving: false))
    }

    private static let commit = (text: "\r", code: UInt16(36), flags: NSEvent.ModifierFlags.command)

    @Test("while the panel saves, ⌘↵ neither marks done nor sends, and typing in the comment box still works")
    func savingKeepsTheCommentBox() async throws {
        final class Saving: ObservableObject { @Published var on = true }
        @MainActor final class Seen {
            var button: CGRect?, draft = false, sent: [String] = [], done = 0
            let drafts = CommentDraftStore()
        }
        struct Composer: View {
            @ObservedObject var saving: Saving
            let seen: Seen
            var body: some View {
                CommentComposerView(task: F.task("Reply to Priya"), displayedDate: SmokeFixtures.day, drafts: seen.drafts) { text in
                    return {
                        seen.sent.append(text)
                        return false
                    }
                }
                .environment(\.actionItemsSaving, saving.on)
                .onPreferenceChange(CommentDraftKey.self) { seen.draft = $0 }
                .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("composer")) } action: { frame in
                    if seen.button == nil { seen.button = frame }
                }
                .frame(width: 400, height: 200, alignment: .topLeading)
                .coordinateSpace(.named("composer"))
            }
        }
        struct Actions: View {
            @ObservedObject var saving: Saving
            let seen: Seen
            var body: some View {
                TaskActionsView(task: F.task("Reply to Priya"), kind: .urgent, displayedDate: SmokeFixtures.day,
                                scoutDirectory: URL(fileURLWithPath: "/tmp/scout"), doneShortcut: AppShortcut.commit) { _ in seen.done += 1 }
                    .environment(\.actionItemsSaving, saving.on)
            }
        }
        try await KeyWindowGate.run {
            let saving = Saving(), seen = Seen()
            let window = try await window(Composer(saving: saving, seen: seen), size: CGSize(width: 400, height: 200))
            defer { window.close() }
            let button = try #require(seen.button, "Add comment never laid out")
            try #require(try await WindowEvents.openEditor(from: button, in: window), "the comment box never opened")
            WindowEvents.type("hello", in: window)
            #expect(try await WindowEvents.wait { seen.draft }, "typing goes on during a save")
            try press(Self.commit, in: window)
            try await Task.sleep(for: .milliseconds(200))
            #expect(seen.sent.isEmpty)
            saving.on = false
            #expect(try await WindowEvents.wait {
                try? press(Self.commit, in: window)
                return !seen.sent.isEmpty
            })
            #expect(seen.sent.first == "hello", "nothing typed was lost")
        }
        try await KeyWindowGate.run {
            let saving = Saving(), seen = Seen()
            let window = try await window(Actions(saving: saving, seen: seen), size: CGSize(width: 700, height: 120))
            defer { window.close() }
            try press(Self.commit, in: window)
            try await Task.sleep(for: .milliseconds(200))
            #expect(seen.done == 0)
            saving.on = false
            #expect(try await WindowEvents.wait {
                try? press(Self.commit, in: window)
                return seen.done > 0
            })
        }
    }

    @Test("dates in a Snooze popover that was open when a save began are off until it returns")
    func openSnoozePopoverWhileSaving() async throws {
        final class Saving: ObservableObject { @Published var on = false }
        final class Seen { var ops: [WriteOp] = [] }
        struct Actions: View {
            @ObservedObject var saving: Saving
            let seen: Seen
            var body: some View {
                TaskActionsView(task: F.task("Reply to Priya"), kind: .urgent, displayedDate: SmokeFixtures.day,
                                scoutDirectory: URL(fileURLWithPath: "/tmp/scout")) { seen.ops.append($0) }
                    .environment(\.actionItemsSaving, saving.on)
                    .frame(width: 700, height: 120, alignment: .topLeading)
            }
        }
        // Snooze's middle, from the sizes of the buttons before it: a click
        // too far right would open Claude.
        func size(_ label: String, _ image: String, _ style: EditorialActionButton.Style) -> CGSize {
            NSHostingView(rootView: EditorialActionButton(label, systemImage: image, style: style) {}).fittingSize
        }
        let before = size("Done", "checkmark", .primary), snooze = size("Snooze", "moon.zzz", .plain)
        try await KeyWindowGate.run {
            let saving = Saving(), seen = Seen()
            let window = try await window(Actions(saving: saving, seen: seen), size: CGSize(width: 700, height: 120))
            defer { window.close() }
            WindowEvents.click(atTop: snooze.height / 2, x: before.width + 4 + snooze.width / 2, in: window)
            try #require(try await WindowEvents.wait { window.childWindows?.isEmpty == false }, "Snooze opened no popover")
            let popover = try #require(window.childWindows?.first)
            try await Task.sleep(for: .milliseconds(500))
            // The middle of the popover is one of its dates.
            @MainActor func pick() throws {
                let content = try #require(popover.contentView).bounds
                WindowEvents.click(atTop: content.midY, x: content.midX, in: popover)
            }
            saving.on = true
            try await Task.sleep(for: .milliseconds(300))
            try pick()
            try await Task.sleep(for: .milliseconds(300))
            #expect(seen.ops.isEmpty)
            #expect(popover.isVisible, "and the popover stays, to pick again")
            saving.on = false
            try await Task.sleep(for: .milliseconds(300))
            try pick()
            #expect(try await WindowEvents.wait { !seen.ops.isEmpty })
            #expect(seen.ops.map(\.verb) == ["snooze"])
        }
    }

    @Test("a typed comment still counts as unsaved once the focus has left its box")
    func draftOutlivesTheFocus() async throws {
        final class Seen { var button: CGRect?, focused = false, draft = false }
        try await KeyWindowGate.run {
            let seen = Seen()
            let composer = CommentComposerView(task: F.task("Reply to Priya"), displayedDate: SmokeFixtures.day, drafts: CommentDraftStore()) { _ in { false } }
                .onPreferenceChange(CommentEditorFocusedKey.self) { seen.focused = $0 }
                .onPreferenceChange(CommentDraftKey.self) { seen.draft = $0 }
                .onGeometryChange(for: CGRect.self) { $0.frame(in: .named("composer")) } action: { frame in
                    if seen.button == nil { seen.button = frame }
                }
                .frame(width: 400, height: 200, alignment: .topLeading)
                .coordinateSpace(.named("composer"))
            let window = try await window(composer, size: CGSize(width: 400, height: 200))
            defer { window.close() }
            let button = try #require(seen.button, "Add comment never laid out")
            try #require(try await WindowEvents.openEditor(from: button, in: window), "the comment box never opened")
            try #require(try await WindowEvents.wait { seen.focused }, "the comment box never took the focus")
            #expect(!seen.draft)
            WindowEvents.type("hello", in: window)
            #expect(try await WindowEvents.wait { seen.draft })
            window.makeFirstResponder(nil)
            #expect(try await WindowEvents.wait { !seen.focused })
            #expect(seen.draft)
        }
    }
}
