import Foundation

/// What identifies an action item across rewrites of the day file. Task ids encode a row's position, so a
/// line added above (a scheduled run, say) renumbers every row below it; a page open on an action item
/// keeps this key instead and finds the action item again on every reparse.
///
/// A tag names one action item. An untagged line is named by its subject among its namesakes (untagged
/// top-level lines with that subject and the same done state): its place among them, and how many there
/// were. When that count changes, which one is which can no longer be told, and the key finds nothing
/// rather than a neighbour (review of Task 3). An untagged indented sub-line has no page of its own: its
/// key counts no namesakes, so it finds nothing.
nonisolated struct ActionItemKey: Hashable, Sendable {
    /// The `[#TAG]`, compared case-insensitively.
    let tag: String?
    /// `ActionTask.matchableSubject`.
    let subject: String
    /// Among the day's untagged top-level lines with this subject and done state, in file order.
    let place: Int
    /// Whether the action item was done when the key was made. Untagged keys only.
    let done: Bool
    /// How many namesakes (same subject, same done state) the day held when the key was made. Untagged
    /// keys only.
    let namesakes: Int
    /// How many lines with this subject the day held in the other done state when the key was made, so
    /// `toggled(in:)` can tell its own Done or Reopen from a namesake that was there already. Untagged keys
    /// only.
    let others: Int

    init(tag: String?, subject: String, place: Int = 0, done: Bool = false, namesakes: Int = 1, others: Int = 0) {
        self.tag = tag
        self.subject = subject
        self.place = place
        self.done = done
        self.namesakes = namesakes
        self.others = others
    }
}

extension ActionItemKey {
    init(_ task: ActionTask, in sections: [ActionSection]) {
        let namesakes = Self.namesakes(of: task.matchableSubject, done: task.done, in: sections)
        self.init(tag: task.shortPrefix, subject: task.matchableSubject,
                  place: namesakes.prefix { $0.task.id != task.id }.count,
                  done: task.done, namesakes: namesakes.count,
                  others: Self.namesakes(of: task.matchableSubject, done: !task.done, in: sections).count)
    }

    /// Every task of the day: each section's tasks and its archive groups' (`collapsed`) tasks, Done
    /// included. Tag first; an untagged key by subject and place among its namesakes, and only while the
    /// day holds as many namesakes as when the key was made. Never a neighbour: nil instead.
    func find(in sections: [ActionSection]) -> (task: ActionTask, section: ActionSection)? {
        if let tag {
            return Self.everyTask(in: sections)
                .first { $0.task.shortPrefix?.caseInsensitiveCompare(tag) == .orderedSame }
        }
        let namesakes = Self.namesakes(of: subject, done: done, in: sections)
        guard namesakes.count == self.namesakes, place < namesakes.count else { return nil }
        return namesakes[place]
    }

    /// The key after the page's own Done or Reopen of this action item, read from the day as reparsed.
    /// Call it only after that write was submitted successfully. A tag is unchanged.
    ///
    /// An untagged action item is followed only when the write plainly landed: its own state lost exactly
    /// one namesake and the other state gained one, which had none before, so the new one is this action
    /// item. Otherwise nil: the write did not land (the key still finds the action item), or which line it
    /// moved can't be told. On nil the caller keeps its key, and the page shows the action item, or the
    /// gone state when the key no longer finds it; never a namesake.
    func toggled(in sections: [ActionSection]) -> ActionItemKey? {
        guard tag == nil else { return self }
        let own = Self.namesakes(of: subject, done: done, in: sections)
        let flipped = Self.namesakes(of: subject, done: !done, in: sections)
        guard own.count == namesakes - 1, others == 0, flipped.count == 1 else { return nil }
        return ActionItemKey(flipped[0].task, in: sections)
    }

    /// The day's tasks in file order, each with the section it sits in.
    private static func everyTask(in sections: [ActionSection]) -> [(task: ActionTask, section: ActionSection)] {
        sections
            .flatMap { section in (section.tasks + section.collapsed.flatMap(\.tasks)).map { ($0, section) } }
            .sorted { $0.0.lineNumber < $1.0.lineNumber }
    }

    private static func namesakes(of subject: String, done: Bool, in sections: [ActionSection])
        -> [(task: ActionTask, section: ActionSection)] {
        everyTask(in: sections).filter {
            $0.task.shortPrefix == nil && $0.task.indentLevel == 0 && $0.task.done == done
                && $0.task.matchableSubject == subject
        }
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
