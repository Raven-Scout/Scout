import Foundation

/// Calendar status read leniently from current and older Meetings tables.
nonisolated enum MeetingStatus: Equatable, Sendable {
    case upcoming, done, declined, cancelled
    case other(String)
    case none

    init(cell: String) {
        switch cell.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "done", "past", "completed", "✅": self = .done
        case "declined", "❌": self = .declined
        case "cancelled", "canceled": self = .cancelled
        case "upcoming", "needsaction", "accepted", "tentative": self = .upcoming
        case "", "-", "\u{2014}": self = .none
        default: self = .other(cell)
        }
    }

    var word: String {
        switch self {
        case .upcoming: "upcoming"
        case .done: "done"
        case .declined: "declined"
        case .cancelled: "cancelled"
        case .other(let raw): raw
        case .none: ""
        }
    }

    var isOver: Bool {
        switch self {
        case .done, .declined, .cancelled: true
        case .upcoming, .other, .none: false
        }
    }
}

/// One row of the Meetings table in the daily action-items file.
nonisolated struct MeetingRow: Equatable, Sendable, Identifiable {
    let id: Int
    let time: String
    let name: String
    /// FirstWikilink target of the Prep cell, e.g. "platform-standup/2026-12-08"; nil when the cell is empty or has no link.
    let prepNote: String?
    let state: MeetingStatus
    /// Kept as text for MeetingRef and its existing callers.
    let status: String

    init(id: Int, time: String, name: String, prepNote: String?, status: String) {
        self.id = id
        self.time = time
        self.name = name
        self.prepNote = prepNote
        self.state = MeetingStatus(cell: status)
        self.status = self.state.word
    }

    /// Time and Meeting headers are required; Prep and Status are optional and other columns are ignored.
    /// Header names ignore case, surrounding whitespace and a trailing parenthetical such as "(CEST)".
    /// A row missing its Time or Meeting cell is skipped. Nil for a table without both columns.
    static func rows(from table: ActionSection.Table) -> [MeetingRow]? {
        let headers = table.headers.map { value in
            var header = value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            if header.hasSuffix(")"), let start = header.lastIndex(of: "(") {
                header = String(header[..<start]).trimmingCharacters(in: .whitespacesAndNewlines)
            }
            return header
        }
        guard let time = headers.firstIndex(of: "time"),
              let meeting = headers.firstIndex(of: "meeting") else { return nil }
        let prep = headers.firstIndex(of: "prep")
        let status = headers.firstIndex(of: "status")
        return table.rows.enumerated().compactMap { (index, cells) -> MeetingRow? in
            guard cells.indices.contains(time), cells.indices.contains(meeting) else { return nil }
            let prepCell = prep.flatMap { cells.indices.contains($0) ? cells[$0] : nil } ?? ""
            let statusCell = status.flatMap { cells.indices.contains($0) ? cells[$0] : nil } ?? ""
            return MeetingRow(
                id: index, time: cells[time], name: cells[meeting],
                prepNote: FirstWikilink.first(in: prepCell)?.target, status: statusCell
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
