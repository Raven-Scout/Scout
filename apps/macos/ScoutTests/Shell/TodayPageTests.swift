import Foundation
import Testing
@testable import Scout

/// The Today page's sections: what each says from what the app holds, and
/// what none of them may claim before its data is read. Names, dates and
/// text are invented.
@MainActor
private enum T {
    /// A fixed zone six hours behind UTC, so a local time never reads like
    /// the UTC one.
    static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: -6 * 3600)!
        return calendar
    }
    static let locale = Locale(identifier: "en_US")

    static func utc(_ iso: String) -> Date {
        try! Date(iso, strategy: .iso8601)
    }

    /// 2026-03-10, 9:30 in the morning in `calendar`'s zone.
    static let now = utc("2026-03-10T15:30:00Z")

    static func scratchDefaults() -> UserDefaults {
        UserDefaults(suiteName: "scout.tests.today.\(UUID().uuidString)")!
    }

    static func run(_ slot: String, finished: String, commits: Int?, outcome: String = "ok") -> RunLedgerEntry {
        let end = utc(finished)
        return RunLedgerEntry(slot: slot, startedAt: end.addingTimeInterval(-300), finishedAt: end,
                              outcome: outcome, commitsInWindow: commits)
    }

    static func finding(_ id: String, _ severity: String, until: String? = nil) -> RunHealth.Finding {
        RunHealth.Finding(id: id, severity: severity, since: nil, summary: "engine words",
                          fix: "Open Settings.", source: "schedule", detail: nil, log: nil, until: until)
    }

    static func ledger(_ findings: [RunHealth.Finding], severity: DoctorReport.Severity = .red) -> RunLedger {
        RunLedger(runs: [], health: RunHealth(severity: severity, evaluatedAt: "2026-03-10T15:30:00Z",
                                              lastOkAt: nil, findings: findings, slots: []))
    }
}

// MARK: - Needs you

@MainActor
@Suite("Today — Needs you")
struct TodayNeedsYouTests {
    @Test("nothing waiting draws no row, so the section isn't drawn")
    func nothingWaiting() {
        #expect(TodayNeedsYou.rows().isEmpty)
        #expect(TodayNeedsYou.rows(healthFindings: [], sessions: 0, lab: 0, changes: 0).isEmpty)
    }

    @Test("a zero count draws no row beside the ones that have something")
    func zeroCountsLeftOut() {
        let rows = TodayNeedsYou.rows(sessions: 0, lab: 2, labProposals: 2, changes: 0)
        #expect(rows.map(\.destination) == [.lab])
        #expect(rows.first?.count == 2)
    }

    @Test("one row per page, each with the button that opens it, never more than five")
    func oneRowPerPage() {
        let rows = TodayNeedsYou.rows(healthFindings: ["auth.expired"], sessions: 1, lab: 3, labProposals: 3,
                                      changes: 2, engineNeedsAttention: true)
        #expect(rows.map(\.destination) == [.settings, .health, .changes, .lab, .sessions])
        #expect(rows.count <= TodayNeedsYou.maxRows)
        #expect(rows.map(\.button) == ["Open Settings", "Open Health", "Open Changes", "Open Lab", "Open Sessions"])
        #expect(Set(rows.map(\.id)).count == rows.count)
        // Six places can hold a decision; with every one of them waiting, five rows show.
        #expect(TodayNeedsYou.Destination.allCases.count == TodayNeedsYou.maxRows + 1)
        let all = TodayNeedsYou.rows(healthFindings: ["auth.expired"], sessions: 1, lab: 3, labProposals: 3,
                                     changes: 2, engineNeedsAttention: true, agentProposals: 2)
        #expect(all.count == TodayNeedsYou.maxRows)
    }

    @Test("each row is one plain sentence with its count")
    func sentences() {
        let rows = TodayNeedsYou.rows(sessions: 1, lab: 3, labProposals: 3, changes: 2)
        let byPage = Dictionary(uniqueKeysWithValues: rows.map { ($0.destination, $0.sentence) })
        #expect(byPage[.lab] == "3 research threads are proposed: accept or decline")
        // The Changes count holds the one-time question and harmful changes too, so it says "things".
        #expect(byPage[.changes] == "2 things on the Changes page need your OK or a second look")
        #expect(byPage[.sessions]?.hasPrefix("1 Claude session is ") == true)
        for row in rows {
            #expect(!row.sentence.contains("\n"))
            #expect(!row.sentence.hasSuffix("."))
        }
    }

