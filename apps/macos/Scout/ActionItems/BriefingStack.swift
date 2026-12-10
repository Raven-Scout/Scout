import Foundation

/// A page the Daily Briefing opens over its list.
nonisolated enum BriefingRoute: Hashable, Sendable {
    case item(ActionItemKey)
    /// A wikilink target or a vault-relative path, resolved by the note page.
    case note(String)
    /// A rail meeting row's prep note, drawn by the note page.
    case prep(note: String, meeting: String)
    case digest

    /// A prep note's meeting, which its page is titled with.
    var meeting: String? {
        if case .prep(_, let meeting) = self { return meeting }
        return nil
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
    mutating func push(_ route: BriefingRoute, resolve: (ActionItemKey) -> UUID? = { _ in nil }) {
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

    /// "Daily Briefing", then per route: an item adds its section title, then its title; a note its name;
    /// a prep note `meetingsTitle` (the rail card's title, "Meetings today" or "Meetings on 8 Dec"; not a
    /// link), then the meeting's name; the digest "Scout Digest".
    /// The section and "Meetings today" say where the first page came from, so only the first page adds
    /// them, as the prototype's trail does. The last crumb is never a link.
    static func crumbs(_ path: [BriefingRoute], meetingsTitle: String = "Meetings today",
                       itemTitle: (ActionItemKey) -> (section: String, title: String)?) -> [Crumb] {
        var crumbs = [Crumb(label: "Daily Briefing", target: .list)]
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
            case .prep(_, let meeting):
                if depth == 0 { crumbs.append(Crumb(label: meetingsTitle, target: nil)) }
                crumbs.append(Crumb(label: meeting, target: target))
            case .digest:
                crumbs.append(Crumb(label: "Scout Digest", target: target))
            }
        }
        return crumbs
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
