import Foundation

/// The notes an action item links to: from its own line and details, then from its context note.
nonisolated enum LinkedNotes {
    enum Place: Equatable, Sendable { case actionItem, contextNote }

    struct Entry: Equatable, Sendable, Identifiable {
        /// As written, alias dropped.
        let target: String
        /// The alias when there is one, else `BriefingBreadcrumb.noteName(target)`.
        let name: String
        let place: Place
        var id: String { LinkedNotes.noteKey(target) }
    }

    /// `[[...]]` from the subject, body and details (`TaskDetail.text`), then from the context note body;
    /// first seen wins, compared case-insensitively. Left out: targets starting with "#", ticket ids
    /// (`KBIndex.isTicketID`), targets already shown as an `.entity` reference in `task.deepLinks`, and the
    /// action item's own context note (the engine links it from the action item's line; its page shows it in
    /// the Context note box already).
    static func collect(task: ActionTask, contextNote: String?) -> [Entry] {
        var seen = Set<String>()
        for case .entity(let path, _) in task.deepLinks { seen.insert(noteKey(path)) }
        if let tag = task.shortPrefix { seen.insert(noteKey("\(VaultLayout.contextNotesDir)/\(tag)")) }
        var entries: [Entry] = []
        // Links inside code spans count, as they do for `Wikilink` everywhere else.
        func add(_ text: String, _ place: Place) {
            let ns = text as NSString
            for match in Wikilink.matches(in: text) {
                if match.range.location > 0, ns.substring(with: NSRange(location: match.range.location - 1, length: 1)) == "!" {
                    continue
                }
                let target = match.target.trimmingCharacters(in: .whitespacesAndNewlines)
                let key = noteKey(target)
                guard !target.hasPrefix("#"), !key.isEmpty, !KBIndex.isTicketID(notePart(target)), !isFile(key),
                      seen.insert(key).inserted else { continue }
                let alias = match.alias?.trimmingCharacters(in: .whitespacesAndNewlines)
                let name = (alias?.isEmpty == false ? alias : nil) ?? BriefingBreadcrumb.noteName(target)
                entries.append(Entry(target: target, name: name, place: place))
            }
        }
        for text in [task.subject, task.body] + task.details.map(\.text) { add(text, .actionItem) }
        if let contextNote { add(contextNote, .contextNote) }
        return entries
    }

    /// The note a target names: no `#heading`, no `.md`, trimmed, lower case.
    static func noteKey(_ target: String) -> String {
        var key = notePart(target).lowercased()
        if key.hasSuffix(".md") { key = String(key.dropLast(3)) }
        return key
    }

    /// The target without its `#heading`, trimmed, case kept.
    private static func notePart(_ target: String) -> String {
        var part = target.trimmingCharacters(in: .whitespacesAndNewlines)
        if let hash = part.firstIndex(of: "#") { part = String(part[..<hash]) }
        part = part.trimmingCharacters(in: .whitespacesAndNewlines)
        if part.lowercased().hasSuffix(".md") { part = String(part.dropLast(3)) }
        return part
    }

    private static let attachmentExtensions: Set<String> = [
        "png", "jpg", "jpeg", "gif", "svg", "webp", "heic", "pdf", "mp3", "m4a", "wav", "mp4", "mov",
        "csv", "xlsx", "docx", "pptx", "zip", "canvas", "base",
    ]

    /// A key ending in an attachment extension (`diagram.png`) is a file, not a note; any other dot is part of a name.
    private static func isFile(_ key: String) -> Bool {
        guard let dot = key.lastIndex(of: ".") else { return false }
        return attachmentExtensions.contains(String(key[key.index(after: dot)...]))
    }
}
