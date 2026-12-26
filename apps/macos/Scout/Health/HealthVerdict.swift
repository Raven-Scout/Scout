import Foundation

/// The sentence at the top of the Health page: the headline every health surface shares
/// (`HealthSummary.headline`), in this order: something is broken, runs are paused (with when they
/// resume, in local time), something waits for the owner or has a quick fix, all well. Pure, so it is
/// tested without a view.
nonisolated struct HealthVerdict: Equatable, Sendable {
    nonisolated enum Level: Equatable, Sendable {
        /// The run history hasn't been read yet, or the engine's own check hasn't answered.
        case loading
        /// Running, and nothing for the owner.
        case ok
        /// A usage limit holds the runs; they resume by themselves.
        case paused
        /// Something waits for the owner, or has a quick fix, with nothing broken.
        case needsYou
        /// Something is broken until the owner acts.
        case problem
        /// This engine doesn't report run health, so the page can't say.
        case unknown
    }

    /// Whether the engine's own check has answered. Its lines are cards too, so until it has,
    /// the page can't say that nothing needs the owner.
    nonisolated enum EngineCheck: Equatable, Sendable { case pending, done, failed }

    let level: Level
    let sentence: String
    /// A quieter second line: the last run that finished, and when.
    var detail: String? = nil
    /// Whether the owner has to do anything.
    let needsAction: Bool

    /// Red findings that mean scheduled runs aren't happening at all (Today's status reads them).
    static let blocking: Set<String> = ["auth.expired", "runs.failing", "scheduler.stalled"]
    /// The finding the engine raises while a Claude usage limit holds the runs (`ScoutStatus` reads the same one).
    static let pausedFindingID = "runs.paused"

    static let loadingSentence = "Reading the run history…"
    static let pendingSentence = "Still checking Scout's engine…"

    /// - Parameters:
    ///   - ledger: the run ledger, nil until its first read lands.
    ///   - engineCheck: whether the engine's own lines are in yet.
    ///   - broken: the first broken item's title, nil when nothing is broken.
    ///   - waiting: how many items wait for the owner.
    ///   - fixes: how many have a quick fix.
    static func compose(ledger: RunLedger?, engineCheck: EngineCheck, broken: String? = nil, waiting: Int = 0,
                        fixes: Int = 0, now: Date = Date(), calendar: Calendar = .current,
                        locale: Locale = .current) -> HealthVerdict {
        guard let ledger else {
            return HealthVerdict(level: .loading, sentence: loadingSentence, needsAction: false)
        }
        let findings = ledger.health?.findings ?? []
        let detail = lastFinished(ledger.runs, now: now, calendar: calendar, locale: locale)
        let counted = waiting + fixes > 0
        let headline = HealthSummary.headline(broken: broken, waiting: waiting, fixes: fixes)
        /// The engine's own check, when it hasn't answered: what the page can't say yet.
        let owed: String? = switch engineCheck {
        case .done: nil
        case .pending: pendingSentence
        case .failed: "Scout's engine check didn't answer, so this list may be incomplete."
        }
        func verdict(_ level: Level, _ parts: [String?]) -> HealthVerdict {
            HealthVerdict(level: level, sentence: joined(parts), detail: detail,
                          needsAction: level == .problem || waiting > 0)
        }

        if broken != nil {
            return verdict(.problem, [headline, owed])
        }
        if let paused = findings.first(where: { $0.id == pausedFindingID }) {
            let pause = pausedSentence(until: RunLedgerTime.parse(paused.until), now: now, calendar: calendar, locale: locale)
            let rest = counted ? headline : owed == nil ? "Nothing to do." : nil
            return verdict(.paused, [pause, rest, owed])
        }
        if ledger.health == nil {
            return verdict(.unknown, ["This engine doesn't report how scheduled runs are doing.", counted ? headline : nil, owed])
        }
        if counted {
            return verdict(.needsYou, [headline, owed])
        }
        // Nothing waits for the owner as far as the run history goes. Only the engine's own check can
        // confirm it: before it answers, the page says it is still looking, never "all well".
        switch engineCheck {
        case .pending:
            return HealthVerdict(level: .loading, sentence: pendingSentence, detail: detail, needsAction: false)
        case .failed:
            return HealthVerdict(level: .problem,
                                 sentence: "Scout's engine check didn't answer, so this page can't say whether everything is fine.",
                                 detail: detail, needsAction: true)
        case .done:
            let lead = ledger.runs.isEmpty ? "No scheduled runs in the last two weeks." : headline
            return HealthVerdict(level: .ok, sentence: lead, detail: detail, needsAction: false)
        }
    }

    // MARK: Pieces

    /// Sentences in a row: the headline alone reads as it does everywhere else; beside another
    /// sentence, each but the last ends with a full stop.
    static func joined(_ parts: [String?]) -> String {
        let parts = parts.compactMap { $0 }
        return parts.enumerated().map { i, part in
            i < parts.count - 1 && !part.hasSuffix(".") && !part.hasSuffix("…") ? part + "." : part
        }.joined(separator: " ")
    }

    /// Runs held by a Claude usage limit: when they resume, in the Mac's own time. The engine sends
    /// that time apart from its sentence (`until`), as `ScoutStatus` reads it for the status bar.
    static func pausedSentence(until lifts: Date?, now: Date, calendar: Calendar = .current,
                               locale: Locale = .current) -> String {
        guard let lifts else {
            return "Runs are paused by a Claude usage limit, and start again by themselves when it resets."
        }
        guard lifts > now else {
            return "A Claude usage limit paused the runs. It has reset, and the next scheduled run picks up."
        }
        return "Runs are paused until \(when(lifts, now: now, calendar: calendar, locale: locale)) by a Claude usage limit, and start again by themselves."
    }

    /// "Last finished run: Morning briefing, today at 8:04 AM."; nil when no run in the ledger finished.
    static func lastFinished(_ runs: [RunLedgerEntry], now: Date, calendar: Calendar = .current,
                             locale: Locale = .current) -> String? {
        guard let last = runs.filter({ $0.outcome == "ok" }).max(by: { $0.finishedAt < $1.finishedAt }) else { return nil }
        let name = DisplayName.ledgerRun(slot: last.slot, mode: last.mode, runner: last.runner, startedAt: last.startedAt)
            ?? DisplayName.slotKey(last.slot)
        return "Last finished run: \(name), \(when(last.finishedAt, now: now, calendar: calendar, locale: locale))."
    }

    /// A time in the calendar's own zone, said the way a person would: "today at 7:00 AM",
    /// "tomorrow at 7:00 AM", "Thursday at 7:00 AM" within a week either way, else "Dec 17 at 7:00 AM".
    static func when(_ date: Date, now: Date, calendar: Calendar = .current, locale: Locale = .current) -> String {
        let style = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
        let time = date.formatted(style.hour().minute())
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: now),
                                           to: calendar.startOfDay(for: date)).day ?? 0
        let day: String
        switch days {
        case 0: day = "today"
        case 1: day = "tomorrow"
        case -1: day = "yesterday"
        case -6 ... 6: day = date.formatted(style.weekday(.wide))
        default: day = date.formatted(style.month(.abbreviated).day())
        }
        return "\(day) at \(time)"
    }
}
