import Combine
import Foundation

/// The details panel over the Board: which item it shows, and whether leaving
/// it now would lose something.
///
/// A write takes a moment, and the panel can change under it: another item's
/// details can be open by the time it returns. So every write names the panel
/// it came from, and only that panel is closed, or told of the failure.
@MainActor
final class BoardPanel: ObservableObject {
    @Published var item: OpenBoardItem? {
        didSet {
            guard item?.id != oldValue?.id else { return }
            isGone = false
            hasDraft = false
        }
    }
    /// A comment in the panel is typed but not saved.
    @Published var hasDraft = false {
        didSet { if oldValue, !hasDraft, isGone, !isSaving { item = nil } }
    }
    /// The open item left the file, or can't take its comment any more. The
    /// panel shows it as it was, only to keep what it would lose.
    @Published private(set) var isGone = false
    /// The panels with a write under way, one each, and the timer that says it
    /// is slow.
    @Published private var writing: [UUID: (op: WriteOp, timer: Task<Void, Never>)] = [:]
    /// Those whose write has taken longer than `slowAfter`.
    @Published private var slow: Set<UUID> = []

    /// A save normally takes under a second. After this long something is
    /// holding it (a git hook, a signing prompt), and the panel can be closed.
    private let slowAfter: Duration

    init(slowAfter: Duration = .seconds(5)) {
        self.slowAfter = slowAfter
    }

    /// A write from the open panel is under way.
    var isSaving: Bool { item.map { writing[$0.id] != nil } ?? false }
    /// That write is taking long enough to let the reader leave.
    var isSavingSlowly: Bool { item.map { slow.contains($0.id) } ?? false }

    /// Why the panel can't go to something else now, or nil when it can.
    var staysBecause: String? {
        if isSaving { return StillSavingError.text }
        if hasDraft { return "Send or cancel your comment first." }
        return nil
    }

    /// Follows the open item through a changed file. One that is gone closes
    /// the panel, but not over a comment that isn't saved, or a write whose
    /// outcome the panel still has to show. An item finished elsewhere whose
    /// card no longer has a comment box counts as gone while one is typed.
    func follow(in columns: [ActionBoardColumn]) {
        guard let open = item else { return }
        if let next = open.followed(in: columns), !hasDraft || TaskCardView.canComment(next.task) {
            item = next
            isGone = false
        } else if staysBecause == nil {
            item = nil
        } else {
            isGone = true
        }
    }

    /// Runs a write from `open`'s panel, then closes that panel when the write
    /// finished with its item. The card shows a failure itself, so `report`
    /// gets it only when that panel is no longer open. `board` is the whole
    /// board as the page's file has it at that moment.
    ///
    /// The engine finds an untagged item by part of its title, so a write for
    /// one that left the file could land on another ("Follow up" on "Follow up
    /// with Sam"), and the page's own check can't tell: the page has already
    /// read the new file. So nothing is written unless `board` still holds the
    /// row the write is for.
    func perform(
        _ op: WriteOp, from open: OpenBoardItem,
        board: () -> [ActionBoardColumn],
        write: @MainActor () async throws -> Void,
        report: (Error) -> Void
    ) async throws {
        let id = open.id
        if let under = writing[id] {
            // The same click again: nothing to do or to say. Anything else
            // must not be lost without a word. The controls are off by then
            // (`actionItemsSaving`); this is for a click that beat them.
            throw under.op == op ? CancellationError() : StillSavingError()
        }
        do {
            guard let now = open.followed(in: board()), now.holdsTarget(of: op) else { throw Self.gone }
            if item?.id == id, hasDraft, case .markDone = op, op.shortPrefix == nil, open.task.isTarget(of: op) {
                throw UnsentCommentError()
            }
            begin(id, op)
            defer { finish(id) }
            try await write()
        } catch {
            follow(in: board())
            if item?.id != id { report(error) }
            throw error
        }
        follow(in: board())
        if OpenBoardItem.closes(after: op), open.task.isTarget(of: op), item?.id == id, !hasDraft { item = nil }
    }

    /// What the writer throws when the engine finds no such task, so the
    /// reader gets the same words.
    static let gone = ActionItemsWriterError.cliNonZeroExit(
        exitCode: 1, stderr: "Not sent: the item is no longer in the file.", classification: .noMatch)

    private func begin(_ id: UUID, _ op: WriteOp) {
        writing[id] = (op, Task { [weak self, slowAfter] in
            try? await Task.sleep(for: slowAfter)
            guard !Task.isCancelled else { return }
            self?.slow.insert(id)
        })
    }

    private func finish(_ id: UUID) {
        writing.removeValue(forKey: id)?.timer.cancel()
        slow.remove(id)
    }
}

/// A write refused because another from the same panel is under way. The card
/// shows it, and keeps any typed text.
struct StillSavingError: LocalizedError {
    static let text = "Still saving. Try again in a moment."
    var errorDescription: String? { Self.text }
}

/// Done on an untagged item takes its comment box away, and a typed comment
/// with it.
struct UnsentCommentError: LocalizedError {
    var errorDescription: String? { "Send or cancel your comment first, then mark this done." }
}
