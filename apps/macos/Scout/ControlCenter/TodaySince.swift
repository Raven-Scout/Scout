import Foundation

/// "Since you last looked" on the Control Center page: the runs that changed the
/// notes since the owner last had this page in front of them, newest first.
/// A run that changed nothing is left out: the run ledger counts the changes
/// each run saved. Pure: the ledger, the time and the clock are arguments.
struct TodaySince: Equatable {
    struct Row: Equatable, Identifiable {
        let id: String
        /// When the run finished, in local time ("10:03 PM yesterday").
        let time: String
        /// The run's name on screen ("Nightly dreaming").
        let name: String
        /// "saved 3 changes to your notes".
        let detail: String
    }

    enum Content: Equatable {
        /// The run history hasn't been read yet: no claim either way.
        case loading
        /// The run history can't be read on this engine.
        case unavailable
        /// The history was read and no run changed anything in the window.
        case nothing
        /// `more` runs changed something too and aren't listed.
        case rows([Row], more: Int)
    }

    /// What the app knows of the run history.
    enum History: Equatable {
        case loading
        case unavailable
        case loaded([RunLedgerEntry])
    }

    /// "Since 6:40 PM yesterday", or "In the last day" on a first visit.
    let heading: String
    let content: Content

    static let maxRows = 4
    static let loadingText = "Reading what Scout did…"
    static let unavailableText = "Scout's run history isn't available, so this page can't say what changed."

    /// What the section says when nothing changed, in the heading's words.
    var nothingText: String {
        "No run has changed your notes \(heading.prefix(1).lowercased() + heading.dropFirst())."
    }

    static func compose(history: History, visit: TodayLastLooked.Visit?, now: Date = Date(),
                        calendar: Calendar = .current, locale: Locale = .current) -> TodaySince {
        // Until the visit has begun there is no window to report on.
        guard let visit else { return TodaySince(heading: "Since you last looked", content: .loading) }
        let heading = visit.isFirst
            ? "In the last day"
            : "Since \(ControlCenterStatus.clock(visit.since, now: now, calendar: calendar, locale: locale))"
        switch history {
        case .loading: return TodaySince(heading: heading, content: .loading)
        case .unavailable: return TodaySince(heading: heading, content: .unavailable)
        case .loaded(let runs):
            let changed = runs
                .filter { !$0.isSkip && ($0.commitsInWindow ?? 0) > 0 && $0.finishedAt > visit.since }
                .sorted { $0.finishedAt > $1.finishedAt }
            guard !changed.isEmpty else { return TodaySince(heading: heading, content: .nothing) }
            let rows = changed.prefix(maxRows).map { run in
                Row(id: run.id,
                    time: ControlCenterStatus.clock(run.finishedAt, now: now, calendar: calendar, locale: locale),
                    name: name(run),
                    detail: saved(run.commitsInWindow ?? 0))
            }
            return TodaySince(heading: heading, content: .rows(Array(rows), more: changed.count - rows.count))
        }
    }

    /// The name the run list and the Health page give the same run.
    static func name(_ run: RunLedgerEntry) -> String {
        DisplayName.ledgerRun(slot: run.slot, mode: run.mode, runner: run.runner, startedAt: run.startedAt)
            ?? DisplayName.slotKey(run.slot)
    }

    static func saved(_ changes: Int) -> String {
        changes == 1 ? "saved 1 change to your notes" : "saved \(changes) changes to your notes"
    }

    /// What the app knows of the run history, from the ledger service's state.
    static func history(_ state: RunLedgerService.State, lastLedger: RunLedger?) -> History {
        if let lastLedger { return .loaded(lastLedger.runs) }
        switch state {
        case .loading: return .loading
        case .loaded(let ledger): return .loaded(ledger.runs)
        case .unsupported, .failed: return .unavailable
        }
    }
}

/// When the owner last had the Control Center page in front of them, kept across
/// launches. A visit reads the time once, when it begins, and reports on
/// everything after it; the time moves forward only while the page is
/// actually on screen with its content read, so a page that was built but
/// never shown, or shown before its data arrived, hides nothing.
struct TodayLastLooked {
    struct Visit: Equatable {
        /// Runs that finished after this are "since you last looked".
        let since: Date
        /// Nothing was stored: the page has never been looked at.
        let isFirst: Bool
    }

    static let lastLookedKey = "today.lastLookedAt"
    static let visitSinceKey = "today.visitSince"
    /// Coming back within this long continues the visit: a glance at another
    /// page doesn't empty the list.
    static let continuesWithin: TimeInterval = 30 * 60
    /// How far back a first visit reports.
    static let firstWindow: TimeInterval = 24 * 3600

    let defaults: UserDefaults

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
    }

    var lastLooked: Date? { defaults.object(forKey: Self.lastLookedKey) as? Date }

    /// The window this appearance of the page reports on. Reading it never
    /// moves the last-looked time: only `markSeen` does.
    func beginVisit(now: Date = Date()) -> Visit {
        let visit = Self.visit(lastLooked: lastLooked,
                               visitSince: defaults.object(forKey: Self.visitSinceKey) as? Date, now: now)
        defaults.set(visit.since, forKey: Self.visitSinceKey)
        return visit
    }

    /// The page is on screen now. `shown` is false while its content hasn't
    /// been read or its window isn't in front, and then nothing is stored.
    func markSeen(now: Date = Date(), shown: Bool) {
        guard shown else { return }
        defaults.set(now, forKey: Self.lastLookedKey)
    }

    /// Whether the page counts as looked at: its run history has been read
    /// and its window is the one in front.
    static func isShown(historyRead: Bool, windowActive: Bool) -> Bool {
        historyRead && windowActive
    }

    static func visit(lastLooked: Date?, visitSince: Date?, now: Date) -> Visit {
        guard let lastLooked, lastLooked <= now else {
            return Visit(since: now.addingTimeInterval(-firstWindow), isFirst: true)
        }
        // Back within a few minutes: the same visit, with the same window.
        if now.timeIntervalSince(lastLooked) < continuesWithin, let visitSince, visitSince <= lastLooked {
            return Visit(since: visitSince, isFirst: false)
        }
        return Visit(since: lastLooked, isFirst: false)
    }
}
