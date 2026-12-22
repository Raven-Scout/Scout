import Foundation

/// One row of the page's "Needs you" section: the only things on the Changes page that ask the owner something.
nonisolated enum NeedsYouItem: Equatable, Sendable, Identifiable {
    /// A change waiting for the owner's OK.
    case waiting(NeedsOKItem)
    /// A change whose trial says it made things worse, not yet taken back.
    case harmful(ChangeRow)
    /// The one-time question about counting sessions outside the vault.
    case consent

    var id: String {
        switch self {
        case .waiting(let item): return "waiting-\(item.id)"
        case .harmful(let row): return "harmful-\(row.id)"
        case .consent: return "consent"
        }
    }
}

/// What "Needs you" holds, in order: changes waiting for an OK, changes that look harmful, then the one-time
/// question. At most `cap` rows show; the rest are one click away ("Show N more"). The status line, the sidebar
/// badge and Today's row count every item, folded ones included, so they never say fewer than are waiting. Pure.
nonisolated enum NeedsYou {
    static let cap = 5
    static let heading = "Needs you"

    /// Only items still waiting for an answer.
    static func awaiting(_ items: [NeedsOKItem]) -> [NeedsOKItem] {
        items.filter { $0.state == "awaiting-ok" }
    }

    /// Changes the trial reads as harmful and that nothing has taken back yet, newest first.
    static func harmful(_ rows: [ChangeRow]) -> [ChangeRow] {
        ChangeWeeks.newestFirst(rows).filter { VerdictMark.of($0.test) == .harmful }
    }

    /// Every item, before the cap. `snapshot` nil (not read yet, or unreadable) holds no change rows; the question
    /// is there only once the engine has said "not asked".
    static func items(snapshot: ChangesSnapshot?, consent: ConsentAnswer) -> [NeedsYouItem] {
        var items: [NeedsYouItem] = []
        if let snapshot {
            items += awaiting(snapshot.changes.needsOK).map(NeedsYouItem.waiting)
            items += harmful(snapshot.changes.changes).map(NeedsYouItem.harmful)
        }
        if consent == .notAsked { items.append(.consent) }
        return items
    }

    /// The rows the section shows before "Show N more".
    static func shown(_ items: [NeedsYouItem]) -> [NeedsYouItem] { Array(items.prefix(cap)) }

    /// How many rows sit behind "Show N more".
    static func folded(_ items: [NeedsYouItem]) -> Int { max(0, items.count - cap) }

    /// Said when a change to Scout's own code waits on the Health page, which is where it is answered.
    static let ownCodeElsewhere = "A change to Scout's own code is waiting for you on the Health page."

    /// The page's one-line status under its title. Nil until the snapshot is read: nothing is claimed before then.
    /// `ownCodeWaiting`: a change to Scout's own code waits on Health. The line then says so, and never
    /// "Nothing needs you" on its own.
    static func status(snapshot: ChangesSnapshot?, consent: ConsentAnswer, anchor: Date, calendar: Calendar,
                       ownCodeWaiting: Bool = false) -> String? {
        guard let snapshot else { return nil }
        let asks = items(snapshot: snapshot, consent: consent).count
        let first: String
        switch (asks, ownCodeWaiting) {
        case (0, true): first = "Nothing on this page needs you. \(ownCodeElsewhere)"
        case (0, false): first = "Nothing needs you."
        case (1, false): first = "One thing needs you."
        case (1, true): first = "One thing here needs you. \(ownCodeElsewhere)"
        case (_, false): first = "\(asks) things need you."
        case (_, true): first = "\(asks) things here need you. \(ownCodeElsewhere)"
        }
        let week = ChangeWeeks.thisWeek(snapshot.changes.changes, anchor: anchor, calendar: calendar)
        let works = week.count(.works)
        let second: String
        switch (week.rows.count, works) {
        case (0, _): second = "Scout changed nothing about how it works this week."
        case (_, 0): second = "Scout made \(week.rows.count == 1 ? "one change" : "\(week.rows.count) changes") this week, none to how it works for you."
        case (_, 1): second = "Scout changed one thing about how it works for you this week."
        default: second = "Scout changed \(works) things about how it works for you this week."
        }
        return "\(first) \(second)"
    }
}
