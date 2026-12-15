import Foundation

/// The dates and explicit space a context note's frontmatter carries.
nonisolated struct NoteFrontmatter: Equatable, Sendable {
    let created: Date?
    let updated: Date?
    /// A valid explicit space key, lowercased; never inferred from a section.
    let space: String?

    /// `created:` / `updated:` as `yyyy-MM-dd` or an ISO 8601 date-time, read in `timeZone`; nil otherwise.
    init(text: String, timeZone: TimeZone = .current) {
        var created: Date?
        var updated: Date?
        var space: String?
        for line in TaskContextNote.splitFrontmatter(text).frontmatter {
            guard let colon = line.firstIndex(of: ":") else { continue }
            let key = line[..<colon].trimmingCharacters(in: .whitespacesAndNewlines)
            let value = line[line.index(after: colon)...]
                .trimmingCharacters(in: CharacterSet.whitespacesAndNewlines.union(CharacterSet(charactersIn: "\"'")))
            switch key {
            case "space":
                space = Self.spaceKey(value)
            case "created": created = Self.date(value, timeZone: timeZone)
            case "updated": updated = Self.date(value, timeZone: timeZone)
            default: break
            }
        }
        self.created = created
        self.updated = updated
        self.space = space
    }

    static func spaceKey(_ value: String) -> String? {
        let key = value.lowercased()
        guard let range = key.range(of: "^[a-z][a-z0-9-]*$", options: .regularExpression),
              range.lowerBound == key.startIndex, range.upperBound == key.endIndex else { return nil }
        return key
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
