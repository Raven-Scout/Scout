import Foundation

/// "Review the oldest 10": a short pass over a section that only grows (Set
/// aside, Inbox, Loose ends), where each item gets one decision. Nothing is
/// retired by itself; the pass only puts the oldest items in front of the
/// reader, a few at a time.
nonisolated enum ReviewPass {
    /// How many items one pass walks.
    static let size = 10
    /// How long "Keep" holds: a kept item is not offered again for this many
    /// days.
    static let keepDays = 30
    /// The comment "Bring back" leaves on a set-aside item. Scout reads an
    /// item's comments on its next run and moves the item back onto the list.
    static let bringBackComment = "Bring this back onto my list."

    static func key(for task: ActionTask) -> String {
        "task:" + (task.shortPrefix?.uppercased() ?? task.matchableSubject)
    }

    static func key(for entry: SideEntry) -> String { "entry:" + entry.key }

    /// The items a pass over set-aside work walks: open, top-level, not kept
    /// lately, the longest-carried first. An item with no carried date is the
    /// newest. Ties keep file order.
    static func oldest(_ tasks: [ActionTask], kept: Set<String>, limit: Int = size) -> [ActionTask] {
        let open = tasks.filter { !$0.done && $0.indentLevel == 0 && !kept.contains(key(for: $0)) }
        return Array(
            open.enumerated()
                .sorted { a, b in
                    let (x, y) = (a.element.carriedInFrom ?? .distantFuture, b.element.carriedInFrom ?? .distantFuture)
                    return x != y ? x < y : a.offset < b.offset
                }
                .map(\.element)
                .prefix(limit)
        )
    }

    /// The entries a pass over Inbox or Loose ends walks: not kept lately,
    /// the earliest-dated first. An entry whose source carries no day comes
    /// after the dated ones, in file order.
    static func oldest(
        _ entries: [SideEntry], kept: Set<String>, fileDate: Date, calendar: Calendar = .current, limit: Int = size
    ) -> [SideEntry] {
        let open = entries.filter { !kept.contains(key(for: $0)) }
        return Array(
            open.enumerated()
                .sorted { a, b in
                    let x = day(inSource: a.element.source, fileDate: fileDate, calendar: calendar) ?? .distantFuture
                    let y = day(inSource: b.element.source, fileDate: fileDate, calendar: calendar) ?? .distantFuture
                    return x != y ? x < y : a.offset < b.offset
                }
                .map(\.element)
                .prefix(limit)
        )
    }

    private static let months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    private static let dayRe = try! NSRegularExpression(
        pattern: #"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})\b"#, options: .caseInsensitive
    )

    /// The day an entry's source names ("Slack · Oct 10"), read as the latest
    /// such day on or before the file's own: sources carry no year.
    static func day(inSource source: String?, fileDate: Date, calendar: Calendar = .current) -> Date? {
        guard let source else { return nil }
        let ns = source as NSString
        guard let match = dayRe.firstMatch(in: source, range: NSRange(location: 0, length: ns.length)),
              let month = months.firstIndex(of: ns.substring(with: match.range(at: 1)).lowercased()),
              let day = Int(ns.substring(with: match.range(at: 2))) else { return nil }
        let year = calendar.component(.year, from: fileDate)
        guard let sameYear = calendar.date(from: DateComponents(year: year, month: month + 1, day: day)) else { return nil }
        if sameYear <= fileDate { return sameYear }
        return calendar.date(from: DateComponents(year: year - 1, month: month + 1, day: day))
    }
}

/// The items the reader chose to keep in a review pass, each with the day it
/// was kept. Kept on this Mac only (the app's own settings): keeping changes
/// nothing in the day's file.
nonisolated struct ReviewKept: Equatable, Sendable {
    /// Day kept, as `yyyy-MM-dd`, by item key.
    private(set) var days: [String: String] = [:]

    init() {}

    /// One `day<TAB>key` line per item.
    init(raw: String) {
        for line in raw.split(separator: "\n") {
            let parts = line.split(separator: "\t", maxSplits: 1)
            if parts.count == 2 { days[String(parts[1])] = String(parts[0]) }
        }
    }

    var raw: String {
        days.sorted { $0.key < $1.key }.map { "\($0.value)\t\($0.key)" }.joined(separator: "\n")
    }

    mutating func keep(_ key: String, on day: Date, calendar: Calendar = .current) {
        days[key] = Self.stamp(day, calendar)
    }

    /// The keys still kept on `day`: kept less than `ReviewPass.keepDays` ago.
    func active(on day: Date, calendar: Calendar = .current) -> Set<String> {
        guard let cutoff = calendar.date(byAdding: .day, value: -ReviewPass.keepDays, to: calendar.startOfDay(for: day))
        else { return Set(days.keys) }
        let earliest = Self.stamp(cutoff, calendar)
        return Set(days.filter { $0.value > earliest }.keys)
    }

    /// Forgets the keeps that ran out, so the stored list stays short.
    mutating func prune(on day: Date, calendar: Calendar = .current) {
        let live = active(on: day, calendar: calendar)
        days = days.filter { live.contains($0.key) }
    }

    private static func stamp(_ day: Date, _ calendar: Calendar) -> String {
        let parts = calendar.dateComponents([.year, .month, .day], from: day)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }
}
