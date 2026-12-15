import Foundation

/// A page the Daily Briefing opens over its list.
nonisolated enum BriefingRoute: Hashable, Sendable {
    case item(ActionItemKey)
    /// A wikilink target or a vault-relative path, resolved by the note page.
    case note(String)
    /// A meeting file: a rail row's Prep link, or a link to a dated meeting file.
    case meeting(MeetingRef)
    case digest
    /// One of Scout's questions, by its id (`Question.id`).
    case question(String)

    /// A meeting under its one target (`MeetingRef.resolved(by:)`); any other route as it is.
    func resolvingMeeting(_ resolve: (String) -> String?) -> BriefingRoute {
        if case .meeting(let ref) = self { return .meeting(ref.resolved(by: resolve)) }
        return self
    }
}

/// The pages open over the Daily Briefing list, bottom first. Empty: the list shows.
nonisolated struct BriefingStack: Equatable {
    private(set) var path: [BriefingRoute] = []
    /// One per page of `path`: which drawn page it is. A new page gets a new one; a route that only follows
    /// the same action item (an untagged key made again after its own Reopen) keeps it, so the page is not
    /// drawn again and keeps its scroll, its keys and its open boxes.
    private(set) var pageIDs: [Int] = []
    private var lastID = 0

    var top: BriefingRoute? { path.last }
    /// The drawn page on top (`.id` of the page slot).
    var topID: Int? { pageIDs.last }

    /// "k of N" with the previous and next action item: only on an action item page opened from the list,
    /// as the prototype's trail does. An action item reached from a note has no place in the list's order.
    var showsPager: Bool {
        guard path.count == 1, case .item = top else { return false }
        return true
    }

    /// Opens `route` over the current page; nothing when it is the current page already. Only the top is
    /// checked: action items A and B that link each other grow the stack A, B, A, and Back walks it in that
    /// order, as a browser's history does. Two action item keys are one page when `resolve` finds the same
    /// action item for both: a key compares by value, counts taken when it was made included, so a key made
    /// before a reparse differs from a fresh one for the same action item (review of Task 3).
    ///
    /// A meeting is first put under its one target (`resolveMeeting`, `MeetingsCatalog.resolve`): every way in
    /// (a rail row, a link in any form, the starting route) passes here, so one file is one route. A meeting
    /// already anywhere on the stack is gone back to, never stacked again: one file is never two pages with two
    /// editors. That includes one opened before a run wrote its file: an entry not resolved yet is looked up
    /// again (once per such entry, only on a click) and, when it is this file, it is gone back to and takes the
    /// file's path in place, keeping its page id, so the page and its drafts stay (`renormalise`).
    ///
    /// Going back drops the pages above it with their drafts: a draft lives only while its page is on the stack
    /// (`PageDrafts`).
    mutating func push(_ route: BriefingRoute, resolve: (ActionItemKey) -> UUID? = { _ in nil },
                       resolveMeeting: (String) -> String? = { _ in nil }) {
        let route = route.resolvingMeeting(resolveMeeting)
        if case .meeting(let meeting) = route,
           let open = openPage(of: meeting, resolveMeeting: resolveMeeting) {
            back(to: open)
            if meeting.isResolved { renormalise(meetingAt: open, to: meeting.target) }
            return
        }
        guard route != top else { return }
        if case .item(let new) = route, case .item(let current)? = top,
           let id = resolve(new), id == resolve(current) {
            return
        }
        path.append(route)
        pageIDs.append(nextID())
    }

    /// Swaps the current page for `route` (the pager); on an empty stack, opens it. `samePage`: `route` names
    /// the action item already shown, so its drawn page stays.
    mutating func replaceTop(_ route: BriefingRoute, samePage: Bool = false) {
        if path.isEmpty {
            path = [route]
            pageIDs = [nextID()]
        } else {
            path[path.count - 1] = route
            if !samePage { pageIDs[pageIDs.count - 1] = nextID() }
        }
    }

    mutating func back() {
        if !path.isEmpty {
            path.removeLast()
            pageIDs.removeLast()
        }
    }

    /// Keeps `path[0...depth]`.
    mutating func back(to depth: Int) {
        guard depth >= 0, depth < path.count else { return }
        path.removeSubrange((depth + 1)...)
        pageIDs.removeSubrange((depth + 1)...)
    }

    /// The meeting at `depth` under its file's vault-relative path `target` (`MeetingsCatalog.resolve`), its
    /// page kept: for a page whose file appeared while it was open. Nothing when `depth` holds no meeting or
    /// it has that target already. Its drafts follow it (`PageDrafts.follow`).
    mutating func renormalise(meetingAt depth: Int, to target: String) {
        guard path.indices.contains(depth), case .meeting(let meeting) = path[depth],
              !(meeting.isResolved && meeting.target == target) else { return }
        path[depth] = .meeting(meeting.retargeted(to: target))
    }

    /// Whether the page shown changed from `old` to `new` with a page still shown, so the page slot's holder
    /// takes the keys until the new page does (`ActionItemsView.stackChanged`).
    static func handsKeysToHolder(from old: BriefingStack, to new: BriefingStack) -> Bool {
        old.top != nil && new.top != nil && old.topID != new.topID
    }

    /// Where `meeting` is open on the stack: an entry with its target, or one not resolved yet that resolves to
    /// it now. Nil when it is not open.
    private func openPage(of meeting: MeetingRef, resolveMeeting: (String) -> String?) -> Int? {
        path.indices.first { depth in
            guard case .meeting(let open) = path[depth] else { return false }
            if open == meeting { return true }
            guard meeting.isResolved, !open.isResolved, open.date != nil,
                  let found = resolveMeeting(open.target) else { return false }
            return found.lowercased() == meeting.target.lowercased()
        }
    }

    mutating func popToList() {
        path = []
        pageIDs = []
    }

    private mutating func nextID() -> Int {
        lastID += 1
        return lastID
    }
}