    @Test("the Lab row says what its count is made of")
    func labParts() {
        #expect(TodayNeedsYou.labSentence(total: 1, proposals: 1, closeProposals: 0)
                == "1 research thread is proposed: accept or decline")
        let mixed = TodayNeedsYou.labSentence(total: 4, proposals: 1, closeProposals: 1)
        #expect(mixed.contains("1 research thread is proposed"))
        #expect(mixed.contains("closing 1 thread"))
        #expect(mixed.contains("2 replies"))
        // The list isn't read yet and the badge is: the count still gets a sentence.
        #expect(TodayNeedsYou.labSentence(total: 2, proposals: 0, closeProposals: 0).contains("2 replies"))
    }

    @Test("the Health row names one known thing and counts several, in no engine words")
    func healthSentence() {
        #expect(TodayNeedsYou.healthSentence(["auth.expired"]).contains("signed out of Claude"))
        #expect(TodayNeedsYou.healthSentence(["slot.stale:late-research"]) == "1 thing on the Health page needs you")
        let several = TodayNeedsYou.healthSentence(["auth.expired", "engine.review_pending"])
        #expect(several == "2 things on the Health page need you")
        for sentence in [several, TodayNeedsYou.healthSentence(["engine.push_refused"])] {
            #expect(!sentence.contains("auth."))
            #expect(!sentence.contains("engine."))
        }
    }

    @Test("the Health row counts what Health lists under Needs you, and nothing that clears by itself")
    func healthNeeds() {
        let ledger = T.ledger([T.finding("auth.expired", "red"),
                               T.finding(ControlCenterStatus.pausedFindingID, "red"),
                               T.finding("runs.recurring", "yellow"),
                               T.finding("slot.stale:late-research", "red")])
        #expect(TodayNeedsYou.healthNeeds(ledger: ledger, doctor: nil, paused: false)
                == ["auth.expired", "slot.stale:late-research"])
        // While a usage limit holds the runs, a schedule that is only behind isn't his to fix.
        #expect(TodayNeedsYou.healthNeeds(ledger: ledger, doctor: nil, paused: true) == ["auth.expired"])
    }

    @Test("before the run history is read the Health row claims nothing")
    func healthNeedsBeforeLoad() {
        #expect(TodayNeedsYou.healthNeeds(ledger: nil, doctor: nil, paused: false).isEmpty)
        #expect(TodayNeedsYou.rows(healthFindings: TodayNeedsYou.healthNeeds(ledger: nil, doctor: nil, paused: false))
            .isEmpty)
    }

    @Test("an engine warning that marks Settings and Health both is one row, not two")
    func engineWarningOnce() {
        // "" stands for an engine-check warning on the Health page (`healthNeeds`).
        let both = TodayNeedsYou.rows(healthFindings: [""], engineNeedsAttention: true)
        #expect(both.map(\.destination) == [.settings])
        let withFinding = TodayNeedsYou.rows(healthFindings: ["", "auth.expired"], engineNeedsAttention: true)
        #expect(withFinding.map(\.destination) == [.settings, .health])
        #expect(withFinding.last?.count == 1)
        #expect(TodayNeedsYou.rows(healthFindings: [""]).map(\.destination) == [.health])
    }
}

// MARK: - Since you last looked

@MainActor
@Suite("Today — Since you last looked")
struct TodaySinceTests {
    /// He last looked at 6:40 the evening before.
    private static let lastEvening = TodayLastLooked.Visit(since: T.utc("2026-03-10T00:40:00Z"), isFirst: false)

    private static func since(_ history: TodaySince.History,
                              visit: TodayLastLooked.Visit? = lastEvening) -> TodaySince {
        TodaySince.compose(history: history, visit: visit, now: T.now, calendar: T.calendar, locale: T.locale)
    }

    @Test("before the run history is read the section claims nothing")
    func loadingClaimsNothing() {
        #expect(Self.since(.loading).content == .loading)
        // Before the page has appeared there is no window to report on either.
        #expect(Self.since(.loaded([]), visit: nil).content == .loading)
        #expect(!TodaySince.loadingText.lowercased().contains("no run"))
        #expect(!TodaySince.loadingText.lowercased().contains("nothing"))
    }

