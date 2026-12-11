import Foundation

/// What a change was, for counting a week's changes: the split the page's weeks show.
nonisolated enum ChangeGroup: Int, CaseIterable, Equatable, Sendable, Comparable {
    /// Scout changed its instructions or its way of working: what the owner will notice.
    case works
    /// The scripts that run Scout and check its own work.
    case scripts
    /// Notes moved or renamed in the knowledge base.
    case notes
    /// An update of Scout itself.
    case updates
    /// Made in one of the owner's own sessions.
    case yours

    static func < (a: ChangeGroup, b: ChangeGroup) -> Bool { a.rawValue < b.rawValue }

    /// Which group a change is counted in. Who made it wins over what it touched: an update or one of the owner's
    /// own edits is that, whatever files it changed.
    static func of(_ row: ChangeRow) -> ChangeGroup {
        if ChangeDescription.isUpdate(row) { return .updates }
        if ChangeDescription.isOwners(row) { return .yours }
        switch row.kind {
        case "driver": return .scripts
        case "kb-structure": return .notes
        default: return .works
        }
    }

    /// The group's heading over its rows: "How Scout works for you (3)".
    func heading(_ count: Int) -> String {
        switch self {
        case .works: return "How Scout works for you (\(count))"
        case .scripts: return "Its own scripts and checks (\(count))"
        case .notes: return "Tidying notes (\(count))"
        case .updates: return "Updates of Scout (\(count))"
        case .yours: return "Edits made in your own sessions (\(count))"
        }
    }

    /// The group counted in a line: "3 fixes to its own scripts and checks".
    func counted(_ count: Int) -> String {
        switch self {
        case .works: return "\(count) to how Scout works for you"
        case .scripts: return count == 1 ? "1 fix to its own scripts and checks" : "\(count) fixes to its own scripts and checks"
        case .notes: return count == 1 ? "1 note tidied" : "\(count) notes tidied"
        case .updates: return count == 1 ? "1 update of Scout" : "\(count) updates of Scout"
        case .yours: return count == 1 ? "1 edit made in your own sessions" : "\(count) edits made in your own sessions"
        }
    }
}

/// Seven local days of changes. Week 0 ends on the anchor day (normally today), week 1 is the seven days before it,
/// and so on, so "this week" is the same seven days the engine's digest covers.
nonisolated struct ChangeWeek: Equatable, Sendable, Identifiable {
    /// 0 for this week, 1 for the one before, …
    let index: Int
    /// The start of the week's first day, in the reader's calendar.
    let first: Date
    /// The start of the week's last day.
    let last: Date
    /// The week's changes, newest first.
    let rows: [ChangeRow]

    var id: Int { index }

    /// The week's changes by group, groups in their fixed order, empty groups left out.
    var groups: [ChangeWeekGroup] {
        let split = Dictionary(grouping: rows, by: ChangeGroup.of)
        return ChangeGroup.allCases.compactMap { group in split[group].map { ChangeWeekGroup(group: group, rows: $0) } }
    }

    func count(_ group: ChangeGroup) -> Int { rows.filter { ChangeGroup.of($0) == group }.count }
}

/// One group of a week's changes, newest first.
nonisolated struct ChangeWeekGroup: Equatable, Sendable, Identifiable {
    let group: ChangeGroup
    let rows: [ChangeRow]
    var id: ChangeGroup { group }
}

/// One line of the history: a week with changes, or a stretch of weeks with none.
nonisolated enum HistoryLine: Equatable, Sendable, Identifiable {
    case week(ChangeWeek)
    /// Weeks `newest` through `oldest` (indexes) in which nothing changed.
    case quiet(newest: Int, oldest: Int, first: Date, last: Date)

    var id: String {
        switch self {
        case .week(let week): return "week-\(week.index)"
        case .quiet(let newest, let oldest, _, _): return "quiet-\(newest)-\(oldest)"
        }
    }
}

