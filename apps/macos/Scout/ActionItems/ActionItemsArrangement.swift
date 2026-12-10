import Foundation

/// The sort the display profile asks for, applied inside each section of the
/// Action Items page (`ActionItemsPage.build`).
nonisolated enum ActionItemsArrangement {
    /// Each sub-task's parent in the source file: the nearest task above it, in
    /// the same section or archive group, with a smaller indent. Built from the
    /// parsed document before rows are moved or searched, so neither can
    /// change who a sub-task belongs to.
    static func parents(in sections: [ActionSection]) -> [UUID: UUID] {
        var out: [UUID: UUID] = [:]
        for section in sections {
            for list in [section.tasks] + section.collapsed.map(\.tasks) {
                var stack: [ActionTask] = []
                for task in list {
                    while let last = stack.last, last.indentLevel >= task.indentLevel { stack.removeLast() }
                    if task.indentLevel > 0, let parent = stack.last { out[task.id] = parent.id }
                    stack.append(task)
                }
            }
        }
        return out
    }

    /// Stable sort that moves a top-level task together with its sub-tasks.
    /// A sub-task joins the block in front of it only when that block holds its
    /// parent; otherwise it is a block of its own. Ties keep file order.
    static func sorted(_ tasks: [ActionTask], by sort: ActionItemsDisplay.Sort, parents: [UUID: UUID]) -> [ActionTask] {
        guard sort != .fileOrder, tasks.count > 1 else { return tasks }
        var blocks: [[ActionTask]] = []
        var members: [Set<UUID>] = []
        for task in tasks {
            if task.indentLevel > 0, let parent = parents[task.id], let last = members.indices.last,
               members[last].contains(parent) {
                blocks[last].append(task)
                members[last].insert(task.id)
            } else {
                blocks.append([task])
                members.append([task.id])
            }
        }
        return blocks.enumerated()
            .sorted { a, b in
                switch compare(a.element[0], b.element[0], by: sort) {
                case .orderedAscending:  return true
                case .orderedDescending: return false
                case .orderedSame:       return a.offset < b.offset
                }
            }
            .flatMap(\.element)
    }

    private static func compare(_ a: ActionTask, _ b: ActionTask, by sort: ActionItemsDisplay.Sort) -> ComparisonResult {
        switch sort {
        case .fileOrder:    return .orderedSame
        case .alphabetical: return a.plainSubject.localizedStandardCompare(b.plainSubject)
        }
    }
}
