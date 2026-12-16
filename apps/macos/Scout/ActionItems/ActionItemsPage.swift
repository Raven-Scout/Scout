import Foundation

/// What the Action Items page's List draws for one day's file, top to bottom.
/// The Board, its optional second view, is `ActionBoardColumn`'s.
///
/// It starts from the file's sections and moves rows so
/// that each item is on screen once, in the place that says what it needs:
///
/// - **Focus** shows Scout's picks, at most `focusLimit` of them, each as the
///   item's own row. A picked item leaves the section it was filed in.
/// - **Urgent**, when Focus holds a pick, is what is left of the urgent
///   items: it is titled "Also urgent" and starts folded.
/// - Items put off to a later day are gathered under one **Snoozed** line.
/// - Finished items are gathered under the **Done** line.
/// - **Inbox** and **Loose ends** keep the entries nobody closed yet.
///
/// A search cuts every section down to its matches. Built when the file, the
/// search or the sort changes, never on a plain body pass.
nonisolated struct ActionItemsPage: Equatable, Sendable {
    /// One line of the Focus section.
    enum FocusLine: Equatable, Sendable, Identifiable {
        /// One of Scout's picks: drawn as the item's own row, with the
        /// line's text as the reason it is on top today.
        case pick(number: Int?, why: String, taskID: UUID)
        /// A line that names no open item: drawn as text.
        case text(number: Int?, text: String, index: Int)

        var id: String {
            switch self {
            case .pick(_, _, let taskID): "pick-\(taskID.uuidString)"
            case .text(_, _, let index):  "text-\(index)"
            }
        }
    }

    /// How many of Scout's picks become rows. Lines past it stay text.
    static let focusLimit = 5
    static let snoozedSectionID = ActionItemsParser.stableID("section|synthesized-snoozed")
    static let doneSectionID = ActionItemsParser.stableID("section|synthesized-done")
    static let sideListTitles = ["Inbox", "Loose ends"]

    /// The sections in drawing order. One with nothing under its header is
    /// still here; `ListFolding.drawn` leaves it out.
    var sections: [ActionSection] = []
    var focusLines: [FocusLine] = []
    /// The section a moved row was filed in, for its stripe and for snooze.
    var kinds: [UUID: ActionSection.Kind] = [:]
    /// Where each item stands: yours, waiting, blocked, on hold, done.
    var states: [UUID: BoardState] = [:]
    /// The urgent section, when it is the remainder under Focus's picks.
    var alsoUrgent: UUID?

    // MARK: - Building

    static func build(
        sections source: [ActionSection],
        search: String = "",
        dismissed: Set<String> = [],
        sort: ActionItemsDisplay.Sort = .fileOrder,
        fileDate: Date,
        now: Date = Date(),
        calendar: Calendar = .current
    ) -> ActionItemsPage {
        let today = referenceDate(fileDate: fileDate, now: now, calendar: calendar)
        var page = ActionItemsPage()
        page.states = states(in: source, today: today)
        var sections = gatheringDone(source)
        sections = gatheringSnoozed(sections, today: today, kinds: &page.kinds)
        sections = pickingFocus(sections, page: &page)
        sections = sections.map { section in
            guard isSideList(section) else { return section }
            return section.with(bullets: section.bullets.filter { !dismissed.contains(SideEntry.parse($0).key) })
        }
        if sort != .fileOrder {
            let parents = ActionItemsArrangement.parents(in: source)
            sections = sections.map { section in
                guard section.kind != .focus, section.kind != .done else { return section }
                return section.with(tasks: ActionItemsArrangement.sorted(section.tasks, by: sort, parents: parents))
            }
        }
        let needle = search.trimmingCharacters(in: .whitespaces).lowercased()
        if !needle.isEmpty {
            sections = sections.map { searched($0, for: needle) }
            let kept = Set(sections.filter { $0.kind == .focus }.flatMap(\.tasks).map(\.id))
            page.focusLines = page.focusLines.filter { line in
                if case .pick(_, _, let id) = line { return kept.contains(id) }
                return false
            }
        }
        page.sections = sections
        return page
    }

    /// The moment snoozes are judged against. On today's file it is `now`. On
    /// an older file it is the last moment of that day, so the page shows the
    /// day as it stood: an item snoozed until the next day is still put off.
    static func referenceDate(fileDate: Date, now: Date, calendar: Calendar = .current) -> Date {
        if calendar.isDate(fileDate, inSameDayAs: now) { return now }
        let start = calendar.startOfDay(for: fileDate)
        return calendar.date(byAdding: DateComponents(day: 1, second: -1), to: start) ?? start
    }

    // MARK: - Reading

    /// Inbox and Loose ends: lists of entries, not of tasks.
    static func isSideList(_ section: ActionSection) -> Bool {
        sideListTitles.contains { SideEntry.section(section.title, isTitled: $0) }
    }

    /// The open entries of an Inbox or Loose ends section, as built.
    static func entries(in section: ActionSection) -> [SideEntry] {
        isSideList(section) ? section.bullets.map(SideEntry.parse) : []
    }

    /// The words on a section's header line.
    func title(for section: ActionSection) -> String {
        if section.id == alsoUrgent { return "Also urgent" }
        if BoardState.isParked(section) { return "Set aside" }
        // Without the count the file wrote after it ("Inbox (3)"): the page
        // counts what is left once closed entries are gone.
        if let name = Self.sideListTitles.first(where: { SideEntry.section(section.title, isTitled: $0) }) {
            return name
        }
        return section.title
    }

    /// Every item set aside in a section: its own rows and the ones the file
    /// keeps inside a closed block.
    static func allTasks(in section: ActionSection) -> [ActionTask] {
        section.tasks + section.collapsed.flatMap(\.tasks)
    }

    // MARK: - States

    static func states(in sections: [ActionSection], today: Date) -> [UUID: BoardState] {
        var openTags: Set<String> = []
        for section in sections where section.kind != .done {
            for task in allTasks(in: section) where !task.done {
                if let tag = task.shortPrefix { openTags.insert(tag.uppercased()) }
            }
        }
        var out: [UUID: BoardState] = [:]
        for section in sections {
            for task in allTasks(in: section) {
                var blockers = openTags
                if let own = task.shortPrefix { blockers.remove(own.uppercased()) }
                if let state = BoardState.of(task, in: section, today: today, openTags: blockers) {
                    out[task.id] = state
                }
            }
        }
        return out
    }

    // MARK: - Moving rows

    /// The sections whose rows are open work.
    private static let workKinds: Set<ActionSection.Kind> = [.urgent, .todo, .watching, .personal]

    /// A top-level row with the sub-rows under it, so a move never separates
    /// them.
    static func families(_ tasks: [ActionTask]) -> [[ActionTask]] {
        var out: [[ActionTask]] = []
        for task in tasks {
            if task.indentLevel > 0, !out.isEmpty {
                out[out.count - 1].append(task)
            } else {
                out.append([task])
            }
        }
        return out
    }

    /// Moves every finished task into the Done section, so the other sections
    /// hold open work only. A file without a Done section gets one at the end.
    static func gatheringDone(_ sections: [ActionSection]) -> [ActionSection] {
        var out: [ActionSection] = []
        var finished: [ActionTask] = []
        var doneIndex: Int?
        for section in sections {
            if section.kind == .done {
                doneIndex = out.count
                out.append(section)
            } else if workKinds.contains(section.kind) {
                finished += section.tasks.filter(\.done)
                out.append(section.with(tasks: section.tasks.filter { !$0.done }))
            } else {
                out.append(section)
            }
        }
        guard !finished.isEmpty else { return out }
        if let doneIndex {
            out[doneIndex] = out[doneIndex].with(tasks: out[doneIndex].tasks + finished)
        } else {
            out.append(ActionSection(
                id: doneSectionID, emoji: "", title: "Recently Completed", kind: .done,
                tasks: finished, bullets: [], tables: [], subheads: [], collapsed: []
            ))
        }
        return out
    }

    /// Moves every item put off past `today` under one Snoozed line, just
    /// above Done. An item set aside stays where it is.
    static func gatheringSnoozed(
        _ sections: [ActionSection], today: Date, kinds: inout [UUID: ActionSection.Kind]
    ) -> [ActionSection] {
        var out: [ActionSection] = []
        var snoozed: [ActionTask] = []
        for section in sections {
            guard takesPicks(section) else {
                out.append(section)
                continue
            }
            var kept: [ActionTask] = []
            for family in families(section.tasks) {
                if let until = family[0].snoozedUntil, until > today {
                    snoozed += family
                    for task in family { kinds[task.id] = section.kind }
                } else {
                    kept += family
                }
            }
            out.append(section.with(tasks: kept))
        }
        guard !snoozed.isEmpty else { return out }
        let line = ActionSection(
            id: snoozedSectionID, emoji: "", title: "Snoozed", kind: .neutral,
            tasks: snoozed, bullets: [], tables: [], subheads: [], collapsed: []
        )
        out.insert(line, at: out.firstIndex { $0.kind == .done } ?? out.count)
        return out
    }

    /// Whether a section's rows are open work Focus may pick from.
    private static func takesPicks(_ section: ActionSection) -> Bool {
        if section.id == snoozedSectionID || BoardState.isParked(section) || isSideList(section) { return false }
        return workKinds.contains(section.kind) || (section.kind == .neutral && !section.tasks.isEmpty)
    }

    private static let tagRe = try! NSRegularExpression(
        pattern: #"\[?#((?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{2,8})(?![A-Za-z0-9])\]?"#
    )

    /// The `#TAG`s a focus line names, in order, upper-cased.
    static func tags(in text: String) -> [String] {
        let ns = text as NSString
        return tagRe.matches(in: text, range: NSRange(location: 0, length: ns.length))
            .map { ns.substring(with: $0.range(at: 1)).uppercased() }
    }

    /// The line's text without the tag of the item it became.
    static func why(_ text: String, without tag: String) -> String {
        text.replacingOccurrences(
            of: #"\[?#"# + NSRegularExpression.escapedPattern(for: tag) + #"(?![A-Za-z0-9])\]?\s*"#,
            with: "", options: [.regularExpression, .caseInsensitive]
        )
        .trimmingCharacters(in: .whitespaces)
    }

    /// Turns Focus's lines into rows, numbered or not. A line that names an open item
    /// by its tag becomes that item's row, and the item leaves its own
    /// section, so it is on the page once. A line whose item is finished or
    /// snoozed is dropped. Any other line stays text.
    private static func pickingFocus(_ sections: [ActionSection], page: inout ActionItemsPage) -> [ActionSection] {
        guard let focusIndex = sections.firstIndex(where: { $0.kind == .focus }) else { return sections }
        var open: [String: (section: Int, family: [ActionTask])] = [:]
        var gone: Set<String> = []
        for (index, section) in sections.enumerated() {
            if section.kind == .done || section.id == snoozedSectionID {
                gone.formUnion(section.tasks.compactMap { $0.shortPrefix?.uppercased() })
            } else if takesPicks(section) {
                for family in families(section.tasks) {
                    guard let tag = family[0].shortPrefix?.uppercased(), family[0].indentLevel == 0 else { continue }
                    if open[tag] == nil { open[tag] = (index, family) }
                }
            }
        }

        var lines: [FocusLine] = []
        var picked: [ActionTask] = []
        var taken: [Int: Set<UUID>] = [:]
        var pickCount = 0
        for (index, bullet) in sections[focusIndex].bullets.enumerated() {
            let split = ActionItemsParser.focusOrdinal(bullet)
            let named = tags(in: split.text)
            if pickCount < focusLimit, let tag = named.first(where: { open[$0] != nil }), let found = open[tag] {
                open[tag] = nil
                pickCount += 1
                picked += found.family
                taken[found.section, default: []].formUnion(found.family.map(\.id))
                for task in found.family { page.kinds[task.id] = sections[found.section].kind }
                lines.append(.pick(number: split.number, why: why(split.text, without: tag), taskID: found.family[0].id))
            } else if !named.isEmpty, named.allSatisfy(gone.contains) {
                continue
            } else {
                lines.append(.text(number: split.number, text: split.text, index: index))
            }
        }
        page.focusLines = lines
        if pickCount > 0 { page.alsoUrgent = sections.first { $0.kind == .urgent }?.id }
        return sections.enumerated().map { index, section in
            // Every line dropped: Focus has nothing to show, so no header.
            if index == focusIndex { return section.with(tasks: picked, bullets: lines.isEmpty ? [] : nil) }
            guard let ids = taken[index] else { return section }
            return section.with(tasks: section.tasks.filter { !ids.contains($0.id) })
        }
    }

    // MARK: - Search

    /// `section` cut down to what matches. An archive block with no match
    /// drops out rather than sitting there empty.
    static func searched(_ section: ActionSection, for needle: String) -> ActionSection {
        guard !needle.isEmpty else { return section }
        let blocks: [ActionSection.CollapsedGroup] = section.collapsed.compactMap { group in
            let kept = group.tasks.filter { $0.matchesSearch(needle) }
            guard !kept.isEmpty else { return nil }
            return ActionSection.CollapsedGroup(
                id: group.id, summary: group.summary, tasks: kept, bullets: [], tables: group.tables)
        }
        var bullets = section.bullets
        if section.kind == .focus {
            bullets = []
        } else if isSideList(section) {
            bullets = bullets.filter { $0.lowercased().contains(needle) }
        }
        return section.with(
            tasks: section.tasks.filter { $0.matchesSearch(needle) }, bullets: bullets, collapsed: blocks)
    }
}

extension ActionSection {
    /// A copy with some of its content replaced.
    nonisolated func with(
        tasks: [ActionTask]? = nil, bullets: [String]? = nil, collapsed: [CollapsedGroup]? = nil
    ) -> ActionSection {
        ActionSection(
            id: id, emoji: emoji, title: title, kind: kind,
            tasks: tasks ?? self.tasks, bullets: bullets ?? self.bullets, tables: tables,
            subheads: subheads, collapsed: collapsed ?? self.collapsed, subheadLines: subheadLines
        )
    }
}
