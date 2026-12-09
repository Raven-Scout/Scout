import Foundation

/// Sections a run added that the contract does not define.
///
/// A heading outside the contract parses as `.neutral`. When it holds action items it is a section like any
/// other. When it holds only bullets or a table, the page has no row to draw for it, so these go into one
/// folded block at the end of the list instead of being dropped.
nonisolated enum ExtraSections {
    /// Titles of the contract's sections that parse as `.neutral` and still belong in the main list.
    static let standardNeutralTitles = ["parked", "run notes"]

    /// Splits a day's sections: `extra` are `.neutral` sections with no action items, no archive group and
    /// a title outside the contract; everything else stays in `main`, in file order.
    static func split(_ sections: [ActionSection]) -> (main: [ActionSection], extra: [ActionSection]) {
        var main: [ActionSection] = []
        var extra: [ActionSection] = []
        for section in sections {
            if isExtra(section) { extra.append(section) } else { main.append(section) }
        }
        return (main, extra)
    }

    /// `arranged` without the `extra` sections, matched by id. Classify the document as parsed, then use
    /// this on what the page arranged: a status filter or search can empty a section's tasks, and the
    /// merged "Open" section is built after parsing, so neither may be classified from the arranged list.
    static func removing(_ extra: [ActionSection], from arranged: [ActionSection]) -> [ActionSection] {
        let ids = Set(extra.map(\.id))
        return arranged.filter { !ids.contains($0.id) }
    }

    private static func isExtra(_ section: ActionSection) -> Bool {
        guard section.kind == .neutral, section.tasks.isEmpty, section.collapsed.isEmpty else { return false }
        let title = section.title.lowercased()
        return !standardNeutralTitles.contains { title.contains($0) }
    }
}
