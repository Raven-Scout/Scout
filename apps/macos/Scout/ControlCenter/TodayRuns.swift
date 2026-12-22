import Foundation

/// The Runs card on the Today page: the next run and how long until it, the runs after it,
/// and the last few runs with how they ended. Pure: the schedule, the run history, the pause
/// and the clock are arguments.
struct TodayRuns: Equatable {
    /// A run still to come.
    struct Coming: Equatable, Identifiable {
        let id: String
        let name: String
        /// "10:00 PM", "7:00 AM tomorrow".
        let time: String
    }

    /// A run that has happened.
    struct Recent: Equatable, Identifiable {
        let id: String
        let name: String
        /// "Finished", "Paused: usage limit", "Skipped: over budget".
        let outcome: String
        /// "3:32 PM", "10:37 PM yesterday".
        let time: String
        let tone: HealthPanelModel.Tone
    }

    /// The next run, the pause, or why there is none, with the schedules Run now offers.
    let next: TodayNext
    /// The next run's name: the first after the pause while runs are paused. nil when there is
    /// none, or the schedule or the history isn't read yet.
    let nextName: String?
    /// "6:30 PM", "7:00 AM tomorrow"; nil with `nextName`.
    let nextTime: String?
    /// "Paused: runs start again at 6:00 PM." under the next run while a usage limit holds.
    var pauseNote: String? { next.kind == .paused ? next.line : nil }
    /// "in 1 h 4 min"; nil unless the next run is less than a day away.
    let countdown: String?
    /// "Later today", or "After that" once some of them are on another day.
    let laterHeading: String
    /// The runs after the next one (after the pause, while runs are paused).
    let later: [Coming]
    /// The run history has been read, so an empty `recent` means there are none.
    let historyLoaded: Bool
    /// The newest runs first.
    let recent: [Recent]

    static let laterLimit = 3
    static let recentLimit = 5
    static let noRecentText = "No runs on record yet."

    static func compose(next: TodayNext, upcoming: [UpcomingRun], historyLoaded: Bool, ledgerRuns: [RunLedgerEntry],
                        pause: ControlCenterStatus.Pause?, now: Date = Date(), calendar: Calendar = .current,
                        locale: Locale = .current) -> TodayRuns {
        func at(_ date: Date) -> String { ControlCenterStatus.clock(date, now: now, calendar: calendar, locale: locale) }
        let after = pause?.until ?? now
        let scheduled = upcoming.filter { $0.type != .manual && $0.scheduledAt > after }
            .sorted { $0.scheduledAt < $1.scheduledAt }
        let first = next.kind == .next || next.kind == .paused ? scheduled.first : nil
        let rest = Array((first == nil ? scheduled : Array(scheduled.dropFirst())).prefix(laterLimit))
        let later = next.kind == .next || next.kind == .paused
            ? rest.map { Coming(id: $0.id, name: $0.displayName, time: at($0.scheduledAt)) } : []
        let allToday = rest.allSatisfy { calendar.isDate($0.scheduledAt, inSameDayAs: now) }
        let newest = historyLoaded ? Array(ledgerRuns.sorted { $0.startedAt > $1.startedAt }.prefix(recentLimit)) : []
        let recent: [Recent] = newest.map { entry in
            let line = HealthPanelModel.line(entry)
            return Recent(id: line.id, name: line.title, outcome: line.outcome, time: at(line.finished), tone: line.tone)
        }
        return TodayRuns(next: next, nextName: first?.displayName, nextTime: first.map { at($0.scheduledAt) },
                         countdown: first.flatMap { countdown(to: $0.scheduledAt, now: now) },
                         laterHeading: allToday ? "Later today" : "After that", later: later,
                         historyLoaded: historyLoaded, recent: recent)
    }

    /// "in under a minute", "in 12 min", "in 1 h", "in 1 h 4 min"; nil a day or more ahead,
    /// where the time already names the day.
    static func countdown(to date: Date, now: Date) -> String? {
        let seconds = date.timeIntervalSince(now)
        guard seconds > 0, seconds < 24 * 3600 else { return nil }
        let minutes = Int((seconds / 60).rounded(.up))
        if seconds < 60 { return "in under a minute" }
        if minutes < 60 { return "in \(minutes) min" }
        let h = minutes / 60, m = minutes % 60
        return m == 0 ? "in \(h) h" : "in \(h) h \(m) min"
    }
}
