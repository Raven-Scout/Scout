import Foundation
import Testing
@testable import Scout

/// Shared stand-ins for the Health page's sentence and groups.
private enum H {
    static let locale = Locale(identifier: "en_US")
    static let now = date("2026-11-16T15:30:00Z")

    static func date(_ iso: String) -> Date { RunLedgerTime.parse(iso)! }

    static func calendar(_ zone: String = "America/New_York") -> Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: zone)!
        return calendar
    }

    static func finding(_ id: String, _ severity: String = "yellow", until: String? = nil,
                        since: String? = nil) -> RunHealth.Finding {
        .init(id: id, severity: severity, since: since, summary: "engine words for \(id)", fix: "engine fix",
              source: "ledger", until: until)
    }

    static func run(_ slot: String = "morning-briefing", outcome: String = "ok", failureClass: String? = "ok",
                    finished: String = "2026-11-16T13:04:00Z") -> RunLedgerEntry {
        RunLedgerEntry(slot: slot, startedAt: date(finished).addingTimeInterval(-240), finishedAt: date(finished),
                       outcome: outcome, failureClass: failureClass)
    }

    static func ledger(_ findings: [RunHealth.Finding] = [], severity: DoctorReport.Severity = .green,
                       runs: [RunLedgerEntry] = [run()]) -> RunLedger {
        RunLedger(runs: runs, health: RunHealth(severity: severity, evaluatedAt: "2026-11-16T15:30:00Z",
                                                lastOkAt: nil, findings: findings, slots: []))
    }

    static func compose(_ ledger: RunLedger?, engine: HealthVerdict.EngineCheck = .done, needsYou: Int = 0,
                        hasProblem: Bool = false, otherCards: Int = 0, zone: String = "America/New_York") -> HealthVerdict {
        HealthVerdict.compose(ledger: ledger, engineCheck: engine, needsYou: needsYou, hasProblem: hasProblem,
                              otherCards: otherCards, now: now, calendar: calendar(zone), locale: locale)
    }
}

@Suite("Health groups")
struct HealthGroupTests {
    @Test(arguments: [
        ("auth.expired", HealthGroup.needsYou),
        ("engine.review_pending", .needsYou),
        ("engine.push_refused", .needsYou),
        ("runs.paused", .noAction),
        ("runs.recurring", .noAction),
        ("slot.fired_silent:weekly-research", .noAction),
        ("changes.unbrokered_attribution", .upkeep),
        ("privacy.script-raw-kb-read:scripts/weekly-digest.py", .upkeep),
        ("privacy.script-raw-kb-read.internal", .upkeep),
        ("doctor.privacy-blocked", .noAction),
        ("doctor.kb-lint", .upkeep),
    ] as [(String, HealthGroup)])
    func knownIdsMapAsWritten(id: String, group: HealthGroup) {
        #expect(HealthGroup.group(forFindingID: id) == group)
    }

    /// A new row in the table gets a line in `knownIdsMapAsWritten`.
    @Test func theTableHoldsOnlyTheIdsAbove() {
        #expect(Set(HealthGroup.table.keys) == [
            "auth.expired", "engine.review_pending", "engine.push_refused",
            "runs.paused", "runs.recurring", "slot.fired_silent",
            "changes.unbrokered_attribution", "privacy.script-raw-kb-read", "privacy.script-raw-kb-read.internal",
            "doctor.privacy-blocked", "doctor.kb-lint",
        ])
    }

    /// Review focus: a kind the table doesn't know is shown open, never folded away.
    @Test(arguments: ["something.new", "slot.stale:morning-briefing", "slot.never_fired:weekly-research",
                      "protection.90742a4d3a52", "warning.69242de3f041", "warning.0", "error.0", "", ":x",
                      "runs.paused.later", "RUNS.PAUSED"])
    func anUnknownIdNeedsYou(id: String) {
        #expect(HealthGroup.group(forFindingID: id) == .needsYou)
    }

    @Test func titlesAndOrder() {
        #expect(HealthGroup.allCases.map(\.title) == ["Needs you", "No action needed", "Upkeep"])
        #expect(HealthGroup.needsYou.note == nil)
        #expect(HealthGroup.noAction.note != nil && HealthGroup.upkeep.note != nil)
    }
}

