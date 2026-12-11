import Foundation

/// A meeting page's route: which meeting file it shows, with what the opener knew of it (a rail row's name,
/// time and Status cell).
///
/// Its identity is `target` alone (`==` and `hash`). A route is a page's identity on the stack and the key of
/// its drafts (`PageDrafts`), and a run that rewrites the day's file while the page is open can change the
/// rail row's Status cell, time or name: opening the same meeting file again must find the page that is open,
/// with its drafts and its keys, not stack a second one. For the same reason one file has one target:
/// `resolved(by:)`, which the stack applies to every meeting it opens, makes it the file's vault-relative path.
nonisolated struct MeetingRef: Hashable, Sendable {
    /// A prep link as written ("platform-standup/2026-12-08") or a vault-relative path; once opened on the stack,
    /// the file's vault-relative path, or the link stripped when there is no file yet (`resolved(by:)`).
    let target: String
    let name: String
    /// "2026-12-08", from the target's last path component; nil when that is not a date.
    let date: String?
    let time: String?
    /// The daily file's Status cell; nil when the page is not opened from a rail row.
    let status: String?

    init(target: String, name: String, time: String?, status: String?) {
        self.target = target
        self.name = name
        self.time = time
        self.status = status
        let components = Self.components(of: target)
        date = components.last.flatMap { Self.isDated($0) ? $0 : nil }
    }

    /// A rail row with a Prep link; nil without one.
    init?(row: MeetingRow) {
        guard let prep = row.prepNote else { return nil }
        self.init(target: prep, name: ActionItemsParser.plainSubject(row.name), time: row.time, status: row.status)
    }

    /// The series a dated target belongs to: the component before its date ("platform-standup"); nil when the
    /// target names no date or has nothing before it.
    static func seriesSlug(_ target: String) -> String? {
        let components = components(of: target)
        guard components.count >= 2, let last = components.last, isDated(last) else { return nil }
        return components[components.count - 2]
    }

    /// The same meeting under its one target: `resolve`'s vault-relative path for the file
    /// (`MeetingsCatalog.resolve`), else, for a file not written yet, the link without its `|alias`, `#heading`
    /// and trailing ".md". The date follows the new target.
    func resolved(by resolve: (String) -> String?) -> MeetingRef {
        MeetingRef(target: resolve(target) ?? Self.strippedLink(target), name: name, time: time, status: status)
    }

    /// "platform-standup/2026-12-08.md|prep" -> "platform-standup/2026-12-08".
    static func strippedLink(_ target: String) -> String {
        components(of: target).joined(separator: "/")
    }

    static func == (lhs: MeetingRef, rhs: MeetingRef) -> Bool { lhs.target == rhs.target }

    func hash(into hasher: inout Hasher) { hasher.combine(target) }

    /// The target's path components, without a `|alias`, a `#heading` or a trailing ".md".
    private static func components(of target: String) -> [String] {
        var path = Substring(target)
        if let bar = path.firstIndex(of: "|") { path = path[..<bar] }
        if let hash = path.firstIndex(of: "#") { path = path[..<hash] }
        var trimmed = path.trimmingCharacters(in: .whitespaces)
        if trimmed.lowercased().hasSuffix(".md") { trimmed = String(trimmed.dropLast(3)) }
        return trimmed.split(separator: "/").map(String.init)
    }

    /// "2026-12-08": a `yyyy-MM-dd` name that is a real Gregorian day ("2026-13-45" and "2026-02-30" are not).
    private static func isDated(_ name: String) -> Bool {
        guard let match = name.wholeMatch(of: /(\d{4})-(\d{2})-(\d{2})/),
              let year = Int(match.1), let month = Int(match.2), let day = Int(match.3) else { return false }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0) ?? calendar.timeZone
        return DateComponents(calendar: calendar, year: year, month: month, day: day).isValidDate
    }
}
