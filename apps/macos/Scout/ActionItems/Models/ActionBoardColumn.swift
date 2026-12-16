import Foundation

/// One column of the Action Items status board (issue #15). A presentation-only
/// bucketing of the already-parsed sections by status — no new data model.
nonisolated struct ActionBoardColumn: Identifiable, Equatable, Sendable {
    let kind: ActionSection.Kind
    let title: String
    let tasks: [ActionTask]

    var id: String { kind.rawValue }
    var count: Int { tasks.count }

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
    /// aside stay in the List. A search leaves only its matches.
    static func board(
        from source: [ActionSection],
        search: String = "",
        sort: ActionItemsDisplay.Sort = .fileOrder
    ) -> [ActionBoardColumn] {
        let needle = search.trimmingCharacters(in: .whitespaces).lowercased()
        var sections = source.filter { !BoardState.isParked($0) }
        if !needle.isEmpty {
            sections = sections.map { $0.with(tasks: $0.tasks.filter { $0.matchesSearch(needle) }) }
        }
        return columns(from: sections, sort: sort, parents: ActionItemsArrangement.parents(in: source))
    }

    /// Build columns from the sections. Tasks are bucketed by `effectiveKind`
    /// so a task snoozed forward from an urgent section still lands in Urgent,
    /// and a finished one always lands in Done. Urgent/To Do/Watching/Done
    /// always appear (even when empty) to keep the board's structure stable;
    /// Personal appears only when it has tasks. `sort` orders each column,
    /// keeping sub-tasks with their parent (see `ActionItemsArrangement.sorted`).
    static func columns(
        from sections: [ActionSection],
        sort: ActionItemsDisplay.Sort = .fileOrder,
        parents: [UUID: UUID] = [:]
    ) -> [ActionBoardColumn] {
        var byKind: [ActionSection.Kind: [ActionTask]] = [:]
        for section in sections {
            for task in section.tasks {
                let kind = task.snoozedFromKind ?? section.kind
                guard order.contains(where: { $0.kind == kind }) else { continue }
                let finished = task.done || section.kind == .done
                byKind[finished ? .done : kind, default: []].append(task)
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

    init(task: ActionTask, column: ActionBoardColumn) {
        self.task = task
        self.column = column
    }

    /// The item tagged `[#tag]`, for a reference to it.
    init?(tag: String, in columns: [ActionBoardColumn]) {
        let wanted = tag.lowercased()
        for column in columns {
            if let task = column.tasks.first(where: { $0.indentLevel == 0 && $0.shortPrefix?.lowercased() == wanted }) {
                self.init(task: task, column: column)
                return
            }
        }
        return nil
    }

    /// The same item after the file changed, or nil when it is gone: by its
    /// `[#TAG]` when it has one, else by its row while that still holds the
    /// same title, else by its title when only one item has it.
    func followed(in columns: [ActionBoardColumn]) -> OpenBoardItem? {
        let rows = columns.flatMap { column in column.tasks.map { (task: $0, column: column) } }
        let found: (task: ActionTask, column: ActionBoardColumn)?
        if let tag = task.shortPrefix {
            found = rows.first { $0.task.id == task.id && $0.task.shortPrefix == tag }
                ?? rows.first { $0.task.shortPrefix == tag }
        } else {
            let namesakes = rows.filter { $0.task.shortPrefix == nil && $0.task.matchableSubject == task.matchableSubject }
            found = namesakes.first { $0.task.id == task.id } ?? (namesakes.count == 1 ? namesakes[0] : nil)
        }
        guard let found else { return nil }
        var next = self
        next.task = found.task
        next.column = found.column
        return next
    }

    /// The rows nested under the item, drawn under it in the panel.
    var subtasks: [ActionTask] {
        guard let start = column.tasks.firstIndex(where: { $0.id == task.id }) else { return [] }
        return Array(column.tasks[(start + 1)...].prefix { $0.indentLevel > task.indentLevel })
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
