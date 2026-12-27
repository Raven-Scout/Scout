import Foundation

/// One column of the Action Items status board (issue #15). A presentation-only
/// bucketing of the already-parsed sections by status — no new data model.
nonisolated struct ActionBoardColumn: Identifiable, Equatable, Sendable {
    let kind: ActionSection.Kind
    let title: String
    let tasks: [ActionTask]

    var id: String { kind.rawValue }
    /// Open sub-tasks of finished items. They stay in Done with their parent,
    /// but they aren't done.
    var openSubtasks: Int { kind == .done ? tasks.filter { $0.indentLevel > 0 && !$0.done }.count : 0 }
    /// What the column's header counts.
    var count: Int { tasks.count - openSubtasks }

    /// Status kinds that map onto board columns, in display order. The board is
    /// a status view, so the non-status sections (focus/meetings/digest/neutral)
    /// stay List-only and aren't represented here.
    private static let order: [(kind: ActionSection.Kind, title: String)] = [
        (.urgent,   "Urgent"),
        (.todo,     "To Do"),
        (.watching, "Watching"),
        (.personal, "Personal"),
        (.done,     "Done"),
    ]

    /// The board for one day's file: its own sections, not the List's page,
    /// which moves Focus's picks and the snoozed items out of them. Items set
    /// aside stay in the List. A search leaves only its matches, each with the
    /// rest of its family: a sub-task is nothing without the item it is under.
    static func board(
        from source: [ActionSection],
        search: String = "",
        sort: ActionItemsDisplay.Sort = .fileOrder
    ) -> [ActionBoardColumn] {
        let needle = search.trimmingCharacters(in: .whitespaces).lowercased()
        var sections = source.filter { !BoardState.isParked($0) }
        if !needle.isEmpty {
            sections = sections.map { section in
                section.with(tasks: ActionItemsPage.families(section.tasks)
                    .filter { $0.contains { $0.matchesSearch(needle) } }
                    .flatMap { $0 })
            }
        }
        return columns(from: sections, sort: sort)
    }

    /// Build columns from the sections. Tasks are bucketed by `effectiveKind`
    /// so a task snoozed forward from an urgent section still lands in Urgent,
    /// and a finished one always lands in Done. Sub-tasks go where their
    /// parent goes, ticked or not: a column draws a sub-task under the card
    /// above it, so on its own it would look like another item's.
    /// Urgent/To Do/Watching/Done
    /// always appear (even when empty) to keep the board's structure stable;
    /// Personal appears only when it has tasks. `sort` orders each column,
    /// keeping sub-tasks with their parent (see `ActionItemsArrangement.sorted`).
    static func columns(
        from sections: [ActionSection],
        sort: ActionItemsDisplay.Sort = .fileOrder
    ) -> [ActionBoardColumn] {
        let parents = sort == .fileOrder ? [:] : ActionItemsArrangement.parents(in: sections)
        var byKind: [ActionSection.Kind: [ActionTask]] = [:]
        for section in sections {
            for family in ActionItemsPage.families(section.tasks) {
                let kind = family[0].snoozedFromKind ?? section.kind
                guard order.contains(where: { $0.kind == kind }) else { continue }
                let finished = family[0].done || section.kind == .done
                byKind[finished ? .done : kind, default: []] += family
            }
        }

        return order.compactMap { entry in
            let tasks = byKind[entry.kind] ?? []
            if entry.kind == .personal && tasks.isEmpty { return nil }
            return ActionBoardColumn(
                kind: entry.kind, title: entry.title,
                tasks: ActionItemsArrangement.sorted(tasks, by: sort, parents: parents)
            )
        }
    }

    /// Where a reopened task lands on the board: its column and row, so the
    /// caller can grow that column's window to the row.
    static func reopened(
        in columns: [ActionBoardColumn], subject: String, shortPrefix: String?
    ) -> (kind: ActionSection.Kind, index: Int)? {
        for column in columns where column.kind != .done {
            if let index = ActionItemsLayout.reopenedRow(in: column.tasks, subject: subject, shortPrefix: shortPrefix) {
                return (column.kind, index)
            }
        }
        return nil
    }
}

