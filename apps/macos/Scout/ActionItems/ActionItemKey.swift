import Foundation

/// What identifies an action item across rewrites of the day file. Task ids encode a row's position, so a
/// line added above (a scheduled run, say) renumbers every row below it; a page open on an action item
/// keeps this key instead and finds the action item again on every reparse.
nonisolated struct ActionItemKey: Hashable, Sendable {
    /// The `[#TAG]`, compared case-insensitively.
    let tag: String?
    /// `ActionTask.matchableSubject`.
    let subject: String
    /// Among the day's untagged top-level lines with this subject, in file order.
    let place: Int
}

extension ActionItemKey {
    init(_ task: ActionTask, in sections: [ActionSection]) {
        tag = task.shortPrefix
        subject = task.matchableSubject
        place = Self.namesakes(of: task.matchableSubject, in: sections)
            .prefix { $0.id != task.id }
            .count
    }

    /// Every task of the day: each section's tasks and its archive groups' (`collapsed`) tasks, Done
    /// included. Tag first; an untagged key by subject and place, as `ActionItemsKeyboardContext.reconcile`
    /// does (a place past the last namesake takes the last one).
    func find(in sections: [ActionSection]) -> (task: ActionTask, section: ActionSection)? {
        let all = Self.everyTask(in: sections)
        if let tag {
            return all.first { $0.task.shortPrefix?.caseInsensitiveCompare(tag) == .orderedSame }
        }
        let namesakes = all.filter { Self.isNamesake($0.task, of: subject) }
        guard !namesakes.isEmpty else { return nil }
        return namesakes[min(place, namesakes.count - 1)]
    }

    /// The day's tasks in file order, each with the section it sits in.
    private static func everyTask(in sections: [ActionSection]) -> [(task: ActionTask, section: ActionSection)] {
        sections
            .flatMap { section in (section.tasks + section.collapsed.flatMap(\.tasks)).map { ($0, section) } }
            .sorted { $0.0.lineNumber < $1.0.lineNumber }
    }

    private static func isNamesake(_ task: ActionTask, of subject: String) -> Bool {
        task.shortPrefix == nil && task.indentLevel == 0 && task.matchableSubject == subject
    }

    private static func namesakes(of subject: String, in sections: [ActionSection]) -> [ActionTask] {
        everyTask(in: sections).map(\.task).filter { isNamesake($0, of: subject) }
    }
}

/// "k of N" and the previous and next action item, over the rows the list shows.
nonisolated enum BriefingPager {
    struct Position: Equatable {
        let index: Int
        let count: Int
        let previous: UUID?
        let next: UUID?
    }

    /// Over the rows the list shows (`navigableRows` ids); nil when the action item is not among them.
    static func position(of id: UUID, in shown: [UUID]) -> Position? {
        guard let index = shown.firstIndex(of: id) else { return nil }
        return Position(index: index, count: shown.count,
                        previous: index > 0 ? shown[index - 1] : nil,
                        next: index + 1 < shown.count ? shown[index + 1] : nil)
    }
}
