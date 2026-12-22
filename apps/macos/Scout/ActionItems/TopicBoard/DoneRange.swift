import Foundation

/// The Done list's window; clicking its label cycles last 7 days → today → yesterday.
nonisolated enum DoneRange: String, CaseIterable, Sendable {
    case week, today, yesterday

    var label: String {
        switch self {
        case .week: "last 7 days"
        case .today: "today"
        case .yesterday: "yesterday"
        }
    }

    var next: DoneRange {
        switch self {
        case .week: .today
        case .today: .yesterday
        case .yesterday: .week
        }
    }

    func contains(_ date: Date, today: Date, calendar: Calendar) -> Bool {
        let start = calendar.startOfDay(for: today)
        switch self {
        case .today:
            return calendar.isDate(date, inSameDayAs: start)
        case .yesterday:
            guard let yesterday = calendar.date(byAdding: .day, value: -1, to: start) else { return false }
            return calendar.isDate(date, inSameDayAs: yesterday)
        case .week:
            // The last seven days, today included: what Recently Completed
            // keeps. A calendar week from Monday held only today on a Monday.
            guard let first = calendar.date(byAdding: .day, value: -6, to: start) else { return false }
            return date >= first && date <= today
        }
    }
}