@Suite("Health page groups")
struct HealthPanelGroupTests {
    private final class FixtureAnchor {}

    private static func doctorFixture() throws -> DoctorReport {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "doctor-run-health", withExtension: "json"))
        return try #require(DoctorReport.parse(stdout: try Data(contentsOf: url), stderr: Data()))
    }

    /// The engine's shared doctor fixture, sorted by its own ids.
    @Test func theSharedDoctorFixtureSortsIntoThreeGroups() throws {
        let doctor = try Self.doctorFixture()
        let model = HealthPanelModel(ledger: RunLedger(runs: [], health: doctor.runHealth), doctor: doctor, now: H.now)
        #expect(model.cardGroups.map(\.group) == [.needsYou, .noAction, .upkeep])
        let ids = Dictionary(uniqueKeysWithValues: model.cardGroups.map { ($0.group, $0.cards.map(\.id)) })
        // The expired sign-in, and two schedules that haven't run (no row in the table): one the Mac slept
        // through while it is set to Skip.
        #expect(ids[.needsYou] == ["finding:auth.expired", "finding:slot.stale:dreaming-evening",
                                   "finding:slot.stale:morning-briefing"])
        // A run that didn't record how it ended, and the privacy check having stopped something.
        #expect(ids[.noAction] == ["finding:slot.fired_silent:weekly-research", "issue:warning.0"])
        // One script and a group of scripts that read notes directly: one card for both.
        #expect(ids[.upkeep] == ["merged:scripts"])
        let scripts = try #require(model.cardGroups.last?.cards.first)
        #expect(Set(scripts.parts.map(\.id)) == ["issue:warning.1", "issue:warning.2"])
        // The note and the reviewed warning are not cards.
        #expect(model.cardGroups.flatMap(\.cards).count == 6)
        #expect(model.reviewedCards.map(\.id) == model.reviewedIssues.map { "issue:\($0.id)" })
        #expect(model.reviewedCards.count == 1)
    }

    /// The engine's real findings about a Skip schedule the Mac slept through (the shared fixture):
    /// its row, its card, its plain problem and the Everything-else line all say so, by the engine's cause.
    @Test func aSkipScheduleTheMacSleptThroughIsWordedFromTheSharedFixture() throws {
        let health = try #require(try Self.doctorFixture().runHealth)
        let stale = try #require(health.findings.first { $0.id == "slot.stale:dreaming-evening" })
        let note = try #require(health.findings.first { $0.id == "slot.asleep_skipped:dreaming-evening" })
        #expect(RunOutcomeDisplay.becauseAsleep(stale) && RunOutcomeDisplay.becauseAsleep(note))
        #expect(!health.findings.filter { !$0.id.hasSuffix(":dreaming-evening") }.contains(where: RunOutcomeDisplay.becauseAsleep))
        #expect(RunOutcomeDisplay.plainProblem(stale, now: H.now).fix == RunOutcomeDisplay.skipAsleepFix)
        let words = HealthPlainWords.words(for: stale, context: .init(runs: [], mode: nil, group: .needsYou, now: H.now,
                                                                        calendar: .current, locale: Locale(identifier: "en_US")))
        #expect(words.line == RunOutcomeDisplay.skipAsleepFix)
        #expect(HealthPanelModel(ledger: RunLedger(runs: [], health: health)).everythingElse
                .contains("Evening dreaming skipped a run: the Mac was asleep or off at its time, and it's set to Skip."))
        // The morning briefing's stale finding has no cause: it keeps the generic awake fix.
        let briefing = try #require(health.findings.first { $0.id == "slot.stale:morning-briefing" })
        #expect(RunOutcomeDisplay.plainProblem(briefing, now: H.now).fix != RunOutcomeDisplay.skipAsleepFix)
    }

    @Test func installWarningsAreSortedByTheEnginesOwnId() throws {
        let ids = HealthPanelModel.engineIDs(try Self.doctorFixture())
        #expect(ids["warning.0"]?.hasPrefix("protection.") == true)
        #expect(ids["warning.1"] == "privacy.script-raw-kb-read.internal")
        #expect(ids["warning.2"] == "privacy.script-raw-kb-read:scripts/weekly-digest.py")
        #expect(HealthPanelModel.engineIDs(nil).isEmpty)
        // An older engine names only the group's kind, or nothing: the plain warning stays unknown.
        let older = DoctorReport(severity: .yellow, errors: [], warnings: ["grouped", "plain"],
                                 warningGroups: [.init(kind: "privacy.script-raw-kb-read", summary: "grouped",
                                                       items: ["scripts/a.py", "scripts/b.py"])])
        #expect(HealthPanelModel.engineIDs(older) == ["warning.0": "privacy.script-raw-kb-read"])
        let model = HealthPanelModel(ledger: H.ledger(), doctor: older, now: H.now)
        #expect(model.cardGroups.map(\.group) == [.needsYou, .upkeep])
        #expect(model.cardGroups.first?.cards.map(\.id) == ["issue:warning.1"])
    }

    /// Anything broken until the owner acts stays in "Needs you", whatever the table says.
    @Test func aProblemIsNeverFoldedAway() {
        let red = HealthPanelModel.Card.finding(H.finding("slot.fired_silent:weekly-research", "red"))
        #expect(HealthPanelModel.group(for: red) == .needsYou)
        let yellow = HealthPanelModel.Card.finding(H.finding("slot.fired_silent:weekly-research"))
        #expect(HealthPanelModel.group(for: yellow) == .noAction)
        let error = HealthPanelModel.Card.issue(.init(id: "error.0", severity: .problem, source: .install, title: "t"))
        #expect(HealthPanelModel.group(for: error) == .needsYou)
        let doctor = DoctorReport(severity: .red, errors: ["the scheduler job is missing"], warnings: [])
        let model = HealthPanelModel(ledger: H.ledger(), doctor: doctor, now: H.now)
        #expect(model.cardGroups.map(\.group) == [.needsYou])
        #expect(model.verdict.level == .problem && model.verdict.needsAction)
    }

    @Test func aGroupWithNoCardsIsNotDrawn() {
        let onlyQuiet = HealthPanelModel(ledger: H.ledger([H.finding("slot.fired_silent:weekly-research"),
                                                           H.finding("lease.held", "note")],
                                                          severity: .yellow),
                                         doctor: DoctorReport(severity: .green, errors: [], warnings: []), now: H.now)
        #expect(onlyQuiet.cardGroups.map(\.group) == [.noAction])
        #expect(HealthView.groupLabel(onlyQuiet.cardGroups[0]) == "No action needed (1)")
        #expect(onlyQuiet.verdict.level == .ok)
        #expect(onlyQuiet.verdict.sentence == "Nothing needs you.")

        let none = HealthPanelModel(ledger: H.ledger(), doctor: DoctorReport(severity: .green, errors: [], warnings: []),
                                    now: H.now)
        #expect(none.cardGroups.isEmpty)
        #expect(none.verdict.sentence == "Scout is running normally. Nothing needs you.")
    }

    /// The run ledger's shared fixture: every finding in it is one the table doesn't know.
    @Test func theSharedLedgerFixtureNeedsYou() throws {
        let model = HealthPanelModel(ledger: try RunLedgerContractTests.fixture(),
                                     doctor: DoctorReport(severity: .green, errors: [], warnings: []), now: H.now)
        #expect(model.cardGroups.map(\.group) == [.needsYou])
        #expect(model.cardGroups.first?.cards.map(\.id) == [
            "finding:gates.probe_unsafe", "finding:run.integrity_restored",
            "finding:agent_runtime.denied_calls", "finding:runs.failed_today",
        ])
        #expect(model.verdict.level == .problem)
        #expect(model.verdict.sentence == "Something is wrong with Scout. 4 things need you.")
    }
}