/// The item whose details are open over the board.
///
/// `id` is the panel's, not the task's: a task's id encodes its row's position,
/// so any write to the file can change it, and the panel (with a half-typed
/// comment in it) must stay up and keep following the same item.
nonisolated struct OpenBoardItem: Identifiable, Equatable, Sendable {
    let id = UUID()
    private(set) var task: ActionTask
    private(set) var column: ActionBoardColumn
    /// The tags of the items with this one's title when last looked at: for an
    /// untagged item, one of those is another item, never this one tagged.
    private(set) var namesakes: Set<String> = []

    init(task: ActionTask, column: ActionBoardColumn) {
        self.task = task
        self.column = column
    }

    private init(task: ActionTask, column: ActionBoardColumn, in columns: [ActionBoardColumn]) {
        self.init(task: task, column: column)
        namesakes = Self.taggedNamesakes(of: task, in: columns)
    }

    /// The item a card shows, in `columns`: pass the board without its search,
    /// so the panel follows the item whatever the search is.
    init?(taskID: UUID, in columns: [ActionBoardColumn]) {
        for column in columns {
            if let task = column.tasks.first(where: { $0.id == taskID }) {
                self.init(task: task, column: column, in: columns)
                return
            }
        }
        return nil
    }

    /// The item tagged `[#tag]`, for a reference to it.
    init?(tag: String, in columns: [ActionBoardColumn]) {
        let wanted = tag.lowercased()
        for column in columns {
            if let task = column.tasks.first(where: { $0.indentLevel == 0 && $0.shortPrefix?.lowercased() == wanted }) {
                self.init(task: task, column: column, in: columns)
                return
            }
        }
        return nil
    }

    private static func taggedNamesakes(of task: ActionTask, in columns: [ActionBoardColumn]) -> Set<String> {
        Set(columns.flatMap(\.tasks).compactMap { row in
            row.matchableSubject == task.matchableSubject ? row.shortPrefix : nil
        })
    }

    /// The same item after the file changed, or nil when it is gone: by its
    /// `[#TAG]` when it has one, else by its row while that still holds the
    /// same title, else by its title when only one item has it.
    ///
    /// An untagged item with no untagged namesake left may have been given its
    /// tag (a run's end tags the items that lack one): then it is the newly
    /// tagged item with its title, on its row, or the only one. Its comment
    /// draft went there too (`CommentDraftStore.reconcile`).
    func followed(in columns: [ActionBoardColumn]) -> OpenBoardItem? {
        let rows = columns.flatMap { column in column.tasks.map { (task: $0, column: column) } }
        let found: (task: ActionTask, column: ActionBoardColumn)?
        if let tag = task.shortPrefix {
            found = rows.first { $0.task.id == task.id && $0.task.shortPrefix == tag }
                ?? rows.first { $0.task.shortPrefix == tag }
        } else {
            let namesakes = rows.filter { $0.task.shortPrefix == nil && $0.task.matchableSubject == task.matchableSubject }
            if namesakes.isEmpty {
                let tagged = rows.filter { row in
                    row.task.matchableSubject == task.matchableSubject
                        && row.task.shortPrefix.map { !self.namesakes.contains($0) } == true
                }
                found = tagged.first { $0.task.id == task.id } ?? (tagged.count == 1 ? tagged[0] : nil)
            } else {
                found = namesakes.first { $0.task.id == task.id } ?? (namesakes.count == 1 ? namesakes[0] : nil)
            }
        }
        guard let found else { return nil }
        var next = self
        next.task = found.task
        next.column = found.column
        next.namesakes = Self.taggedNamesakes(of: found.task, in: columns)
        return next
    }

    /// The rows nested under the item, drawn under it in the panel.
    var subtasks: [ActionTask] {
        guard let start = column.tasks.firstIndex(where: { $0.id == task.id }) else { return [] }
        return Array(column.tasks[(start + 1)...].prefix { $0.indentLevel > task.indentLevel })
    }

    /// Whether the item or one of its sub-tasks is the row `op` is for, in a
    /// state the engine would look for. A tag finds exactly its own row. A
    /// title is matched by part of it among the open rows (the finished ones
    /// to reopen), so a row in the other state would leave only others to hit.
    func holdsTarget(of op: WriteOp) -> Bool {
        ([task] + subtasks).contains { row in
            guard row.isTarget(of: op) else { return false }
            if row.shortPrefix != nil { return true }
            if case .reopen = op { return row.done }
            return !row.done
        }
    }

    /// Done and Snooze finish with the item, so the panel closes; after a
    /// comment or a reopen there is more to do here.
    static func closes(after op: WriteOp) -> Bool {
        switch op {
        case .markDone, .snooze: true
        case .addComment, .deleteComment, .editComment, .reopen: false
        }
    }
}

nonisolated extension ActionTask {
    /// Whether `op`, built from a card, is for this row.
    func isTarget(of op: WriteOp) -> Bool {
        if let tag = op.shortPrefix { return shortPrefix == tag }
        return shortPrefix == nil && matchableSubject == op.subject
    }
}
