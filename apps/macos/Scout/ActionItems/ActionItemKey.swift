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

nonisolated extension ActionItemKey {
    init(_ task: ActionTask, in sections: [ActionSection]) {
        let all = Self.everyTask(in: sections)
        let namesakes = Self.namesakes(of: task.matchableSubject, done: task.done, in: all)
        self.init(tag: task.shortPrefix, subject: task.matchableSubject,
                  place: namesakes.prefix { $0.task.id != task.id }.count,
                  done: task.done, namesakes: namesakes.count,
                  others: Self.namesakes(of: task.matchableSubject, done: !task.done, in: all).count)
    }

    /// Every task of the day: each section's tasks and its archive groups' (`collapsed`) tasks, Done
    /// included. Tag first; an untagged key by subject and place among its namesakes, and only while the
    /// day holds as many namesakes as when the key was made. Never a neighbour: nil instead. A sub-item
    /// (`indentLevel > 0`) has no page, so neither way finds one, tagged or not.
    func find(in sections: [ActionSection]) -> (task: ActionTask, section: ActionSection)? {
        if let tag { return Self.firstTopLevel(tagged: tag, in: sections) }
        let namesakes = Self.namesakes(of: subject, done: done, in: Self.everyTask(in: sections))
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
        let all = Self.everyTask(in: sections)
        let own = Self.namesakes(of: subject, done: done, in: all)
        let flipped = Self.namesakes(of: subject, done: !done, in: all)
        guard own.count == namesakes - 1, others == 0, flipped.count == 1 else { return nil }
        return ActionItemKey(flipped[0].task, in: sections)
    }

    /// The key of the action item tagged `tag` anywhere in the day (Done and archive groups included), or nil.
    /// A leading "#" is ignored; the tag is compared case-insensitively.
    /// A tag on a sub-item finds nothing: sub-items have no page.
    static func tagged(_ tag: String, in sections: [ActionSection]) -> ActionItemKey? {
        let wanted = tag.hasPrefix("#") ? String(tag.dropFirst()) : tag
        guard !wanted.isEmpty, let found = firstTopLevel(tagged: wanted, in: sections) else { return nil }
        return ActionItemKey(found.task, in: sections)
    }

    private static func firstTopLevel(tagged tag: String, in sections: [ActionSection])
        -> (task: ActionTask, section: ActionSection)? {
        everyTask(in: sections).first {
            $0.task.indentLevel == 0 && $0.task.shortPrefix?.caseInsensitiveCompare(tag) == .orderedSame
        }
    }

    /// The day's tasks in file order, each with the section it sits in. Sorted only when the sections are
    /// not in file order already (an archive group's lines can sit apart from its section's).
    private static func everyTask(in sections: [ActionSection]) -> [(task: ActionTask, section: ActionSection)] {
        let all: [(task: ActionTask, section: ActionSection)] = sections
            .flatMap { section in (section.tasks + section.collapsed.flatMap(\.tasks)).map { (task: $0, section: section) } }
        let inOrder = zip(all, all.dropFirst()).allSatisfy { $0.0.task.lineNumber <= $0.1.task.lineNumber }
        return inOrder ? all : all.sorted { $0.task.lineNumber < $1.task.lineNumber }
    }

    /// `all` is `everyTask(in:)`, worked out once per call by the caller.
    private static func namesakes(of subject: String, done: Bool, in all: [(task: ActionTask, section: ActionSection)])
        -> [(task: ActionTask, section: ActionSection)] {
        all.filter {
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

nonisolated enum BriefingLinkRoute {
    /// Where context notes live, vault-relative, with the trailing slash.
    private static let contextFolder = VaultLayout.contextNotesDir + "/"

    /// Where a note link opened from the Daily Briefing goes. A link to another action item's context note
    /// (`action-items/context/<TAG>`, with or without `.md`, a `|alias` or a `#heading`) is `.item` when the tag
    /// is in the day, else `.note(target)` (the note page then falls back to Obsidian: context notes are
    /// outside the knowledge-base index). A target whose last component is a date and that `resolveMeeting`
    /// finds (`MeetingsCatalog.resolve`, a few file checks, only for such a target) is `.meeting` under the
    /// file's vault-relative path, already resolved so the stack does not look it up again, and named by its
    /// series slug until the page reads the title. Any other target is `.note(target)`.
    ///
    /// `onPageOf`: the action item whose page the link is on. A link to its own context note (the engine writes
    /// one on the action item's line) is `.note(target)`: its page is the one showing.
    static func route(for target: String, in sections: [ActionSection], onPageOf current: ActionItemKey? = nil,
                      resolveMeeting: (String) -> String? = { _ in nil }) -> BriefingRoute {
        if let tag = contextNoteTag(target) {
            guard current?.tag.map({ $0.caseInsensitiveCompare(tag) != .orderedSame }) ?? true,
                  let key = ActionItemKey.tagged(tag, in: sections) else {
                return .note(target)
            }
            return .item(key)
        }
        if let slug = MeetingRef.seriesSlug(target), let path = resolveMeeting(target) {
            return .meeting(MeetingRef(target: path, name: slug, time: nil, status: nil, isResolved: true))
        }
        return .note(target)
    }

    /// "action-items/context/XI7391.md|why" -> "XI7391"; nil for any other target.
    static func contextNoteTag(_ target: String) -> String? {
        var path = Substring(target)
        if let bar = path.firstIndex(of: "|") { path = path[..<bar] }
        if let hash = path.firstIndex(of: "#") { path = path[..<hash] }
        var name = path.trimmingCharacters(in: .whitespaces)
        guard name.lowercased().hasPrefix(contextFolder) else { return nil }
        name = String(name.dropFirst(contextFolder.count))
        if name.lowercased().hasSuffix(".md") { name = String(name.dropLast(3)) }
        guard !name.isEmpty, !name.contains("/") else { return nil }
        return name
    }
}

/// Where the list's cursor goes when the last page closes.
nonisolated enum BriefingBackCursor {
    /// The row of the action item last shown (`item`) when the list shows it; else the row now in its place
    /// (`place`, its index among the shown rows before it left, as Done on its page takes it off the list),
    /// or the last row when the list got shorter. Nil when there is no row, or no place to go by.
    ///
    /// `closed`: Done or Snooze on its page closed it, so its own row never takes the cursor, even while it is
    /// still drawn (snoozed with its chip, or done with the Done section open): the row now in its place does.
    static func row(for item: UUID?, place: Int?, in rows: [UUID], closed: Bool = false) -> UUID? {
        if !closed, let item, rows.contains(item) { return item }
        let rows = closed ? rows.filter { $0 != item } : rows
        guard let place, !rows.isEmpty else { return nil }
        return rows[min(place, rows.count - 1)]
    }
}
