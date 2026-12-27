import Foundation

/// The engine's first readable `due <date>` in an action item's body.
nonisolated enum DueDate {
    enum Urgency: Equatable, Sendable { case late, today, later }
    struct Label: Equatable, Sendable {
        let text: String
        let urgency: Urgency
    }

    private static let month = #"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"#
    private static let weekday = #"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+"#
    private static let date = #"(?<iso>\d{4}-\d{2}-\d{2})"#
        + "|(?:" + weekday + #")?(?<mon>"# + month + #")\.?\s+(?<day>\d{1,2})(?:st|nd|rd|th)?(?!\d)(?:,?\s+(?<year>\d{4}))?"#
        + "|(?:" + weekday + #")?(?<day2>\d{1,2})(?:st|nd|rd|th)?\s+(?<mon2>"# + month + #")\b\.?(?:,?\s+(?<year2>\d{4}))?"#
    private static let due = try! NSRegularExpression(
        pattern: #"\bdue\b(?:\s+(?:on|by))?\s*:?\s*(?:"# + date + ")", options: .caseInsensitive)
    private static let months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]

    /// A yearless date is the nearest of the previous, current and next years, earlier year wins a tie.
    static func parse(_ body: String, near: Date, calendar: Calendar) -> Date? {
        guard let match = due.firstMatch(in: body, range: NSRange(body.startIndex..., in: body)) else { return nil }
        // Capture order follows the named groups in the engine's _DATE: iso, mon, day, year, day2, mon2, year2.
        func capture(_ index: Int) -> String? {
            Range(match.range(at: index), in: body).map { String(body[$0]) }
        }
        if let iso = capture(1) {
            let parts = iso.split(separator: "-")
            guard parts.count == 3, let year = Int(parts[0]), let month = Int(parts[1]), let day = Int(parts[2]) else {
                return nil
            }
            return realDay(year: year, month: month, day: day, calendar: calendar)
        }
        guard let monthText = capture(2) ?? capture(6),
              let index = months.firstIndex(of: String(monthText.lowercased().prefix(3))),
              let dayText = capture(3) ?? capture(5), let day = Int(dayText) else { return nil }
        let month = index + 1
        if let yearText = capture(4) ?? capture(7), let year = Int(yearText) {
            return realDay(year: year, month: month, day: day, calendar: calendar)
        }
        let year = calendar.component(.year, from: near)
        let candidates = [year - 1, year, year + 1].compactMap {
            realDay(year: $0, month: month, day: day, calendar: calendar)
        }
        let start = calendar.startOfDay(for: near)
        return candidates.min {
            abs(calendar.dateComponents([.day], from: start, to: $0).day ?? 0)
                < abs(calendar.dateComponents([.day], from: start, to: $1).day ?? 0)
        }
    }

    /// Calendar construction normalizes impossible dates, so check the components again before accepting one.
    private static func realDay(year: Int, month: Int, day: Int, calendar: Calendar) -> Date? {
        guard (1...9999).contains(year),
              let date = calendar.date(from: DateComponents(year: year, month: month, day: day)) else { return nil }
        let back = calendar.dateComponents([.year, .month, .day], from: date)
        guard back.year == year, back.month == month, back.day == day else { return nil }
        return calendar.startOfDay(for: date)
    }

    static func label(due: Date, day: Date, calendar: Calendar, locale: Locale) -> Label {
        let distance = calendar.dateComponents([.day], from: calendar.startOfDay(for: day),
                                               to: calendar.startOfDay(for: due)).day ?? 0
        switch distance {
        case ..<0:
            let days = -distance
            return Label(text: "\(days) \(days == 1 ? "day" : "days") late", urgency: .late)
        case 0: return Label(text: "Today", urgency: .today)
        case 1: return Label(text: "Tomorrow", urgency: .later)
        default:
            let formatter = DateFormatter()
            formatter.calendar = calendar
            formatter.timeZone = calendar.timeZone
            formatter.locale = locale
            // Keep the contract's weekday, day, month order while localizing their names.
            formatter.dateFormat = "EEE d MMM"
            return Label(text: formatter.string(from: due), urgency: .later)
        }
    }
}