    @Test("a run history that can't be read says so, not that nothing changed")
    func unavailable() {
        #expect(Self.since(.unavailable).content == .unavailable)
        #expect(TodaySince.history(.unsupported("old engine"), lastLedger: nil) == .unavailable)
        #expect(TodaySince.history(.failed("no answer"), lastLedger: nil) == .unavailable)
        #expect(TodaySince.history(.loading, lastLedger: nil) == .loading)
        // A refresh that fails keeps the last history the app read.
        let ledger = RunLedger(runs: [T.run("morning-briefing", finished: "2026-03-10T14:02:00Z", commits: 2)],
                               health: nil)
        #expect(TodaySince.history(.failed("no answer"), lastLedger: ledger) == .loaded(ledger.runs))
    }

    @Test("runs that changed nothing are left out, and the rest come newest first")
    func changedRunsNewestFirst() throws {
        let runs = [
            T.run("morning-briefing", finished: "2026-03-10T14:02:00Z", commits: 3),
            T.run("dreaming", finished: "2026-03-10T04:03:00Z", commits: 1),
            T.run("midday-consolidation", finished: "2026-03-10T15:05:00Z", commits: 0),
            T.run("evening-consolidation", finished: "2026-03-10T02:00:00Z", commits: nil),
            T.run("overnight-research", finished: "2026-03-10T07:00:00Z", commits: 4, outcome: "skipped_lock"),
            // Finished before he last looked.
            T.run("evening-consolidation", finished: "2026-03-09T23:00:00Z", commits: 5),
        ]
        let since = Self.since(.loaded(runs))
        guard case .rows(let rows, let more) = since.content else {
            Issue.record("expected rows: \(since.content)"); return
        }
        #expect(more == 0)
        #expect(rows.map(\.name) == [TodaySince.name(runs[0]), TodaySince.name(runs[1])])
        #expect(rows.map(\.detail) == ["saved 3 changes to your notes", "saved 1 change to your notes"])
        // Local time: 14:02 UTC is 8:02 in the morning here.
        #expect(rows[0].time.contains("8:02"))
        #expect(!rows[0].time.contains("14:02"))
        #expect(rows[1].time.contains("yesterday"))
        #expect(since.heading.hasPrefix("Since "))
        #expect(since.heading.contains("yesterday"))
    }

    @Test("a history with no run that changed anything says so in the heading's words")
    func nothingChanged() {
        let since = Self.since(.loaded([T.run("morning-briefing", finished: "2026-03-10T14:02:00Z", commits: 0)]))
        #expect(since.content == .nothing)
        #expect(since.nothingText.hasPrefix("No run has changed your notes since "))
        let first = Self.since(.loaded([]), visit: TodayLastLooked.Visit(since: T.now.addingTimeInterval(-86_400),
                                                                         isFirst: true))
        #expect(first.heading == "In the last day")
        #expect(first.nothingText == "No run has changed your notes in the last day.")
    }

    @Test("a long list is cut and says how many more there are")
    func cappedWithMore() {
        let runs = (0..<7).map { hour in
            T.run("morning-briefing", finished: "2026-03-10T0\(hour + 1):30:00Z", commits: 1)
        }
        guard case .rows(let rows, let more) = Self.since(.loaded(runs)).content else {
            Issue.record("expected rows"); return
        }
        #expect(rows.count == TodaySince.maxRows)
        #expect(more == runs.count - TodaySince.maxRows)
        #expect(Set(rows.map(\.id)).count == rows.count)
    }

    // MARK: Last looked

    @Test("a first visit reports on the last day and stores no last-looked time by reading")
    func firstVisit() {
        let defaults = T.scratchDefaults()
        let store = TodayLastLooked(defaults: defaults)
        let visit = store.beginVisit(now: T.now)
        #expect(visit.isFirst)
        #expect(visit.since == T.now.addingTimeInterval(-TodayLastLooked.firstWindow))
        #expect(store.lastLooked == nil, "reading the window must not count as looking")
    }

    @Test("the last-looked time doesn't move until the page has actually been shown")
    func notShownStoresNothing() {
        let store = TodayLastLooked(defaults: T.scratchDefaults())
        _ = store.beginVisit(now: T.now)
        // Built, but its history isn't read yet, or its window is behind another.
        #expect(!TodayLastLooked.isShown(historyRead: false, windowActive: true))
        #expect(!TodayLastLooked.isShown(historyRead: true, windowActive: false))
        store.markSeen(now: T.now, shown: TodayLastLooked.isShown(historyRead: false, windowActive: true))
        store.markSeen(now: T.now, shown: TodayLastLooked.isShown(historyRead: true, windowActive: false))
        #expect(store.lastLooked == nil)

        #expect(TodayLastLooked.isShown(historyRead: true, windowActive: true))
        store.markSeen(now: T.now, shown: true)
        #expect(store.lastLooked == T.now)
    }

