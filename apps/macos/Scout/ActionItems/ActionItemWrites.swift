import Foundation
import Observation

/// The Daily Briefing's one write path for action items: rows and the action item page call it (a Board
/// card opens that page), so each write is gated, reparsed and made undoable the same way. The page that owns it sets
/// `context` once its environment is known; until then every write is refused.
@MainActor @Observable
final class ActionItemWrites {
    struct Context {
        let writer: ActionItemsWriter
        let documents: ActionItemsDocumentService
        /// Its `result` is read at call time, so a check that fails after the page opened turns writes off.
        let environment: ActionItemsEnvironmentState
        let vaultUndo: VaultUndoController
        let undoManager: UndoManager?
        let displayedDate: () -> Date
        /// A reopened action item's subject and tag, after the reparse, so the page can show its row.
        let reopened: (_ subject: String, _ tag: String?) -> Void
    }

    @ObservationIgnored private let today: () -> Date
    @ObservationIgnored var context: Context?
    private(set) var toast: String?
    @ObservationIgnored private var toastTask: Task<Void, Never>?

    init(today: @escaping () -> Date = { ActionItemsDay.today() }) {
        self.today = today
    }

    /// `ActionItemsView.writesEnabled` with the current check and `today()`, read now.
    func writesEnabled(displayed: Date) -> Bool {
        guard let context else { return false }
        return ActionItemsView.writesEnabled(context.environment.result, displayed: displayed, today: today())
    }

    /// Runs `op` against the displayed day, reparses, and registers its undo. Refused with
    /// `ActionItemsWritesOffError` while writes are off or before `context` is set.
    func submit(_ op: WriteOp, lineNumber: Int?) async throws {
        guard let context else { throw ActionItemsWritesOffError() }
        // The rows' controls are off already; this catches any path that still reaches a write while
        // the check fails. `today` is read now, so a Done that arrives after midnight on a day that has
        // just become an earlier one is refused too.
        let date = context.displayedDate()
        let environment = context.environment
        let today = self.today
        guard ActionItemsView.writesEnabled(environment.result, displayed: date, today: today()) else {
            throw ActionItemsView.refusal(environment.result, displayed: date, today: today())
        }
        let writer = context.writer
        let documents = context.documents
        do {
            let result = try await writer.submit(op, displayedDate: date, shownDigest: documents.shownDigest)
            await documents.reparseCurrent()
            if case .reopen(let subject, let shortPrefix) = op {
                context.reopened(subject, shortPrefix)
            }
            if let step = ActionItemsView.undoStep(
                for: op, result: result, writer: writer, date: date,
                writesEnabled: { ActionItemsView.writesEnabled(environment.result, displayed: date, today: today()) },
                refusal: { ActionItemsView.refusal(environment.result, displayed: date, today: today()) }) {
                context.vaultUndo.register(step, with: context.undoManager) {
                    await documents.reparseCurrent()
                }
            } else if let why = result.undoUnavailable {
                context.vaultUndo.noteNotUndoable(op.actionName, why)
            }
        } catch let err as ActionItemsWriterError {
            // Whatever happened, show what's in the file now (C10).
            await documents.reparseCurrent()
            if case .cliNonZeroExit(_, _, let kind) = err, kind == .environment {
                showToast("Couldn't save: Scout's engine isn't working. See Settings ▸ Engine.")
            }
            throw err
        }
    }

    /// Shows `text` for 4 s; a newer toast cancels the older one's timer.
    func showToast(_ text: String) {
        toast = text
        // Cancel the previous dismiss timer: a text-equality guard alone lets an earlier identical
        // toast's sleeper dismiss this one early.
        toastTask?.cancel()
        toastTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 4_000_000_000)
            guard !Task.isCancelled else { return }
            self?.toast = nil
        }
    }
}
