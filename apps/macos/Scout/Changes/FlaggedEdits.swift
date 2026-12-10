import Foundation

/// The run commits the engine flagged as changing a rule or setting without asking, split by age. The recent
/// ones are shown as rows under a title; the older ones are one grey line with their count. Pure: the time
/// comes in as a value.
nonisolated struct FlaggedEdits: Equatable, Sendable {
    /// How many days a flagged edit stays recent.
    static let recentDays = 14
    /// How many recent rows show before the rest are folded behind one click.
    static let maxRows = 5
    /// How many older rows each press of "Show" or "Show N more" adds: the backlog can be long.
    static let olderPage = 10
    static let title = "Changed a rule without asking"

    /// Flagged within the last `recentDays` days and not undone since, newest first.
    let recent: [GovernanceBypass]
    /// Flagged before that and not undone since, newest first.
    let older: [GovernanceBypass]

    init(_ items: [GovernanceBypass], now: Date) {
        let cutoff = now.addingTimeInterval(-Double(Self.recentDays) * 86_400)
        let open = Self.open(items)
        recent = open.filter { $0.ts > cutoff }
        older = open.filter { $0.ts <= cutoff }
    }

    /// Newest first, leaving out the ones the engine says were already undone.
    static func open(_ items: [GovernanceBypass]) -> [GovernanceBypass] {
        items.filter { !$0.undone }.sorted { $0.ts > $1.ts }
    }

    /// The recent rows the card shows before it is opened in full.
    var rows: [GovernanceBypass] { Array(recent.prefix(Self.maxRows)) }

    /// How many recent rows sit behind "Show N more".
    var foldedRecentCount: Int { recent.count - rows.count }

    /// The older rows on screen once the grey line is opened: the newest `limit`.
    func olderRows(limit: Int) -> [GovernanceBypass] { Array(older.prefix(max(0, limit))) }

    /// How many more older rows the next press adds, 0 when all are on screen.
    func nextOlderCount(limit: Int) -> Int { min(Self.olderPage, max(0, older.count - max(0, limit))) }

    /// The card is drawn only when something recent was flagged.
    var showsCard: Bool { !recent.isEmpty }

    /// The grey line for the older ones, nil when there are none.
    func olderLine(now: Date, calendar: Calendar = .current) -> String? {
        guard let last = older.first else { return nil }
        return Self.olderLine(count: older.count, last: last.ts, now: now, calendar: calendar)
    }

    static func olderLine(count: Int, last: Date, now: Date, calendar: Calendar = .current) -> String {
        let times = count == 1 ? "once" : "\(count) times"
        return "More than two weeks ago: Scout changed a rule without asking \(times), most recently on \(day(last, now: now, calendar: calendar))."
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
