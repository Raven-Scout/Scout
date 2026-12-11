import Foundation

/// A meeting page's route: which meeting file it shows, with what the opener knew of it (a rail row's name,
/// time and Status cell).
///
/// Its identity is `target` alone (`==` and `hash`). A route is a page's identity on the stack and the key of
/// its drafts (`PageDrafts`), and a run that rewrites the day's file while the page is open can change the
/// rail row's Status cell, time or name: opening the same meeting file again must find the page that is open,
/// with its drafts and its keys, not stack a second one.
nonisolated struct MeetingRef: Hashable, Sendable {
    /// A prep link as written ("platform-standup/2026-12-08") or a vault-relative path; resolved by the page.
    let target: String
    let name: String
    /// "2026-12-08", from the target's last path component; nil when that is not a date.
    let date: String?
    let time: String?
    /// The daily file's Status cell; nil when the page is not opened from a rail row.
    let status: String?

    // A literal pattern, so the force try cannot fail.
    private static let datedName = try! NSRegularExpression(pattern: #"^\d{4}-\d{2}-\d{2}$"#)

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

    private static func isDated(_ name: String) -> Bool {
        datedName.firstMatch(in: name, range: NSRange(name.startIndex..., in: name)) != nil
    }
}