    @Test("the next visit reports from the last look, and its window stays put while he reads")
    func nextVisitStartsAtLastLook() {
        let store = TodayLastLooked(defaults: T.scratchDefaults())
        let evening = T.utc("2026-03-10T00:40:00Z")
        _ = store.beginVisit(now: evening)
        store.markSeen(now: evening, shown: true)

        let morning = store.beginVisit(now: T.now)
        #expect(morning == TodayLastLooked.Visit(since: evening, isFirst: false))
        // Reading for ten minutes moves the last-looked time, not this visit's window.
        let later = T.now.addingTimeInterval(600)
        store.markSeen(now: later, shown: true)
        #expect(store.lastLooked == later)
        // A glance at another page and back continues the same visit.
        #expect(store.beginVisit(now: later.addingTimeInterval(120)) == morning)
        // Back after hours is a new look, from the last one.
        let afternoon = later.addingTimeInterval(4 * 3600)
        #expect(store.beginVisit(now: afternoon) == TodayLastLooked.Visit(since: later, isFirst: false))
    }

    @Test("a stored time in the future is treated as never having looked")
    func clockMovedBack() {
        let visit = TodayLastLooked.visit(lastLooked: T.now.addingTimeInterval(3600), visitSince: nil, now: T.now)
        #expect(visit.isFirst)
    }
}

// MARK: - The briefing: headline and focus

@MainActor
@Suite("Today — headline and focus")
struct TodayBriefingTests {
    nonisolated private static let stem = "2026-03-10"
    private static var today: Date { ActionItemsDay.date(fromStem: stem)! }

    private static func document(_ text: String, stem: String = stem) throws -> ActionItemsDocument {
        try ActionItemsParser.parse(text: text, sourceURL: URL(fileURLWithPath: "/tmp/action-items-\(stem).md"),
                                    sourceBytes: text.utf8.count)
    }

    private static let written = """
    # Action items

    **09:05 update:** Alex replied about PROJ-1234.

    **This run's headline:** The vendor contract is ready to sign, and Priya moved the review to Thursday.

    ## 💡 Today's Focus

    Three things matter most today.

    1. Sign the vendor contract.
    2. Reply to Priya about the review.
    3. Book the flight.
    4. Read Sam's draft.
    5. Close PROJ-1234.
    6. Tidy the backlog.

    ## 🔴 Urgent

    - [ ] [#AB12] **Sign the vendor contract**

    """

    private static let carried = """
    # Action items

    **Mechanical carry-forward** — materialized at 07:00 from [[action-items-2026-03-09]] (items carried forward, not re-verified).

    **This run's headline:** Yesterday's news.

    ## 💡 Today's Focus

    1. Sign the vendor contract.

    """

    @Test("the headline is the latest run's paragraph without its label")
    func headline() throws {
        let briefing = TodayBriefing.compose(try Self.document(Self.written), today: Self.today, locale: T.locale)
        #expect(briefing.availability == .loaded)
        #expect(briefing.headline?.hasPrefix("The vendor contract is ready to sign") == true)
        #expect(briefing.headline?.lowercased().contains("headline") == false)
        #expect(briefing.carriedNote == nil)
    }

