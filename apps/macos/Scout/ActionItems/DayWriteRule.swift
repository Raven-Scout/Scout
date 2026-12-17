import Foundation

/// Which days of the daily action-items file the app may change.
nonisolated enum DayWriteRule {
    /// Writes go to today's file and to later days (a snoozed action item lands there). An earlier day is
    /// read only: its action items were carried forward, so today's file is the place to change them.
    static func allowsWrites(displayed: Date, today: Date, calendar: Calendar = .current) -> Bool {
        calendar.startOfDay(for: displayed) >= calendar.startOfDay(for: today)
    }
}
