import Foundation

/// Which sections of the Action Items page are open.
///
/// The page opens short: Focus is drawn, Urgent is drawn unless Focus already
/// holds Scout's picks, and every other section is one header line with its
/// count; a click on that line, or Return with the line current, opens it. A
/// section with nothing under its header is not drawn at all. What the reader
/// asks for opens by itself: a search opens every section holding a match,
/// and a link to a row opens the section the row is in (`open(_:)`).
///
/// A value in the page's state, not saved anywhere: leaving the page or
/// changing the day starts short again.
nonisolated struct ListFolding: Equatable, Sendable {
    /// What the reader is asking the list for right now.
    struct Ask: Equatable, Sendable {
        var search = ""

        var isSearching: Bool { !search.isEmpty }
    }

    /// Sections and archive blocks the reader opened by hand.
    private(set) var opened: Set<UUID> = []
    /// Ones the reader shut while `closedDuring` held them open. They stay
    /// shut only for that exact ask: a new search text opens every match
    /// again, so a match is never left hidden by an earlier click.
    private(set) var closed: Set<UUID> = []
    private(set) var closedDuring: Ask?
    /// The urgent section while it is "Also urgent", the items left once
    /// Focus has taken Scout's picks (`ActionItemsPage.alsoUrgent`). It folds
    /// like any other section then.
    var alsoUrgent: UUID?

    // MARK: - Rules

    /// Focus is the page itself and never folds. Nor does Urgent on a day
    /// when Focus has no picks to show first.
    func neverFolds(_ section: ActionSection) -> Bool {
        section.kind == .focus || (section.kind == .urgent && section.id != alsoUrgent)
    }

    /// Whether the page has anything to draw under this section's header.
    /// Pass the section as built: one whose rows a search all removed has
    /// nothing left, and gets no header.
    static func hasContent(_ section: ActionSection) -> Bool {
        let own: Bool
        switch section.kind {
        case .focus:    own = !section.bullets.isEmpty || !section.tasks.isEmpty
        case .digest:   own = !section.bullets.isEmpty
        case .meetings: own = !section.tables.isEmpty
        default:        own = !section.tasks.isEmpty || (ActionItemsPage.isSideList(section) && !section.bullets.isEmpty)
        }
        return own || section.collapsed.contains { !$0.tasks.isEmpty || !$0.bullets.isEmpty || !$0.tables.isEmpty }
    }

    /// The sections the page draws, in order.
    static func drawn(_ sections: [ActionSection]) -> [ActionSection] {
        sections.filter(hasContent)
    }

    /// The number beside a section's title: its tasks, its entries, or its
    /// meetings. Focus and Digest are prose and carry none. A set-aside
    /// section counts the items the file keeps inside closed blocks too:
    /// they are what its "Review the oldest" pass walks.
    static func count(in section: ActionSection) -> Int? {
        let count: Int
        switch section.kind {
        case .focus, .digest:
            return nil
        case .meetings:
            count = section.tables.reduce(0) { $0 + $1.rows.count }
        default:
            if ActionItemsPage.isSideList(section) {
                count = section.bullets.count + section.tasks.count
            } else if BoardState.isParked(section) {
                count = ActionItemsPage.allTasks(in: section).count
            } else {
                count = section.tasks.count
            }
        }
        return count > 0 ? count : nil
    }

    /// Whether the ask opens this section by itself: a search left a match in
    /// it. `section` is the section as built, whose rows are the matches.
    static func asksFor(_ section: ActionSection, _ ask: Ask) -> Bool {
        ask.isSearching && holdsRows(section)
    }

    /// Whether any drawn section holds a row: false when a search matched
    /// nothing.
    static func holdsTasks(_ sections: [ActionSection]) -> Bool {
        sections.contains(where: holdsRows)
    }

    private static func holdsRows(_ section: ActionSection) -> Bool {
        !section.tasks.isEmpty || section.collapsed.contains { !$0.tasks.isEmpty }
            || (ActionItemsPage.isSideList(section) && !section.bullets.isEmpty)
    }

    // MARK: - Reading

    func isOpen(_ section: ActionSection, ask: Ask = Ask()) -> Bool {
        neverFolds(section) || isOpen(section.id, asked: Self.asksFor(section, ask), ask: ask)
    }

    /// An archive block inside a section: shut until clicked, open while a
    /// search has a match in it.
    func isOpen(_ group: ActionSection.CollapsedGroup, ask: Ask = Ask()) -> Bool {
        isOpen(group.id, asked: ask.isSearching && !group.tasks.isEmpty, ask: ask)
    }

    /// The drawn sections whose rows are on screen: what Select all may take.
    func openSections(in sections: [ActionSection], ask: Ask = Ask()) -> [ActionSection] {
        sections.filter { Self.hasContent($0) && isOpen($0, ask: ask) }
    }

    private func isOpen(_ id: UUID, asked: Bool, ask: Ask) -> Bool {
        guard asked else { return opened.contains(id) }
        return !(closedDuring == ask && closed.contains(id))
    }

    // MARK: - Changing

    /// A click on a section's header line, or Return with it current.
    mutating func toggle(_ section: ActionSection, ask: Ask = Ask()) {
        guard !neverFolds(section) else { return }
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
