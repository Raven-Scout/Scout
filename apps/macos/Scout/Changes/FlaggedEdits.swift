import Foundation

/// The run commits the engine flagged as changing a rule or setting without asking, split into this week and
/// before it. Both are told, never asked: this week's are one line in "This week" with their rows one click away;
/// the older ones are one grey line at the foot of the history. Pure: the day and the calendar come in as values.
nonisolated struct FlaggedEdits: Equatable, Sendable {
    /// How many older rows each press of "Show" or "Show N more" adds: the backlog can be long.
    static let olderPage = 10
    static let title = "Changed a rule without asking"

    /// Flagged this week (the seven local days ending on the anchor day) and not undone since, newest first.
    let recent: [GovernanceBypass]
    /// Flagged before that and not undone since, newest first.
    let older: [GovernanceBypass]

    init(_ items: [GovernanceBypass], anchor: Date, calendar: Calendar = .current) {
        let open = Self.open(items)
        recent = open.filter { ChangeWeeks.index(of: $0.ts, anchor: anchor, calendar: calendar) == 0 }
        older = open.filter { ChangeWeeks.index(of: $0.ts, anchor: anchor, calendar: calendar) > 0 }
    }

    /// Newest first, leaving out the ones the engine says were already undone.
    static func open(_ items: [GovernanceBypass]) -> [GovernanceBypass] {
        items.filter { !$0.undone }.sorted { $0.ts > $1.ts }
    }

    /// The older rows on screen once the grey line is opened: the newest `limit`.
    func olderRows(limit: Int) -> [GovernanceBypass] { Array(older.prefix(max(0, limit))) }

    /// How many more older rows the next press adds, 0 when all are on screen.
    func nextOlderCount(limit: Int) -> Int { min(Self.olderPage, max(0, older.count - max(0, limit))) }

    /// This week's line, nil when Scout made no such change this week.
    var recentLine: String? {
        switch recent.count {
        case 0: return nil
        case 1: return "Scout changed one of its own rules without asking this week."
        default: return "Scout changed its own rules without asking \(recent.count) times this week."
        }
    }

    /// The grey line for the older ones, nil when there are none.
    func olderLine(now: Date, calendar: Calendar = .current) -> String? {
        guard let last = older.first else { return nil }
        return Self.olderLine(count: older.count, last: last.ts, now: now, calendar: calendar)
    }

    static func olderLine(count: Int, last: Date, now: Date, calendar: Calendar = .current) -> String {
        let times = count == 1 ? "once" : "\(count) times"
        return "Before this week: Scout changed a rule without asking \(times), most recently on \(day(last, now: now, calendar: calendar))."
    }

    /// "Nov 3", with the year when it is not this year. In the reader's own time zone.
    static func day(_ date: Date, now: Date, calendar: Calendar = .current) -> String {
        var style = Date.FormatStyle.dateTime.month(.abbreviated).day()
        if !calendar.isDate(date, equalTo: now, toGranularity: .year) { style = style.year() }
        style.timeZone = calendar.timeZone
        style.calendar = calendar
        return date.formatted(style)
    }
}
