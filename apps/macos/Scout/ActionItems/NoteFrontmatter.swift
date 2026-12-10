import Foundation

/// The dates a note's frontmatter carries. Anything else in it is ignored.
nonisolated struct NoteFrontmatter: Equatable, Sendable {
    let created: Date?
    let updated: Date?

    /// `created:` / `updated:` as `yyyy-MM-dd` or an ISO 8601 date-time, read in `timeZone`; nil otherwise.
    init(text: String, timeZone: TimeZone = .current) {
        var created: Date?
        var updated: Date?
        let lines = text.components(separatedBy: "\n")
        if lines.first?.trimmingCharacters(in: .whitespaces) == "---",
           let end = lines.indices.dropFirst().first(where: {
               lines[$0].trimmingCharacters(in: .whitespaces) == "---"
           }) {
            for line in lines[1..<end] {
                guard let colon = line.firstIndex(of: ":") else { continue }
                let key = line[..<colon].trimmingCharacters(in: .whitespaces)
                let value = line[line.index(after: colon)...]
                    .trimmingCharacters(in: CharacterSet.whitespaces.union(CharacterSet(charactersIn: "\"'")))
                switch key {
                case "created": created = Self.date(value, timeZone: timeZone)
                case "updated": updated = Self.date(value, timeZone: timeZone)
                default: break
                }
            }
        }
        self.created = created
        self.updated = updated
    }

    /// "December 8, 2026" for en_US; the calendar's own time zone decides the day.
    static func dayString(_ date: Date, calendar: Calendar, locale: Locale) -> String {
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.locale = locale
        formatter.dateStyle = .long
        formatter.timeStyle = .none
        return formatter.string(from: date)
    }

    private static func date(_ value: String, timeZone: TimeZone) -> Date? {
        let day = DateFormatter()
        day.locale = Locale(identifier: "en_US_POSIX")
        day.calendar = Calendar(identifier: .gregorian)
        day.timeZone = timeZone
        day.dateFormat = "yyyy-MM-dd"
        if value.count == 10, let date = day.date(from: value) { return date }
        for options: ISO8601DateFormatter.Options in [
            [.withInternetDateTime], [.withInternetDateTime, .withFractionalSeconds],
        ] {
            let iso = ISO8601DateFormatter()
            iso.formatOptions = options
            if let date = iso.date(from: value) { return date }
        }
        // A date-time with no offset is read in `timeZone`.
        let local = DateFormatter()
        local.locale = day.locale
        local.calendar = day.calendar
        local.timeZone = timeZone
        for format in ["yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm"] {
            local.dateFormat = format
            if let date = local.date(from: value) { return date }
        }
        return nil
    }
}