    @Test("the label's own note on which run wrote it isn't part of the text")
    func headlineLabelVariants() {
        #expect(TodayBriefing.headline(["**This run's headline (the 11:00 run):** Two things moved."])
                == "Two things moved.")
        #expect(TodayBriefing.headline(["**This run’s headline** — Two things moved."]) == "Two things moved.")
        #expect(TodayBriefing.headline(["**09:05 update:** Alex replied."]) == nil)
        #expect(TodayBriefing.headline([]) == nil)
        // A later run's paragraph wins.
        #expect(TodayBriefing.headline(["**This run's headline:** First.", "**This run's headline:** Second."])
                == "Second.")
    }

    @Test("five ranked focus lines with their own numbers, and how many there are in all")
    func focusLines() throws {
        let briefing = TodayBriefing.compose(try Self.document(Self.written), today: Self.today, locale: T.locale)
        #expect(briefing.focus.count == TodayBriefing.maxFocus)
        #expect(briefing.focus.map(\.number) == [1, 2, 3, 4, 5])
        #expect(briefing.focus.first?.text == "Sign the vendor contract.")
        #expect(briefing.focusTotal == 6)
        // The paragraph above the list is prose, not a focus line.
        #expect(!briefing.focus.contains { $0.text.contains("Three things") })
        #expect(TodayFocusSection.title(briefing) == "Today's focus · 5")
    }

    @Test("a list carried forward from yesterday says so, and yesterday's headline isn't shown as today's")
    func carriedForward() throws {
        let briefing = TodayBriefing.compose(try Self.document(Self.carried), today: Self.today, locale: T.locale)
        #expect(briefing.carriedNote == "carried over from yesterday, not yet updated by a run")
        #expect(briefing.headline == nil)
        #expect(briefing.focus.map(\.text) == ["Sign the vendor contract."])
    }

    @Test("a list carried from further back names the day")
    func carriedFromEarlier() throws {
        let friday = try #require(ActionItemsDay.date(fromStem: "2026-03-06"))
        let note = TodayBriefing.carriedNote(from: friday, today: Self.today, locale: T.locale)
        #expect(note.hasPrefix("carried over from Friday, Mar 6"))
        #expect(TodayBriefing.carriedNote(from: nil, today: Self.today, locale: T.locale)
            .hasPrefix("carried over from an earlier day"))
    }

    @Test("before today's file is read the sections claim nothing")
    func notReadYet() throws {
        let today = Self.today
        #expect(TodayBriefing.compose(.idle, today: today).availability == .loading)
        #expect(TodayBriefing.compose(.loading(today), today: today).availability == .loading)
        // The service still holds another day's list (the Action Items page was showing it).
        let other = try Self.document(Self.written, stem: "2026-03-09")
        let stale = TodayBriefing.compose(.loaded(other), today: today)
        #expect(stale.availability == .loading)
        #expect(stale.focus.isEmpty)
        #expect(stale.headline == nil)
        #expect(TodayFocusSection.title(stale) == "Today's focus")
        #expect(!TodayBriefing.loadingText.lowercased().contains("no "))
    }

    @Test("a missing or unreadable file for today is said as that")
    func missingOrFailed() throws {
        let today = Self.today
        let url = URL(fileURLWithPath: "/tmp/action-items-\(Self.stem).md")
        #expect(TodayBriefing.compose(.missing(date: today, expectedURL: url), today: today).availability == .missing)
        #expect(TodayBriefing.compose(.failed(CocoaError(.fileReadUnknown)), today: today).availability == .failed)
        // Another day's file is missing: that says nothing about today's.
        let yesterday = try #require(ActionItemsDay.date(fromStem: "2026-03-09"))
        #expect(TodayBriefing.compose(.missing(date: yesterday, expectedURL: url), today: today).availability == .loading)
    }

    @Test("the page asks for today's list only when the service doesn't already hold an answer for today")
    func needsTodayLoad() throws {
        let today = Self.today
        let url = URL(fileURLWithPath: "/tmp/action-items-\(Self.stem).md")
        #expect(ControlCenterView.needsTodayLoad(.idle, today: today))
        #expect(!ControlCenterView.needsTodayLoad(.loading(today), today: today))
        #expect(!ControlCenterView.needsTodayLoad(.loaded(try Self.document(Self.written)), today: today))
        #expect(!ControlCenterView.needsTodayLoad(.missing(date: today, expectedURL: url), today: today))
        #expect(ControlCenterView.needsTodayLoad(.loaded(try Self.document(Self.written, stem: "2026-03-09")),
                                                 today: today))
    }
}

// MARK: - Next

@MainActor
@Suite("Today — Next line")
struct TodayNextTests {
    private static func coming(_ slot: String, _ type: RunType, at iso: String) -> UpcomingRun {
        UpcomingRun(id: "\(slot)-\(iso)", slotKey: slot, type: type, scheduledAt: T.utc(iso))
    }

    /// The consolidation at 11:00 local, tonight's dreaming, tomorrow's briefing and consolidation.
    private static let schedule = [
        coming("midday-consolidation", .consolidation, at: "2026-03-10T17:00:00Z"),
        coming("dreaming", .dreaming, at: "2026-03-11T04:00:00Z"),
        coming("morning-briefing", .morningBriefing, at: "2026-03-11T14:00:00Z"),
        coming("midday-consolidation", .consolidation, at: "2026-03-11T17:00:00Z"),
    ]

