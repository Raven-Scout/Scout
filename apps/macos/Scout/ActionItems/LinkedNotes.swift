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
        var id: String { target.lowercased() }
    }

    /// `[[...]]` from the subject, body and details (`TaskDetail.text`), then from the context note body;
    /// first seen wins, compared case-insensitively. Left out: targets starting with "#", ticket ids
    /// (`KBIndex.isTicketID`), and targets already shown as an `.entity` reference in `task.deepLinks`.
    static func collect(task: ActionTask, contextNote: String?) -> [Entry] {
        var shown = Set<String>()
        for case .entity(let path, _) in task.deepLinks { shown.insert(path.lowercased()) }
        var seen = shown
        var entries: [Entry] = []
        func add(_ text: String, _ place: Place) {
            for match in Wikilink.matches(in: text) {
                let target = match.target.trimmingCharacters(in: .whitespaces)
                guard !target.isEmpty, !target.hasPrefix("#"), !KBIndex.isTicketID(target),
                      seen.insert(target.lowercased()).inserted else { continue }
                let alias = match.alias?.trimmingCharacters(in: .whitespaces)
                let name = (alias?.isEmpty == false ? alias : nil) ?? BriefingBreadcrumb.noteName(target)
                entries.append(Entry(target: target, name: name, place: place))
            }
        }
        for text in [task.subject, task.body] + task.details.map(\.text) { add(text, .actionItem) }
        if let contextNote { add(contextNote, .contextNote) }
        return entries
    }
}
