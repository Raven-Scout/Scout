import Foundation

/// One row of the Meetings table in the daily action-items file.
nonisolated struct MeetingRow: Equatable, Sendable, Identifiable {
    let id: Int
    let time: String
    let name: String
    /// FirstWikilink target of the Prep cell, e.g. "platform-standup/2026-12-08"; nil when the cell is empty or has no link.
    let prepNote: String?
    let status: String

    /// Rows of a table whose headers are Time | Meeting | Prep | Status (any case). Nil for any other table.
    /// A row with fewer than four cells is skipped.
    static func rows(from table: ActionSection.Table) -> [MeetingRow]? {
        let headers = table.headers.map { $0.trimmingCharacters(in: .whitespaces).lowercased() }
        guard headers == ["time", "meeting", "prep", "status"] else { return nil }
        return table.rows.enumerated().compactMap { (index, cells) -> MeetingRow? in
            guard cells.count >= 4 else { return nil }
            return MeetingRow(
                id: index, time: cells[0], name: cells[1],
                prepNote: FirstWikilink.first(in: cells[2])?.target, status: cells[3]
            )
        }
    }
}

/// The first `[[target|alias]]` in a piece of text.
nonisolated enum FirstWikilink {
    struct Match: Equatable, Sendable {
        let target: String
        let alias: String?
        let range: Range<String.Index>
    }

    // A literal pattern, so the force try cannot fail; compiled once, not on every call.
    private static let pattern = try! NSRegularExpression(pattern: #"\[\[([^\]|]+)(?:\|([^\]]*))?\]\]"#)

    static func first(in text: String) -> Match? {
        guard let m = pattern.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)),
              let whole = Range(m.range, in: text),
              let target = Range(m.range(at: 1), in: text) else { return nil }
        let alias = Range(m.range(at: 2), in: text).map { String(text[$0]) }
        return Match(
            target: String(text[target]).trimmingCharacters(in: .whitespaces),
            alias: alias?.trimmingCharacters(in: .whitespaces),
            range: whole
        )
    }
}