@Suite("Health verdict")
struct HealthVerdictTests {
    // MARK: Before the data has loaded (review focus: never "all well", a warning or a zero count)

    @Test func beforeTheRunHistoryLoadsItOnlySaysItIsReading() {
        let v = H.compose(nil, engine: .pending)
        #expect(v.level == .loading)
        #expect(v.sentence == HealthVerdict.loadingSentence)
        #expect(v.detail == nil && !v.needsAction)
        // Whatever the engine's own check says meanwhile.
        #expect(H.compose(nil, engine: .done, needsYou: 3, hasProblem: true).level == .loading)
        let model = HealthPanelModel(ledger: nil)
        #expect(model.verdict.level == .loading && model.cardGroups.isEmpty)
    }

    @Test func untilTheEnginesOwnCheckAnswersItNeverSaysAllWell() {
        let v = H.compose(H.ledger(), engine: .pending)
        #expect(v.level == .loading)
        #expect(v.sentence == "Still checking Scout's engine…")
        #expect(!v.needsAction)
        // What the run history already shows is said, with the rest still owed.
        let some = H.compose(H.ledger(severity: .yellow), engine: .pending, needsYou: 1)
        #expect(some.level == .needsYou)
        #expect(some.sentence == "1 thing needs you. Still checking Scout's engine…")
        let model = HealthPanelModel(ledger: H.ledger(), doctor: nil, now: H.now)
        #expect(model.verdict.level == .loading)
        #expect(!model.verdict.sentence.contains("Nothing needs you"))
    }

