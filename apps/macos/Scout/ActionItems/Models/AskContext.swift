import Foundation

/// The global Ask bar's presentation and prompt, independent of the view and launcher.
nonisolated enum AskContext: Equatable, Sendable {
    case vault
    case actionItem(task: ActionTask, dayFile: String?)
    case meeting(title: String, path: String)
    case note(title: String, path: String)
    /// One of Scout's questions: the vault-relative file it sits in, its line there when the marker is still
    /// in the file, and the question as the page shows it. Never the passage around it: Claude reads the file.
    case question(file: String, line: Int?, question: String)

    enum DraftKey: Hashable, Sendable {
        case vault
        case actionItem(String, String?)
        case file(String)
        case question(String, String)
    }

    var draftKey: DraftKey {
        switch self {
        case .vault: .vault
        case .actionItem(let task, let dayFile): .actionItem(task.shortPrefix ?? task.id.uuidString, dayFile)
        case .meeting(_, let path), .note(_, let path): .file(path)
        case .question(let file, _, let question): .question(file, question)
        }
    }

    var chip: String? {
        switch self {
        case .vault: nil
        case .actionItem(let task, _): task.shortPrefix.map { "#\($0)" }
        case .meeting(let title, _), .note(let title, _): title
        case .question: "this question"
        }
    }

    var placeholder: String {
        switch self {
        case .vault: "Ask Claude about anything in your vault"
        case .actionItem: "Ask or tell Claude what to do with this action item"
        case .meeting: "Ask Claude about this meeting"
        case .note: "Ask Claude about this note"
        case .question: "Ask Claude about this question"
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

    /// Pasted for a session that can't read the vault, in place of a local-only file's text.
    static let localOnlyNotice = "[Not included: this file is local-only, so its text stays on this Mac.]"

    /// `isLocalOnly` answers for a vault-relative path (`KBPrivacyLabelService.isLocalOnly`, which fails
    /// closed). A Chat (`usesReferences` false) stores what it is sent in the owner's Claude account, off
    /// this Mac, so a local-only note or meeting (privacy spec §4.3) is named there, never pasted.
    @MainActor
    func launchPrompt(_ text: String, scoutDirectory: URL, usesReferences: Bool,
                      isLocalOnly: @MainActor (String) async -> Bool) async -> String? {
        guard canSend(text) else { return nil }
        switch self {
        case .actionItem(let task, _):
            let note = await TaskContextNote.launchContext(tag: task.shortPrefix, scoutDirectory: scoutDirectory,
                                                          usesReferences: usesReferences)
            return prompt(text, usesReferences: usesReferences, contextNote: note.body, hasContextNote: note.exists)
        case .meeting(_, let path), .note(_, let path), .question(let path, _, _):
            if usesReferences { return prompt(text) }
            if await isLocalOnly(path) { return prompt(text, usesReferences: false, fileContents: Self.localOnlyNotice) }
            let contents = await Task.detached(priority: .userInitiated) { () -> String? in
                guard case .found(let file) = BriefingNoteFile.read(target: path, scoutDirectory: scoutDirectory)
                else { return nil }
                let limit = 16_000
                let excerpt = file.text.prefix(limit)
                if excerpt.endIndex == file.text.endIndex { return file.text }
                return String(excerpt) + "\n[File truncated after \(limit) characters.]"
            }.value
            return prompt(text, usesReferences: false, fileContents: contents)
        case .vault: return prompt(text)
        }
    }

    @MainActor
    func prompt(_ text: String, usesReferences: Bool = true, contextNote: String? = nil,
                hasContextNote: Bool = false, fileContents: String? = nil) -> String? {
        guard canSend(text) else { return nil }
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let reference: String
        switch self {
        case .vault: return text
        case .actionItem(let task, let dayFile):
            reference = ClaudeLauncher.launchPrompt(for: task, dayFile: dayFile, contextNote: contextNote,
                                                    usesReferences: usesReferences, hasContextNote: hasContextNote)
        case .meeting(_, let path), .note(_, let path):
            let details = usesReferences ? "Read this file in this vault before you start."
                                         : (fileContents ?? "[File contents unavailable.]")
            reference = "About: \(path)\n\(details)"
        case .question(let file, let line, let question):
            let place = line.map { "\(file), line \($0)" } ?? file
            let details = usesReferences ? "Read this file in this vault before you start."
                                         : (fileContents ?? "[File contents unavailable.]")
            reference = "About a question Scout left in: \(place)\nThe question: \(question)\n\(details)"
        }
        return text.isEmpty ? reference : BoardPromptSender.prompt(note: text, context: reference)
    }
}
