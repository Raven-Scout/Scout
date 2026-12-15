import Foundation

/// Which sections of the Action Items List are open.
///
/// The page opens short: Focus, Urgent and To Do are drawn, every other
/// section is one header line with its count, and a click on that line opens it. A
/// section with nothing under its header is not drawn at all. What the reader
/// asks for opens by itself: a search opens every section holding a match, a
/// section chip opens the sections it names, and a link to a row opens the
/// section the row is in (`open(_:)`).
///
/// A value in the page's state, not saved anywhere: leaving the page or
/// changing the day starts short again.
nonisolated struct ListFolding: Equatable, Sendable {
    /// What the reader is asking the list for right now.
    struct Ask: Equatable, Sendable {
        var search = ""
        /// The section chips picked; empty means none.
        var kinds: Set<ActionSection.Kind> = []

        var isSearching: Bool { !search.isEmpty }
    }

    /// Sections and archive blocks the reader opened by hand.
    private(set) var opened: Set<UUID> = []
    /// Ones the reader shut while `closedDuring` held them open. They stay
    /// shut only for that exact ask: a new search text opens every match
    /// again, so a match is never left hidden by an earlier click.
    private(set) var closed: Set<UUID> = []
    private(set) var closedDuring: Ask?

    // MARK: - Rules

    /// Focus, Urgent and To Do are the page itself and never fold. Nor does
    /// the one list that "One list" grouping merges the open sections into,
    /// which holds the urgent items.
    static func neverFolds(_ section: ActionSection) -> Bool {
        section.kind == .focus || section.kind == .urgent || section.kind == .todo
            || section.id == ActionItemsArrangement.mergedSectionID
    }

    /// Whether the List has anything to draw under this section's header.
    /// Pass the section as filtered: one whose tasks the search or the status
    /// filter all removed has nothing left, and gets no header.
    static func hasContent(_ section: ActionSection) -> Bool {
        let own: Bool
        switch section.kind {
        case .focus, .digest: own = !section.bullets.isEmpty
        case .meetings:       own = !section.tables.isEmpty
        default:              own = !section.tasks.isEmpty
        }
        return own || section.collapsed.contains { !$0.tasks.isEmpty || !$0.bullets.isEmpty || !$0.tables.isEmpty }
    }

    /// The sections the page draws, in order.
    static func drawn(_ sections: [ActionSection]) -> [ActionSection] {
        sections.filter(hasContent)
    }

    /// The number beside a section's title: its tasks, or its meetings.
    /// Focus and Digest are prose and carry none.
    static func count(in section: ActionSection) -> Int? {
        switch section.kind {
        case .focus, .digest:
            return nil
        case .meetings:
            let rows = section.tables.reduce(0) { $0 + $1.rows.count }
            return rows > 0 ? rows : nil
        default:
            return section.tasks.isEmpty ? nil : section.tasks.count
        }
    }

    /// Whether the ask opens this section by itself: a chip names its kind, or
    /// a search left a match in it. `section` is the filtered section, whose
    /// tasks are the matches.
    static func asksFor(_ section: ActionSection, _ ask: Ask) -> Bool {
        if ask.kinds.contains(section.kind) { return true }
        return ask.isSearching && (!section.tasks.isEmpty || section.collapsed.contains { !$0.tasks.isEmpty })
    }

    /// Whether any drawn section holds a task: false when a search matched
    /// nothing.
    static func holdsTasks(_ sections: [ActionSection]) -> Bool {
        sections.contains { !$0.tasks.isEmpty || $0.collapsed.contains { !$0.tasks.isEmpty } }
    }

    // MARK: - Reading

    func isOpen(_ section: ActionSection, ask: Ask = Ask()) -> Bool {
        Self.neverFolds(section) || isOpen(section.id, asked: Self.asksFor(section, ask), ask: ask)
    }

    /// An archive block inside a section: shut until clicked, open while a
    /// search has a match in it.
    func isOpen(_ group: ActionSection.CollapsedGroup, ask: Ask = Ask()) -> Bool {
        isOpen(group.id, asked: ask.isSearching && !group.tasks.isEmpty, ask: ask)
    }

    /// The drawn sections whose rows are on screen: what the arrow keys walk
    /// and what Select all may take.
    func openSections(in sections: [ActionSection], ask: Ask = Ask()) -> [ActionSection] {
        sections.filter { Self.hasContent($0) && isOpen($0, ask: ask) }
    }

    private func isOpen(_ id: UUID, asked: Bool, ask: Ask) -> Bool {
        guard asked else { return opened.contains(id) }
        return !(closedDuring == ask && closed.contains(id))
    }

    // MARK: - Changing

    /// A click on a section's header line.
    mutating func toggle(_ section: ActionSection, ask: Ask = Ask()) {
        guard !Self.neverFolds(section) else { return }
        toggle(section.id, asked: Self.asksFor(section, ask), ask: ask)
    }

    /// A click on an archive block's line.
    mutating func toggle(_ group: ActionSection.CollapsedGroup, ask: Ask = Ask()) {
        toggle(group.id, asked: ask.isSearching && !group.tasks.isEmpty, ask: ask)
    }

    /// Opens a section something points into (a link to one of its rows, a
    /// task reopened into it), whatever the reader did to it before.
    mutating func open(_ id: UUID) {
        opened.insert(id)
        closed.remove(id)
    }

    private mutating func toggle(_ id: UUID, asked: Bool, ask: Ask) {
        guard asked else {
            opened.formSymmetricDifference([id])
            return
        }
        if closedDuring != ask {
            closedDuring = ask
            closed = []
        }
        closed.formSymmetricDifference([id])
    }
}
