import Foundation

/// Sections the list has no row for.
///
/// A heading outside the contract parses as `.neutral`. When it holds action items it is a section like any
/// other. When it holds only bullets or a table, the page has no row to draw for it, so these go into one
/// folded block at the end of the list instead of being dropped. So do the contract's own neutral sections
/// (Parked, Run notes) when they hold notes but no action item.
nonisolated enum ExtraSections {
    /// Titles of the contract's sections that parse as `.neutral`. With action items they are list sections;
    /// with only notes they go to the block; with nothing at all they are left out (`ListFolding.drawn`).
    static let standardNeutralTitles = ["parked", "run notes"]

    /// Splits a day's sections: `extra` are `.neutral` sections with no action items and no archive the list
    /// draws, whose title is outside the contract or which hold notes (bullets, a table or `### ` headings);
    /// everything else stays in `main`, in file order.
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
        // An archive group the list draws keeps the section in the list, where its block is.
        let archived = section.collapsed.contains { !$0.tasks.isEmpty || !$0.bullets.isEmpty || !$0.tables.isEmpty }
        guard section.kind == .neutral, section.tasks.isEmpty, !archived else { return false }
        let title = section.title.lowercased()
        let standard = standardNeutralTitles.contains { title.contains($0) }
        return !standard || hasNotes(section)
    }

    private static func hasNotes(_ section: ActionSection) -> Bool {
        !section.bullets.isEmpty || !section.tables.isEmpty || !section.subheads.isEmpty
    }

    /// One line the block draws for a section.
    enum Line: Equatable, Sendable {
        case subhead(String)
        case text(String)
    }

    /// What the block draws for a section, in file order: its bullets and prose, with each `### ` heading
    /// above the lines under it. A section without headings is its bullets.
    static func lines(of section: ActionSection) -> [Line] {
        guard !section.subheads.isEmpty else { return section.bullets.map(Line.text) }
        var lines: [Line] = []
        if let lead = section.lead { lines += lead.components(separatedBy: "\n").map(Line.text) }
        for group in section.bulletGroups {
            if let subhead = group.subhead { lines.append(.subhead(subhead)) }
            lines += group.bullets.map(Line.text)
        }
        return lines
    }
}