/// Splits the change list into weeks. Pure: the anchor day and the calendar come in as values.
nonisolated enum ChangeWeeks {

    /// The day "this week" ends on: the last day the engine's digest covers, else `now`. Using the digest's day keeps
    /// "This week" and the history on the same seven days as the engine's own counts, even on a snapshot read
    /// before midnight and shown after it.
    static func anchor(digestDays: [String], now: Date, calendar: Calendar) -> Date {
        if let last = digestDays.last, let day = day(last, calendar: calendar) { return day }
        return calendar.startOfDay(for: now)
    }

    /// Which week a moment falls in: whole local days back from the anchor day, seven to a week. A moment after the
    /// anchor day (a clock ahead of the engine's) is this week.
    static func index(of date: Date, anchor: Date, calendar: Calendar) -> Int {
        let from = calendar.startOfDay(for: date), to = calendar.startOfDay(for: anchor)
        let days = calendar.dateComponents([.day], from: from, to: to).day ?? 0
        return max(0, days) / 7
    }

    /// The weeks that hold at least one change, newest first; each week's rows newest first.
    static func weeks(_ rows: [ChangeRow], anchor: Date, calendar: Calendar) -> [ChangeWeek] {
        let byWeek = Dictionary(grouping: newestFirst(rows)) { index(of: $0.ts, anchor: anchor, calendar: calendar) }
        return byWeek.keys.sorted().map { index in
            let span = bounds(index, anchor: anchor, calendar: calendar)
            return ChangeWeek(index: index, first: span.first, last: span.last, rows: byWeek[index] ?? [])
        }
    }

    /// This week, empty when nothing changed in it.
    static func thisWeek(_ rows: [ChangeRow], anchor: Date, calendar: Calendar) -> ChangeWeek {
        if let week = weeks(rows, anchor: anchor, calendar: calendar).first(where: { $0.index == 0 }) { return week }
        let span = bounds(0, anchor: anchor, calendar: calendar)
        return ChangeWeek(index: 0, first: span.first, last: span.last, rows: [])
    }

    /// Newest first; ties keep the engine's order.
    static func newestFirst(_ rows: [ChangeRow]) -> [ChangeRow] {
        rows.enumerated().sorted { a, b in
            a.element.ts != b.element.ts ? a.element.ts > b.element.ts : a.offset < b.offset
        }.map(\.element)
    }

    /// The history under "This week": every week from last week back to the oldest change, newest first. A run of
    /// weeks with nothing in them is one quiet line, so a gap is said once, not week by week.
    static func history(_ rows: [ChangeRow], anchor: Date, calendar: Calendar) -> [HistoryLine] {
        let earlier = weeks(rows, anchor: anchor, calendar: calendar).filter { $0.index > 0 }
        var lines: [HistoryLine] = []
        var next = 1
        for week in earlier {
            // A gap before the newest week with changes is said too: "nothing last week" is news.
            if week.index > next {
                let newest = bounds(next, anchor: anchor, calendar: calendar)
                let oldest = bounds(week.index - 1, anchor: anchor, calendar: calendar)
                lines.append(.quiet(newest: next, oldest: week.index - 1, first: oldest.first, last: newest.last))
            }
            lines.append(.week(week))
            next = week.index + 1
        }
        return lines
    }

    /// The first and last day of week `index`.
    static func bounds(_ index: Int, anchor: Date, calendar: Calendar) -> (first: Date, last: Date) {
        let end = calendar.startOfDay(for: anchor)
        let last = calendar.date(byAdding: .day, value: -7 * index, to: end) ?? end
        let first = calendar.date(byAdding: .day, value: -6, to: last) ?? last
        return (first, last)
    }

    // MARK: - Words

    /// "Nov 26 to Dec 2", "Dec 3 to 9" within one month, with a year on a day that is not in the anchor's year.
    static func span(first: Date, last: Date, anchor: Date, calendar: Calendar) -> String {
        let start = FlaggedEdits.day(first, now: anchor, calendar: calendar)
        let sameMonth = calendar.isDate(first, equalTo: last, toGranularity: .month)
        if sameMonth, calendar.isDate(last, equalTo: anchor, toGranularity: .year) {
            return "\(start) to \(calendar.component(.day, from: last))"
        }
        return "\(start) to \(FlaggedEdits.day(last, now: anchor, calendar: calendar))"
    }

    /// "8 changes · 1 to how Scout works for you": the total, then the change the owner notices most when there is
    /// one, else the week's largest group.
    static func countLine(_ week: ChangeWeek) -> String {
        let total = "\(week.rows.count) \(week.rows.count == 1 ? "change" : "changes")"
        let works = week.count(.works)
        if works > 0 { return "\(total) · \(ChangeGroup.works.counted(works))" }
        guard let biggest = week.groups.max(by: { $0.rows.count < $1.rows.count || ($0.rows.count == $1.rows.count && $0.group > $1.group) })
        else { return total }
        return "\(total) · \(biggest.group.counted(biggest.rows.count))"
    }

    /// The quiet line: "Nov 12 to 25: no changes".
    static func quietLine(first: Date, last: Date, anchor: Date, calendar: Calendar) -> String {
        "\(span(first: first, last: last, anchor: anchor, calendar: calendar)): no changes"
    }

    /// `YYYY-MM-DD` as the start of that day in the calendar's own time zone, never leniently.
    static func day(_ raw: String, calendar: Calendar) -> Date? {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.dateFormat = "yyyy-MM-dd"
        formatter.isLenient = false
        return formatter.date(from: raw).map(calendar.startOfDay(for:))
    }
}