    @Test func anEngineCheckThatDidNotAnswerIsNotAllWell() {
        let v = H.compose(H.ledger(), engine: .failed)
        #expect(v.level == .problem && v.needsAction)
        #expect(!v.sentence.contains("Nothing needs you") && !v.sentence.contains("normally"))
        let model = HealthPanelModel(ledger: H.ledger(), doctor: nil, doctorError: "no answer", now: H.now)
        #expect(model.verdict.level == v.level && model.verdict.sentence == v.sentence)
        let some = H.compose(H.ledger(severity: .yellow), engine: .failed, needsYou: 2)
        #expect(some.sentence.hasPrefix("2 things need you. "))
    }

    // MARK: Nothing needs the reader

    @Test func allWell() {
        let v = H.compose(H.ledger())
        #expect(v.level == .ok && !v.needsAction)
        #expect(v.sentence == "Scout is running normally. Nothing needs you.")
        // 13:04 UTC is 8:04 in New York, the same day.
        #expect(v.detail?.hasPrefix("Last finished run: Morning briefing, today at 8:04") == true)
    }

    @Test func quietCardsDoNotNeedTheReaderButItIsNotCalledNormal() {
        let v = H.compose(H.ledger(severity: .yellow), otherCards: 2)
        #expect(v.level == .ok && !v.needsAction)
        #expect(v.sentence == "Nothing needs you.")
    }

    @Test func noRunsYetIsNotCalledRunning() {
        let v = H.compose(H.ledger(runs: []))
        #expect(v.level == .ok)
        #expect(v.sentence == "No scheduled runs in the last two weeks. Nothing needs you.")
        #expect(v.detail == nil)
    }

    // MARK: Something needs the reader

    @Test func somethingWaitsForTheReader() {
        let one = H.compose(H.ledger(severity: .yellow), needsYou: 1)
        #expect(one.level == .needsYou && one.needsAction)
        #expect(one.sentence == "1 thing needs you.")
        #expect(H.compose(H.ledger(severity: .yellow), needsYou: 3, otherCards: 4).sentence == "3 things need you.")
    }