    private static func next(scheduleLoaded: Bool = true, historyLoaded: Bool = true,
                             upcoming: [UpcomingRun] = schedule, error: String? = nil,
                             pause: ControlCenterStatus.Pause? = nil) -> TodayNext {
        TodayNext.compose(scheduleLoaded: scheduleLoaded, historyLoaded: historyLoaded, upcoming: upcoming,
                          scheduleError: error, pause: pause, now: T.now, calendar: T.calendar, locale: T.locale)
    }

    @Test("the line names the next schedule and its local time")
    func nextRun() {
        let next = Self.next()
        #expect(next.kind == .next)
        #expect(next.line.hasPrefix("Next: \(Self.schedule[0].displayName) · "))
        #expect(next.line.contains("11:00"), "local time, not 17:00 UTC: \(next.line)")
        #expect(!next.line.contains("17:00"))
        #expect(!next.line.contains("midday-consolidation"))
    }

    @Test("Run now lists each schedule once, in the order they next run")
    func choices() {
        let next = Self.next()
        #expect(next.choices.map(\.slotKey) == ["midday-consolidation", "dreaming", "morning-briefing"])
        #expect(next.choices.map(\.name) == Self.schedule.prefix(3).map(\.displayName))
    }

    @Test("a run whose time has passed, or one started by hand, is never the next run")
    func skipsPastAndManual() {
        let next = Self.next(upcoming: [
            Self.coming("morning-briefing", .morningBriefing, at: "2026-03-10T14:00:00Z"),
            Self.coming("manual", .manual, at: "2026-03-10T16:00:00Z"),
            Self.coming("dreaming", .dreaming, at: "2026-03-11T04:00:00Z"),
        ])
        #expect(next.choices.map(\.slotKey) == ["dreaming"])
        #expect(next.line.hasPrefix("Next: \(DisplayName.slotKey("dreaming"))"))
    }

    @Test("while runs are paused the line says when they resume and offers no Run now")
    func paused() {
        // The limit lifts at 19:00 UTC, which is 1:00 in the afternoon here.
        let next = Self.next(pause: ControlCenterStatus.Pause(until: T.utc("2026-03-10T19:00:00Z"), hitAt: nil))
        #expect(next.kind == .paused)
        #expect(next.line.contains("1:00"))
        #expect(!next.line.hasPrefix("Next"))
        #expect(next.choices.isEmpty)
        let open = Self.next(pause: ControlCenterStatus.Pause(until: nil, hitAt: nil))
        #expect(open.kind == .paused)
        #expect(open.line.contains("usage limit"))
    }

    @Test("before the schedule and the run history are read the line promises nothing")
    func loading() {
        for next in [Self.next(scheduleLoaded: false), Self.next(historyLoaded: false),
                     Self.next(scheduleLoaded: false, upcoming: [])] {
            #expect(next.kind == .loading)
            #expect(next.line == TodayNext.loadingText)
            #expect(next.choices.isEmpty)
        }
    }

    @Test("an empty schedule and an unreadable one are told apart")
    func emptyOrUnreadable() {
        #expect(Self.next(upcoming: []).kind == .none)
        let failed = Self.next(upcoming: [], error: "no answer")
        #expect(failed.kind == .unavailable)
        #expect(!failed.line.contains("no answer"), "the engine's own words stay off the page")
    }
}

// MARK: - Runs card

@MainActor
@Suite("Today — Runs card")
struct TodayRunsTests {
    private static func coming(_ slot: String, _ type: RunType, at iso: String) -> UpcomingRun {
        UpcomingRun(id: "\(slot)-\(iso)", slotKey: slot, type: type, scheduledAt: T.utc(iso))
    }

    /// 11:00 and 10:00 PM today (local), 8:00 and 11:00 tomorrow.
    private static let schedule = [
        coming("midday-consolidation", .consolidation, at: "2026-03-10T17:00:00Z"),
        coming("dreaming", .dreaming, at: "2026-03-11T04:00:00Z"),
        coming("morning-briefing", .morningBriefing, at: "2026-03-11T14:00:00Z"),
        coming("midday-consolidation", .consolidation, at: "2026-03-11T17:00:00Z"),
    ]

