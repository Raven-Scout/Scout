import Foundation

/// The line under an open note's name that says how far to trust it: whether
/// it is private, who last changed it and why, and when its claims were last
/// checked. Each part is said only when it is known; nothing is guessed.
/// Pure, so tests pin the words.
nonisolated struct KBTrustLine: Equatable {
    /// The engine labels the note private. False also when the label isn't
    /// known: no lock is never a claim that a note is not private.
    var isPrivate = false
    /// "Changed today 10:10 AM · Work session: Corrected the notes".
    var change: String?
    /// "Last verified Dec 1, 2026".
    var verified: String?

    var isEmpty: Bool { !isPrivate && change == nil && verified == nil }

    static let privateWords = "Private"

    static func make(isPrivate: Bool, lastVerified: String?, lastChange: KBChangeEntry?, now: Date,
                     calendar: Calendar = .current, locale: Locale = .current) -> KBTrustLine {
        KBTrustLine(
            isPrivate: isPrivate,
            change: lastChange.map { changeWords($0, now: now, calendar: calendar, locale: locale) },
            verified: lastVerified.map { verifiedWords($0, calendar: calendar, locale: locale) })
    }

    // MARK: - Last change

    /// The newest entry of "New and changed" that touched `path`, if the
    /// list on hand reaches back that far.
    static func latestChange(for path: String, in entries: [KBChangeEntry]) -> KBChangeEntry? {
        entries
            .filter { $0.notes.contains { $0.path == path } || $0.records.contains { $0.path == path } }
            .max { $0.newest < $1.newest }
    }

    static func changeWords(_ entry: KBChangeEntry, now: Date, calendar: Calendar = .current,
                            locale: Locale = .current) -> String {
        var moment = KBChanges.moment(entry.newest, now: now, calendar: calendar, locale: locale)
        // "Changed today", not "Changed Today"; a weekday or date keeps its capital.
        for word in ["Today", "Yesterday"] where moment.hasPrefix(word) {
            moment = word.lowercased() + moment.dropFirst(word.count)
        }
        let sentence = entry.sentence.trimmingCharacters(in: .whitespacesAndNewlines)
        let who = entry.source.label
        return sentence.isEmpty ? "Changed \(moment) · \(who)" : "Changed \(moment) · \(who): \(sentence)"
    }

    // MARK: - Last verified

    /// The frontmatter keys a note's "last verified" date is kept under.
    static let verifiedKeys = ["last_verified", "last-verified", "lastverified"]

    /// The note's own "last verified" value from its leading frontmatter,
    /// quotes removed, or nil when it has none.
    static func lastVerified(in text: String) -> String? {
        let lines = text.components(separatedBy: "\n")
        guard lines.first?.trimmingCharacters(in: .whitespaces) == "---" else { return nil }
        for line in lines.dropFirst() {
            let t = line.trimmingCharacters(in: .whitespaces)
            if t == "---" { break }
            guard let colon = t.firstIndex(of: ":") else { continue }
            let key = t[..<colon].trimmingCharacters(in: .whitespaces).lowercased()
            guard verifiedKeys.contains(key) else { continue }
            let value = t[t.index(after: colon)...].trimmingCharacters(in: .whitespaces)
                .trimmingCharacters(in: CharacterSet(charactersIn: "\"'"))
            return value.isEmpty ? nil : value
        }
        return nil
    }

    /// "Last verified Dec 1, 2026" for a date the note wrote as
    /// `2026-12-01` (a time after it is dropped); anything else as written.
    static func verifiedWords(_ raw: String, calendar: Calendar = .current, locale: Locale = .current) -> String {
        let day = String(raw.prefix(10))
        let parts = day.split(separator: "-").compactMap { Int($0) }
        if day.count == 10, parts.count == 3,
           let date = calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2])) {
            let style = Date.FormatStyle(date: .abbreviated, time: .omitted, locale: locale,
                                         calendar: calendar, timeZone: calendar.timeZone)
            return "Last verified \(date.formatted(style))"
        }
        return "Last verified \(raw)"
    }

    // MARK: - Comments to Scout

    /// A comment the owner left for Scout that Scout hasn't acted on yet:
    /// Scout removes a comment from the note when it has.
    nonisolated struct Comment: Equatable, Identifiable {
        let line: Int
        let quote: String?
        let comment: String
        var id: Int { line }
    }

    /// The comments still in the note, in reading order. Markers inside code
    /// blocks are text about markers, not comments.
    static func openComments(in text: String) -> [Comment] {
        KBDocSegment.segments(from: text).compactMap { seg in
            guard seg.kind == .scoutComment, let parts = ScoutMarker.parts(of: seg.raw) else { return nil }
            return Comment(line: seg.lineStart, quote: parts.quote, comment: parts.comment)
        }
    }

    /// The heading over them.
    static func commentsHeading(_ count: Int) -> String {
        count == 1 ? "1 comment waiting for Scout" : "\(count) comments waiting for Scout"
    }
}