    @Test func somethingBrokenIsAProblem() {
        let v = H.compose(H.ledger([H.finding("gates.probe_unsafe", "red")], severity: .red), needsYou: 2, hasProblem: true)
        #expect(v.level == .problem && v.needsAction)
        #expect(v.sentence == "Something is wrong with Scout. 2 things need you.")
    }

    @Test func runsThatCannotHappenSayWhy() {
        let signedOut = H.compose(H.ledger([H.finding("auth.expired", "red"), H.finding(HealthVerdict.pausedFindingID)],
                                           severity: .red), needsYou: 1, hasProblem: true)
        #expect(signedOut.level == .problem)
        #expect(signedOut.sentence == "\(ClaudeSignIn.cannotSignInTitle), so Scout isn't running. 1 thing needs you.")

        let runs = [H.run(finished: "2026-11-15T13:00:00Z"),
                    H.run(outcome: "failed", failureClass: "timeout", finished: "2026-11-16T09:00:00Z"),
                    H.run(outcome: "failed", failureClass: "network", finished: "2026-11-16T13:00:00Z")]
        let failing = H.compose(H.ledger([H.finding("runs.failing", "red")], severity: .red, runs: runs),
                                needsYou: 1, hasProblem: true)
        #expect(failing.level == .problem)
        #expect(failing.sentence == "Scheduled runs keep failing. \(DisplayName.failureClass("network").why) 1 thing needs you.")
        #expect(failing.detail?.hasPrefix("Last finished run: Morning briefing, yesterday at 8:00") == true)

        let stalled = H.compose(H.ledger([H.finding("scheduler.stalled", "red", since: "2026-11-16T10:30:00Z")],
                                         severity: .red), needsYou: 1, hasProblem: true)
        #expect(stalled.sentence == "Scout's scheduler hasn't run for 5 hours, so no runs are starting. 1 thing needs you.")

        // A short streak the engine still calls a warning doesn't stop Scout.
        let early = H.compose(H.ledger([H.finding("runs.failing")], severity: .yellow), needsYou: 1)
        #expect(early.level == .needsYou)
    }

    @Test func anEngineWithoutRunHealthCannotSay() {
        let v = H.compose(RunLedger(runs: [H.run()], health: nil))
        #expect(v.level == .unknown && !v.needsAction)
        #expect(v.sentence == "This engine doesn't report how scheduled runs are doing.")
    }

    // MARK: Paused by a usage limit

    @Test func aPauseNamesItsEndInLocalTimeAndAsksNothing() {
        let ledger = H.ledger([H.finding("engine.push_refused", "red"),
                               H.finding(HealthVerdict.pausedFindingID, until: "2026-11-17T12:00:00Z")], severity: .red)
        let v = H.compose(ledger)
        #expect(v.level == .paused && !v.needsAction)
        // 12:00 UTC the next day is 7:00 in the morning in New York.
        #expect(v.sentence.hasPrefix("Runs are paused until tomorrow at 7:00"))
        #expect(v.sentence.hasSuffix("by a Claude usage limit, and start again by themselves. Nothing to do."))
        #expect(!v.sentence.contains("12:00") && !v.sentence.contains("Z") && !v.sentence.contains("2026"))
        // The same instant on a Mac in another zone.
        #expect(H.compose(ledger, zone: "Europe/Prague").sentence.hasPrefix("Runs are paused until tomorrow at 1:00"))

        // A pause doesn't hide what waits for the owner.
        let waiting = H.compose(ledger, needsYou: 2, hasProblem: true)
        #expect(waiting.level == .paused && waiting.needsAction)
        #expect(waiting.sentence.hasSuffix("start again by themselves. 2 things need you."))
        // Nor does it claim "nothing to do" before the engine's own check is in.
        let early = H.compose(ledger, engine: .pending)
        #expect(early.level == .paused)
        #expect(!early.sentence.contains("Nothing to do") && early.sentence.hasSuffix("Still checking Scout's engine…"))
    }

