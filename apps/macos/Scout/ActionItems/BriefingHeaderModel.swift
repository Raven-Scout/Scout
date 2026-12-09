import CoreGraphics
import Foundation

/// What the Daily Briefing's own header shows, and when it folds to one row.
///
/// The header collapses once the list is scrolled past `collapseAfter` and opens again only above
/// `expandBefore`, so a scroll that stops between the two never flips it back and forth.
nonisolated enum BriefingHeaderModel {
    /// List scrolled further than this: collapse.
    static let collapseAfter: CGFloat = 70
    /// List scrolled back above this: expand.
    static let expandBefore: CGFloat = 8
    /// The most height collapsing gives the list: the status line, the filter row and the smaller title,
    /// with room for the largest text size. A bound, not a measurement, so it never feeds back into layout.
    static let headerGivesBack: CGFloat = 200

    static func isCollapsed(was: Bool, offset: CGFloat) -> Bool {
        was ? offset >= expandBefore : offset > collapseAfter
    }

    /// Whether the list is long enough to collapse the header over. Collapsing gives the list
    /// `headerGivesBack` more height, which shortens how far it can scroll by as much; only a list that can
    /// still scroll past `collapseAfter` after that may collapse, so collapsing cannot clamp the offset back
    /// under `expandBefore` and open the header again.
    static func canCollapse(contentHeight: CGFloat, viewportHeight: CGFloat) -> Bool {
        contentHeight - viewportHeight > collapseAfter + headerGivesBack
    }

    /// "Tuesday, December 8"
    static func dayTitle(_ day: Date, calendar: Calendar, locale: Locale) -> String {
        let fmt = DateFormatter()
        fmt.calendar = calendar
        fmt.locale = locale
        fmt.timeZone = calendar.timeZone
        fmt.dateFormat = "EEEE, MMMM d"
        return fmt.string(from: day)
    }

    /// "Today · Week 50 · Q4 · updated 07:30" / "Earlier day · Week 50 · Q4 · updated 19:06"
    static func statusLine(day: Date, today: Date, fileModified: Date?, calendar: Calendar, locale: Locale) -> String {
        let which: String
        if calendar.isDate(day, inSameDayAs: today) {
            which = "Today"
        } else {
            which = day < today ? "Earlier day" : "Later day"
        }
        var iso = Calendar(identifier: .iso8601)
        iso.timeZone = calendar.timeZone
        let week = iso.component(.weekOfYear, from: day)
        let quarter = (calendar.component(.month, from: day) - 1) / 3 + 1
        var parts = [which, "Week \(week)", "Q\(quarter)"]
        if let fileModified {
            let fmt = DateFormatter()
            fmt.calendar = calendar
            fmt.locale = locale
            fmt.timeZone = calendar.timeZone
            fmt.dateFormat = "HH:mm"
            parts.append("updated \(fmt.string(from: fileModified))")
        }
        return parts.joined(separator: " · ")
    }

    /// Names of the filters that are not at their default, for the chip in the collapsed header.
    /// Workstreams draws no filter row and applies neither filter, so there only the view is named.
    static func activeFilters(_ filter: ActionItemsFilter, view: ActionItemsViewMode) -> [String] {
        if view == .topics { return [view.displayName] }
        var names: [String] = []
        if filter.status != ActionItemsFilter.default.status { names.append(filter.status.title) }
        names += ActionItemsFilter.kindOptions.filter { filter.kinds.contains($0.kind) }.map { $0.label }
        if view != .default { names.append(view.displayName) }
        return names
    }

    /// The day file's path inside the vault, for "Open in Knowledge Base"; the file name when it lies
    /// outside the vault.
    static func vaultPath(of file: URL, in vault: URL) -> String {
        let path = file.standardizedFileURL.path
        let root = vault.standardizedFileURL.path + "/"
        return path.hasPrefix(root) ? String(path.dropFirst(root.count)) : file.lastPathComponent
    }
}
