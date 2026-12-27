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

    /// Build columns from the (already consolidated + filtered) sections. Tasks
    /// are bucketed by `effectiveKind` so a task snoozed forward from an urgent
    /// section still lands in Urgent, and a finished one always lands in Done.
    /// Sub-tasks go where their parent goes, ticked or not: a column draws a
    /// sub-task under the card above it, so on its own it would look like
    /// another item's (#1083). Urgent/To Do/Watching/Done always appear
    /// (even when empty) to keep the board's structure stable; Personal appears
    /// only when it has tasks. `sort` orders each column, keeping sub-tasks
    /// with their parent (see `ActionItemsArrangement.sorted`).
    static func columns(
        from sections: [ActionSection],
        sort: ActionItemsDisplay.Sort = .fileOrder,
        parents: [UUID: UUID] = [:]
    ) -> [ActionBoardColumn] {
        var byKind: [ActionSection.Kind: [ActionTask]] = [:]
        for section in sections {
            for family in ActionItemsArrangement.families(section.tasks) {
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
}
