import Foundation

/// How one owner write went: the engine took it, or refused it and nothing changed.
enum LabWriteOutcome: Equatable {
    case done
    case refused(WriteProblem)
}

/// The thread page's writes: runs one owner verb through `LabWriter`, refreshes the
/// list, and registers Edit ▸ Undo (or says why there is none). Failures land in the
/// window's `VaultUndoController.problem`, which `WriteFeedbackOverlay` shows, the same
/// way every other page's writes do.
@MainActor
struct LabActions {
    private let writer: LabWriter
    private let service: LabService
    private let undo: VaultUndoController
    /// Gets a stop's "the stop is pending: …" line, for the page's banner.
    private let onNote: @MainActor (String) -> Void

    init(writer: LabWriter, service: LabService, undo: VaultUndoController,
         onNote: @escaping @MainActor (String) -> Void = { _ in }) {
        self.writer = writer
        self.service = service
        self.undo = undo
        self.onNote = onNote
    }

    /// Run `op`. True when the engine took it (even if the git commit then failed).
    func perform(_ op: LabOp, undoManager: UndoManager?) async -> Bool {
        await attempt(op, undoManager: undoManager) == .done
    }

    /// Run `op` and say how it went. A refusal is reported in the window's problem banner
    /// unless `reportProblem` is false: a proposal card says it in place instead.
    func attempt(_ op: LabOp, undoManager: UndoManager?, reportProblem: Bool = true) async -> LabWriteOutcome {
        let result: LabWriteResult
        do {
            result = try await writer.submit(op)
        } catch {
            // A refusal leaves the files alone, but the thread may have moved on (a run
            // changed its status): show what's there now.
            await service.refresh()
            let problem = WriteProblem.from(error, action: op.actionName.lowercased())
            if reportProblem { undo.problem = problem }
            return .refused(problem)
        }
        await service.refresh()
        if let change = result.change {
            let writer = writer
            let service = service
            undo.register(
                .restoring(change) { change, direction in try await writer.restore(change, direction) },
                with: undoManager
            ) { await service.refresh() }
        } else if let why = result.undoUnavailable {
            undo.noteNotUndoable(op.actionName, why)
        }
        if let failed = result.commitFailed {
            undo.problem = Self.commitProblem(failed)
        }
        if let note = result.note {
            onNote(note)
        }
        return .done
    }

    /// The op a verb button runs, for the verbs that need no text. Open opens the
    /// Knowledge Base and Comment has its own composer, so they are nil; so is an
    /// experiment verb without its experiment.
    nonisolated static func op(for verb: LabVerb, slug: String, eid: String?) -> LabOp? {
        switch verb {
        case .approve: return .approve(slug: slug)
        case .reject:  return .reject(slug: slug, reason: nil)
        case .pause:   return .pause(slug: slug)
        case .resume:  return .resume(slug: slug)
        case .close:   return .close(slug: slug, reason: nil)
        case .reopen:  return .reopen(slug: slug)
        case .veto:    return eid.map { .veto(slug: slug, eid: $0) }
        case .stop:    return eid.map { .stop(slug: slug, eid: $0) }
        case .open, .comment: return nil
        }
    }

    /// What to ask before an op that can't be undone (ruling P3-c), or nil to run it at once.
    nonisolated static func confirmation(for op: LabOp) -> (title: String, message: String, button: String)? {
        switch op {
        case .veto(_, let eid):
            return ("Veto \(eid)?", "Scout won't run this experiment. A veto can't be undone.", "Veto")
        case .stop(_, let eid):
            return ("Stop \(eid)?",
                    "The running experiment is killed and recorded as stopped by you. This can't be undone.",
                    "Stop")
        default:
            return nil
        }
    }

    /// The banner's sentence for the engine's lower-case note ("The stop is pending: …").
    nonisolated static func noteBanner(_ note: String) -> String {
        note.prefix(1).uppercased() + note.dropFirst()
    }

    /// The write is on disk, but git didn't take it (often a run holding git's lock).
    static func commitProblem(_ reason: String) -> WriteProblem {
        WriteProblem(kind: .committedOnDiskOnly, title: "Saved, but not committed",
                     message: reason, retryable: false)
    }
}
