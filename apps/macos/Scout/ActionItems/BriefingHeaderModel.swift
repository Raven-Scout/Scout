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
    /// The most height collapsing gives the list: the open header plus the filter row, less the one-row
    /// header. Measured (`PageLayoutTests.collapsingGivesBackNoMoreThanTheBound`): 81 pt on a 1059 pt page
    /// and 123 pt on the 849 pt page at the minimum window (controls under the title) at the Standard text
    /// size; 145 pt on both at Largest. 200 pt covers them with room for a longer day or status line. A
    /// bound, not a measurement taken at run time, so it never feeds back into layout.
    static let headerGivesBack: CGFloat = 200
    /// Space between the title and the controls when they share a row.
    static let rowSpacing: CGFloat = 16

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

    /// The fold a scroll of the list leaves. While the reader is searching (the field has the keys, or holds
    /// text) the header stays as it is: a search that shortens the list clamps its offset, and opening the
    /// header then would move the field under the reader's typing.
    static func collapsedAfterScroll(was: Bool, offset: CGFloat, contentHeight: CGFloat, viewportHeight: CGFloat,
                                     searching: Bool) -> Bool {
        if searching { return was }
        if was { return isCollapsed(was: true, offset: offset) }
        return canCollapse(contentHeight: contentHeight, viewportHeight: viewportHeight)
            && isCollapsed(was: false, offset: offset)
    }

    /// Whether the controls sit beside the title, or under it on a page too narrow for both. Collapsed, they
    /// always share the row and the day gives way.
    static func controlsBeside(titleWidth: CGFloat, controlsWidth: CGFloat, available: CGFloat,
                               collapsed: Bool) -> Bool {
        collapsed || titleWidth + rowSpacing + controlsWidth <= available
    }

    /// "Tuesday, December 8"
    static func dayTitle(_ day: Date, calendar: Calendar, locale: Locale) -> String {
        day.formatted(Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
            .weekday(.wide).month(.wide).day())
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
        var gregorian = Calendar(identifier: .gregorian)
        gregorian.timeZone = calendar.timeZone
        let week = iso.component(.weekOfYear, from: day)
        let quarter = (gregorian.component(.month, from: day) - 1) / 3 + 1
        var parts = [which, "Week \(week)", "Q\(quarter)"]
        if let fileModified {
            let time = Date.VerbatimFormatStyle(
                format: "\(hour: .twoDigits(clock: .twentyFourHour, hourCycle: .zeroBased)):\(minute: .twoDigits)",
                locale: locale, timeZone: calendar.timeZone, calendar: gregorian)
            parts.append("updated \(fileModified.formatted(time))")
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

    /// The `obsidian://` link that opens the day file at its path in the vault, as the Knowledge Base page's
    /// "Open in Obsidian" does (`LinkSchemePolicy.obsidianOpenURL`).
    static func obsidianURL(of file: URL, in vault: URL) -> URL? {
        let path = file.standardizedFileURL.path
        let root = vault.standardizedFileURL.path + "/"
        return LinkSchemePolicy.obsidianOpenURL(
            file: path.hasPrefix(root) ? String(path.dropFirst(root.count)) : file.lastPathComponent)
    }
}
