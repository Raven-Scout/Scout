import Foundation

/// The global Ask bar's presentation and prompt, independent of the view and launcher.
nonisolated enum AskContext: Equatable, Sendable {
    case vault
    case actionItem(task: ActionTask, dayFile: String?)
    case meeting(title: String, path: String)
    case note(title: String, path: String)

    var chip: String? {
        switch self {
        case .vault: nil
        case .actionItem(let task, _): task.shortPrefix.map { "#\($0)" }
        case .meeting(let title, _), .note(let title, _): title
        }
    }

    var placeholder: String {
        switch self {
        case .vault: "Ask Claude about anything in your vault"
        case .actionItem: "Ask or tell Claude what to do with this action item"
        case .meeting: "Ask Claude about this meeting"
        case .note: "Ask Claude about this note"
        }
    }

    var session: String? {
        guard case .actionItem(let task, _) = self, let session = task.fields.session,
              SessionReference(session).isActionable else { return nil }
        return session
    }

    func canSend(_ text: String) -> Bool {
        if case .actionItem = self { return true }
        return !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    @MainActor
    func prompt(_ text: String, usesReferences: Bool = true, contextNote: String? = nil,
                hasContextNote: Bool = false) -> String? {
        guard canSend(text) else { return nil }
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let reference: String
        switch self {
        case .vault: return text
        case .actionItem(let task, let dayFile):
            reference = ClaudeLauncher.launchPrompt(for: task, dayFile: dayFile, contextNote: contextNote,
                                                    usesReferences: usesReferences, hasContextNote: hasContextNote)
        case .meeting(_, let path), .note(_, let path):
            reference = "About: \(path)\nRead this file in this vault before you start."
        }
        return text.isEmpty ? reference : BoardPromptSender.prompt(note: text, context: reference)
    }
}
