import Foundation

/// The last line of the Control Center page: the next scheduled run and when, in
/// local time, and the schedules "Run now" offers. While a usage limit holds
/// the runs it says when they resume instead of promising a run that won't
/// start. Pure: the schedule, the pause and the clock are arguments.
struct TodayNext: Equatable {
    enum Kind: Equatable {
        /// The schedule or the run history hasn't been read yet.
        case loading
        /// A usage limit holds the runs.
        case paused
        case next
        /// The schedule was read and holds nothing.
        case none
        /// The schedule couldn't be read.
        case unavailable
    }

    /// One schedule "Run now" can start.
    struct Choice: Equatable, Identifiable {
        let slotKey: String
        let name: String
        var id: String { slotKey }
    }

    let kind: Kind
    /// "Next: Midday consolidation · 11:00 AM".
    let line: String
    /// The schedules in the order they next run. Empty while runs are paused:
    /// a run started now would stop at the same limit.
    let choices: [Choice]

    static let loadingText = "Reading the schedule…"

    /// - Parameters:
    ///   - scheduleLoaded: the schedule has been read once (`ScheduleService.hasLoaded`).
    ///   - historyLoaded: the run history has been read, so `pause` is known.
    ///   - upcoming: the coming runs, soonest first.
    ///   - scheduleError: why the schedule couldn't be read, if it couldn't.
    static func compose(scheduleLoaded: Bool, historyLoaded: Bool, upcoming: [UpcomingRun], scheduleError: String? = nil,
                        pause: ControlCenterStatus.Pause?, now: Date = Date(), calendar: Calendar = .current,
                        locale: Locale = .current) -> TodayNext {
        guard scheduleLoaded, historyLoaded else {
            return TodayNext(kind: .loading, line: loadingText, choices: [])
        }
        func at(_ date: Date) -> String { ControlCenterStatus.clock(date, now: now, calendar: calendar, locale: locale) }
        if let pause {
            let line = pause.until.map { "Paused: runs start again at \(at($0))." }
                ?? "Paused: runs start again when your Claude usage limit resets."
            return TodayNext(kind: .paused, line: line, choices: [])
        }
        let scheduled = upcoming.filter { $0.type != .manual && $0.scheduledAt > now }
            .sorted { $0.scheduledAt < $1.scheduledAt }
        var seen: Set<String> = []
        let choices = scheduled.filter { seen.insert($0.slotKey).inserted }
            .map { Choice(slotKey: $0.slotKey, name: $0.displayName) }
        guard let next = scheduled.first else {
            return scheduleError == nil
                ? TodayNext(kind: .none, line: "Nothing is scheduled to run.", choices: [])
                : TodayNext(kind: .unavailable, line: "Scout couldn't read the schedule. The Schedules page says why.",
                            choices: [])
        }
        return TodayNext(kind: .next, line: "Next: \(next.displayName) · \(at(next.scheduledAt))", choices: choices)
    }
}
