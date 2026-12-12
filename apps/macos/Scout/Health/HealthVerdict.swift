import Foundation

/// The sentence at the top of the Health page: whether Scout is running as it should, and whether the
/// owner has anything to do. Composed from the worst current fact, in this order: runs can't happen,
/// runs are paused (with when they resume, in local time), something is broken, something waits for
/// the owner, all well. Pure, so it is tested without a view.
nonisolated struct HealthVerdict: Equatable, Sendable {
    nonisolated enum Level: Equatable, Sendable {
        /// The run history hasn't been read yet, or the engine's own check hasn't answered.
        case loading
        /// Running, and nothing for the owner.
        case ok
        /// A usage limit holds the runs; they resume by themselves.
        case paused
        /// Something only the owner can do, with nothing broken.
        case needsYou
        /// Runs can't happen, or something is broken until the owner acts.
        case problem
        /// This engine doesn't report run health, so the page can't say.
        case unknown
    }

    /// Whether the engine's own check has answered. Its warnings are cards too, so until it has,
    /// the page can't say that nothing needs the owner.
    nonisolated enum EngineCheck: Equatable, Sendable { case pending, done, failed }

    let level: Level
    let sentence: String
    /// A quieter second line: the last run that finished, and when.
    var detail: String? = nil
    /// Whether the owner has to do anything.
    let needsAction: Bool

    /// Red findings that mean scheduled runs aren't happening at all.
    static let blocking: Set<String> = ["auth.expired", "runs.failing", "scheduler.stalled"]
    /// The finding the engine raises while a Claude usage limit holds the runs (`ScoutStatus` reads the same one).
    static let pausedFindingID = "runs.paused"

    static let loadingSentence = "Reading the run history…"

    /// - Parameters:
    ///   - ledger: the run ledger, nil until its first read lands.
    ///   - engineCheck: whether the engine's own warnings are in yet.
    ///   - needsYou: how many cards are in "Needs you".
    ///   - hasProblem: whether one of those is broken until the owner acts (a red finding, an engine error).
    ///   - otherCards: how many cards are in the two closed groups.
    static func compose(ledger: RunLedger?, engineCheck: EngineCheck, needsYou: Int, hasProblem: Bool = false,
                        otherCards: Int = 0, now: Date = Date(), calendar: Calendar = .current,
                        locale: Locale = .current) -> HealthVerdict {
        guard let ledger else {
            return HealthVerdict(level: .loading, sentence: loadingSentence, needsAction: false)
        }
        let findings = ledger.health?.findings ?? []
        let detail = lastFinished(ledger.runs, now: now, calendar: calendar, locale: locale)
        func verdict(_ level: Level, _ lead: String, none: String? = nil) -> HealthVerdict {
            let tail = needsClause(needsYou, engineCheck: engineCheck, none: none)
            return HealthVerdict(level: level, sentence: [lead, tail].compactMap { $0 }.joined(separator: " "),
                                 detail: detail, needsAction: needsYou > 0 || level == .problem)
        }

        if let blocked = findings.first(where: { $0.severity == "red" && blocking.contains($0.id) }) {
            return verdict(.problem, blockedSentence(blocked, runs: ledger.runs, now: now))
        }
        if let paused = findings.first(where: { $0.id == pausedFindingID }) {
            return verdict(.paused, pausedSentence(until: RunLedgerTime.parse(paused.until), now: now,
                                                   calendar: calendar, locale: locale),
                           none: "Nothing to do.")
        }
        if hasProblem {
            return verdict(.problem, "Something is wrong with Scout.")
        }
        if ledger.health == nil {
            return verdict(.unknown, "This engine doesn't report how scheduled runs are doing.")
        }
        if needsYou > 0 {
            return HealthVerdict(level: .needsYou, sentence: needsClause(needsYou, engineCheck: engineCheck, none: nil) ?? "",
                                 detail: detail, needsAction: true)
        }
        // Nothing needs the owner as far as the run history goes. Only the engine's own check can
        // confirm it: before it answers, the page says it is still looking, never "all well".
        switch engineCheck {
        case .pending:
            return HealthVerdict(level: .loading, sentence: "Still checking Scout's engine…", detail: detail,
                                 needsAction: false)
        case .failed:
            return HealthVerdict(level: .problem,
                                 sentence: "Scout's engine check didn't answer, so this page can't say whether everything is fine.",
                                 detail: detail, needsAction: true)
        case .done:
            let lead: String? = ledger.runs.isEmpty ? "No scheduled runs in the last two weeks."
                : otherCards == 0 ? "Scout is running normally." : nil
            return HealthVerdict(level: .ok, sentence: [lead, "Nothing needs you."].compactMap { $0 }.joined(separator: " "),
                                 detail: detail, needsAction: false)
        }
    }

    // MARK: Pieces

    /// "2 things need you.", then what the engine's own check still owes. `none` is said when the
    /// count is zero and the check is in; nil says nothing then.
    static func needsClause(_ n: Int, engineCheck: EngineCheck, none: String?) -> String? {
        let count = n == 0 ? nil : "\(PlainText.count(n, "thing")) \(n == 1 ? "needs" : "need") you."
        let parts: [String?]
        switch engineCheck {
        case .done: parts = [count ?? none]
        case .pending: parts = [count, "Still checking Scout's engine…"]
        case .failed: parts = [count, "Scout's engine check didn't answer, so this list may be incomplete."]
        }
        let text = parts.compactMap { $0 }.joined(separator: " ")
        return text.isEmpty ? nil : text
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

    /// Why no scheduled run is happening, in the words the cards and run rows already use.
    static func blockedSentence(_ finding: RunHealth.Finding, runs: [RunLedgerEntry], now: Date) -> String {
        switch finding.id {
        case "auth.expired":
            return "\(ClaudeSignIn.cannotSignInTitle), so Scout isn't running."
        case "scheduler.stalled":
            return "\(RunOutcomeDisplay.plainProblem(finding, now: now).title), so no runs are starting."
        default:
            let newest = runs.filter { $0.outcome == "failed" }.max { $0.finishedAt < $1.finishedAt }
            guard let failureClass = newest?.failureClass, failureClass != "ok" else {
                return "Scheduled runs keep failing."
            }
            return "Scheduled runs keep failing. \(DisplayName.failureClass(failureClass).why)"
        }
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