/// The breadcrumb over a page: where it sits under the Daily Briefing, and which crumbs go back.
nonisolated enum BriefingBreadcrumb {
    struct Crumb: Equatable {
        enum Target: Equatable { case list, depth(Int) }
        let label: String
        /// nil: not a link (a section label, the current page).
        let target: Target?
    }

    /// Where the pages were opened from: the first crumb, a link back to it.
    enum Root: Equatable {
        case dailyBriefing, meetings, questions

        var label: String {
            switch self {
            case .dailyBriefing: "Daily Briefing"
            case .meetings: "Meetings"
            case .questions: "Questions"
            }
        }
    }

    /// The Daily Briefing's block of open questions: the crumb of a question opened from it.
    static let askingBlock = "Scout is asking"
    /// A question the list no longer holds.
    static let goneQuestion = "Question"

    /// The root, then per route: an item adds its section title, then its title; a note its name; the digest
    /// "Scout Digest"; a question its text (`questionTitle`, by id; "Question" once the list no longer holds it),
    /// after "Scout is asking" when it is the first page and was opened from the Daily Briefing, whose block has
    /// that name (from the Questions page the root already says where it came from); a meeting, as the
    /// prototype's `crumbs()`:
    /// - first on the stack, from the Daily Briefing: a meeting of `today` adds "Meetings today", then its name;
    ///   a meeting of another day its name, then `dayLabel(date)`;
    /// - first on the stack, from Meetings: its name, then "Today" or `dayLabel(date)`;
    /// - deeper (opened from a link on another page), or a meeting whose target names no date: its name.
    ///
    /// The section, "Scout is asking", "Meetings today" and a meeting's name before its day say where the first page came from,
    /// so only the first page adds them, and they are never links. The last crumb is never a link.
    ///
    /// A meeting's name is its file's title once its page has read the file (`meetingTitle`, by depth), else the
    /// name it was opened with (a rail row's, or the slug of a link).
    static func crumbs(_ path: [BriefingRoute], root: Root = .dailyBriefing, today: String? = nil,
                       dayLabel: (String) -> String = { $0 },
                       meetingTitle: (Int) -> String? = { _ in nil },
                       questionTitle: (String) -> String? = { _ in nil },
                       itemTitle: (ActionItemKey) -> (section: String, title: String)?) -> [Crumb] {
        var crumbs = [Crumb(label: root.label, target: .list)]
        for (depth, route) in path.enumerated() {
            let target: Crumb.Target? = depth == path.count - 1 ? nil : .depth(depth)
            switch route {
            case .item(let key):
                let titled = itemTitle(key)
                if depth == 0, let section = titled?.section {
                    crumbs.append(Crumb(label: section, target: nil))
                }
                crumbs.append(Crumb(label: titled?.title ?? key.subject, target: target))
            case .note(let note):
                crumbs.append(Crumb(label: noteName(note), target: target))
            case .meeting(let meeting):
                let name = meetingTitle(depth).flatMap { $0.isEmpty ? nil : $0 } ?? meeting.name
                guard depth == 0, let date = meeting.date else {
                    crumbs.append(Crumb(label: name, target: target))
                    continue
                }
                let isToday = date == today
                switch root {
                case .dailyBriefing where isToday:
                    crumbs.append(Crumb(label: "Meetings today", target: nil))
                    crumbs.append(Crumb(label: name, target: target))
                case .dailyBriefing, .meetings, .questions:
                    crumbs.append(Crumb(label: name, target: nil))
                    crumbs.append(Crumb(label: isToday ? "Today" : dayLabel(date), target: target))
                }
            case .digest:
                crumbs.append(Crumb(label: "Scout Digest", target: target))
            case .question(let id):
                if depth == 0, root == .dailyBriefing {
                    crumbs.append(Crumb(label: askingBlock, target: nil))
                }
                let title = questionTitle(id).flatMap { $0.isEmpty ? nil : $0 }
                crumbs.append(Crumb(label: title ?? goneQuestion, target: target))
            }
        }
        return crumbs
    }

    /// A meeting's day for its crumb: "Mon, Dec 7" for en_US ("EEEMMMd", in the reader's locale). A string that
    /// is not a `yyyy-MM-dd` day comes back as it is.
    @MainActor
    static func meetingDay(_ date: String, calendar: Calendar, locale: Locale) -> String {
        guard let day = ActionItemsDay.date(fromStem: date, timeZone: calendar.timeZone) else { return date }
        return PageDates.template("EEEMMMd", day, calendar: calendar, locale: locale)
    }

    /// "people/priya#Role" -> "priya"; "Platform auth.md" -> "Platform auth".
    static func noteName(_ target: String) -> String {
        var name = target
        if let hash = name.firstIndex(of: "#") { name = String(name[..<hash]) }
        if let slash = name.lastIndex(of: "/") { name = String(name[name.index(after: slash)...]) }
        if name.lowercased().hasSuffix(".md") { name = String(name.dropLast(3)) }
        return name
    }
}