    private static func runs(upcoming: [UpcomingRun] = schedule, historyLoaded: Bool = true,
                             ledger: [RunLedgerEntry] = [], pause: ControlCenterStatus.Pause? = nil) -> TodayRuns {
        let next = TodayNext.compose(scheduleLoaded: true, historyLoaded: historyLoaded, upcoming: upcoming,
                                     pause: pause, now: T.now, calendar: T.calendar, locale: T.locale)
        return TodayRuns.compose(next: next, upcoming: upcoming, historyLoaded: historyLoaded, ledgerRuns: ledger,
                                 pause: pause, now: T.now, calendar: T.calendar, locale: T.locale)
    }

    @Test("the next run is named with its local time and how long until it")
    func next() {
        let runs = Self.runs()
        #expect(runs.nextName == Self.schedule[0].displayName)
        #expect(runs.nextTime?.contains("11:00") == true)
        #expect(runs.countdown == "in 1 h 30 min")
    }

    @Test("the runs after the next one follow it, at most three, and say when a day turns")
    func later() {
        let runs = Self.runs()
        #expect(runs.later.map(\.name) == Self.schedule.dropFirst().map(\.displayName))
        #expect(runs.later[1].time.hasSuffix("tomorrow"))
        #expect(runs.laterHeading == "After that")
        let tonight = Self.runs(upcoming: Array(Self.schedule.prefix(2)))
        #expect(tonight.laterHeading == "Later today")
        #expect(tonight.later.count == 1)
    }

    @Test("while runs are paused the next run is the first after the pause, with the pause beside it")
    func paused() {
        // The limit lifts at 1:00 in the afternoon here, after the 11:00 run.
        let runs = Self.runs(pause: ControlCenterStatus.Pause(until: T.utc("2026-03-10T19:00:00Z"), hitAt: nil))
        #expect(runs.next.kind == .paused)
        #expect(runs.nextName == Self.schedule[1].displayName)
        #expect(runs.countdown == "in 12 h 30 min")
        #expect(runs.pauseNote?.contains("1:00") == true)
        #expect(runs.later.map(\.name) == Self.schedule.suffix(2).map(\.displayName))
        #expect(Self.runs().pauseNote == nil)
    }

    @Test("the latest runs come newest first, at most five, in the run rows' words")
    func recent() {
        let ledger = (1 ... 7).map { hour in
            T.run("morning-briefing", finished: String(format: "2026-03-10T%02d:00:00Z", hour + 6), commits: 0)
        }
        let runs = Self.runs(ledger: ledger)
        #expect(runs.recent.count == TodayRuns.recentLimit)
        #expect(runs.recent.first?.time.contains("7:00") == true, "\(runs.recent.first?.time ?? "")")
        #expect(runs.recent.allSatisfy { $0.outcome == HealthPanelModel.line(ledger[0]).outcome })
        #expect(Self.runs(historyLoaded: false, ledger: ledger).recent.isEmpty)
    }

    @Test("the countdown is in minutes, then hours and minutes, and gone a day or more ahead")
    func countdown() {
        let now = T.now
        #expect(TodayRuns.countdown(to: now.addingTimeInterval(30), now: now) == "in under a minute")
        #expect(TodayRuns.countdown(to: now.addingTimeInterval(12 * 60), now: now) == "in 12 min")
        #expect(TodayRuns.countdown(to: now.addingTimeInterval(3600), now: now) == "in 1 h")
        #expect(TodayRuns.countdown(to: now.addingTimeInterval(3600 + 4 * 60), now: now) == "in 1 h 4 min")
        #expect(TodayRuns.countdown(to: now.addingTimeInterval(25 * 3600), now: now) == nil)
        #expect(TodayRuns.countdown(to: now.addingTimeInterval(-60), now: now) == nil)
    }
}

// MARK: - The page

@MainActor
@Suite("Today — page")
struct TodayPageTests {
    @Test("the title's date is the weekday and the day, without a year or a time")
    func dateLine() {
        let line = ControlCenterView.dateLine(T.now, calendar: T.calendar, locale: T.locale)
        #expect(line == "Tuesday, March 10")
    }

    @Test("Since and Today's focus sit side by side at every real window width")
    func sectionsSideBySide() {
        #expect(ControlCenterView.sectionsSideBySide(pageWidth: nil))
        #expect(!ControlCenterView.sectionsSideBySide(pageWidth: 600))
        for window in LayoutSize.windowWidths {
            #expect(ControlCenterView.sectionsSideBySide(pageWidth: LayoutSize.pageWidth(window: window)))
        }
    }
}
