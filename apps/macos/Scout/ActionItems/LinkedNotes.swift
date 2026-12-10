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
    /// (`KBIndex.isTicketID`), and targets already shown as an `.entity` reference in `task.deepLinks`.
    static func collect(task: ActionTask, contextNote: String?) -> [Entry] {
        var seen = Set<String>()
        for case .entity(let path, _) in task.deepLinks { seen.insert(noteKey(path)) }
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
                guard !target.hasPrefix("#"), !key.isEmpty, !KBIndex.isTicketID(target), !isFile(key),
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
        var key = target.trimmingCharacters(in: .whitespacesAndNewlines)
        if let hash = key.firstIndex(of: "#") { key = String(key[..<hash]) }
        key = key.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if key.hasSuffix(".md") { key = String(key.dropLast(3)) }
        return key
    }

    /// A key that still ends in an extension is an attachment (`diagram.png`), not a note.
    private static func isFile(_ key: String) -> Bool {
        key.range(of: #"\.[a-z0-9]{1,5}$"#, options: .regularExpression) != nil
    }
}