    @Test func thePausedFindingIsReadThroughTheModel() {
        // The limit stopped two runs, with finished runs in between, before the pause.
        let runs = [H.run(outcome: "failed", failureClass: "rate_limited", finished: "2026-11-15T09:00:00Z"),
                    H.run(finished: "2026-11-15T13:00:00Z"),
                    H.run(outcome: "failed", failureClass: "rate_limited", finished: "2026-11-16T09:00:00Z"),
                    H.run(finished: "2026-11-16T13:04:00Z")]
        let ledger = H.ledger([H.finding(HealthVerdict.pausedFindingID, until: "2026-11-17T12:00:00Z"),
                               H.finding("runs.recurring")], severity: .yellow, runs: runs)
        let model = HealthPanelModel(ledger: ledger, doctor: DoctorReport(severity: .green, errors: [], warnings: []),
                                     now: H.now)
        #expect(model.verdict.level == .paused && !model.verdict.needsAction)
        #expect(model.verdict.sentence.hasSuffix("Nothing to do."))
        #expect(model.cardGroups.map(\.group) == [.noAction])
        // The pause and the runs the same limit stopped are one card.
        #expect(model.cardGroups.first?.cards.map(\.id) == ["merged:pause"])
    }

    @Test func aPauseWithoutAnEndOrPastItStillReadsPlainly() {
        #expect(HealthVerdict.pausedSentence(until: nil, now: H.now)
                == "Runs are paused by a Claude usage limit, and start again by themselves when it resets.")
        let past = HealthVerdict.pausedSentence(until: H.date("2026-11-16T12:00:00Z"), now: H.now,
                                                calendar: H.calendar(), locale: H.locale)
        #expect(past == "A Claude usage limit paused the runs. It has reset, and the next scheduled run picks up.")
        // An `until` this build can't read is treated as missing, never printed.
        let odd = H.compose(H.ledger([H.finding(HealthVerdict.pausedFindingID, until: "soon")], severity: .yellow))
        #expect(odd.sentence.hasPrefix("Runs are paused by a Claude usage limit"))
        #expect(!odd.sentence.contains("soon"))
    }

    // MARK: Times

    @Test(arguments: [
        ("2026-11-16T20:15:00Z", "today at 3:15"),
        ("2026-11-17T04:59:00Z", "today at 11:59"),       // still the 16th in New York
        ("2026-11-17T05:00:00Z", "tomorrow at 12:00"),
        ("2026-11-15T23:00:00Z", "yesterday at 6:00"),
        ("2026-11-19T12:00:00Z", "Thursday at 7:00"),
        ("2026-11-12T12:00:00Z", "Thursday at 7:00"),
        ("2026-11-30T12:00:00Z", "Nov 30 at 7:00"),
    ] as [(String, String)])
    func timesAreSaidInTheMacsOwnZone(iso: String, expected: String) {
        let said = HealthVerdict.when(H.date(iso), now: H.now, calendar: H.calendar(), locale: H.locale)
        #expect(said.hasPrefix(expected), "\(said)")
        #expect(said.hasSuffix("AM") || said.hasSuffix("PM"))
    }

    @Test func theLastFinishedRunIsTheNewestThatFinished() {
        let runs = [H.run("evening-consolidation", outcome: "failed", failureClass: "network", finished: "2026-11-16T14:00:00Z"),
                    H.run("morning-briefing", finished: "2026-11-16T13:04:00Z"),
                    H.run("weekly-research", finished: "2026-11-14T13:04:00Z")]
        let line = HealthVerdict.lastFinished(runs, now: H.now, calendar: H.calendar(), locale: H.locale)
        #expect(line?.hasPrefix("Last finished run: Morning briefing, today at 8:04") == true)
        #expect(HealthVerdict.lastFinished([runs[0]], now: H.now) == nil)
    }
}
