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

    static func compose(_ ledger: RunLedger?, engine: HealthVerdict.EngineCheck = .done, broken: String? = nil,
                        waiting: Int = 0, fixes: Int = 0, zone: String = "America/New_York") -> HealthVerdict {
        HealthVerdict.compose(ledger: ledger, engineCheck: engine, broken: broken, waiting: waiting, fixes: fixes,
                              now: now, calendar: calendar(zone), locale: locale)
    }

    static let green = DoctorReport(severity: .green, errors: [], warnings: [])
}

@Suite("Health groups")
struct HealthGroupTests {
    /// The app's fallback table, for an engine that sends no group.
    @Test(arguments: [
        ("auth.expired", HealthGroup.broken),
        ("engine.review_pending", .waiting),
        ("engine.push_refused", .waiting),
        ("runs.paused", .fyi),
        ("runs.recurring", .fyi),
        ("slot.fired_silent:weekly-research", .fyi),
        ("changes.unbrokered_attribution", .fix),
        ("privacy.script-raw-kb-read:scripts/weekly-digest.py", .fix),
        ("privacy.script-raw-kb-read.internal", .fix),
        ("doctor.privacy-blocked", .guarded),
        ("doctor.kb-lint", .fix),
        // What the engine files as broken: never amber from an engine that sends no group.
        ("doctor.protection-off", .broken),
        ("doctor.privacy-unchecked", .broken),
        ("health.unavailable", .broken),
    ] as [(String, HealthGroup)])
    func knownIdsMapAsWritten(id: String, group: HealthGroup) {
        #expect(HealthGroup.resolve(engine: nil, kind: id, severity: .warning) == group)
    }

    /// A new row in the table gets a line in `knownIdsMapAsWritten`.
    @Test func theTableHoldsOnlyTheIdsAbove() {
        #expect(Set(HealthGroup.table.keys) == [
            "auth.expired", "engine.review_pending", "engine.push_refused",
            "runs.paused", "runs.recurring", "slot.fired_silent",
            "changes.unbrokered_attribution", "privacy.script-raw-kb-read", "privacy.script-raw-kb-read.internal",
            "doctor.privacy-blocked", "doctor.kb-lint",
            "doctor.protection-off", "doctor.privacy-unchecked", "health.unavailable",
        ])
    }

    /// Review focus: a kind the table doesn't know is shown open, never folded away.
    @Test(arguments: ["something.new", "slot.stale:morning-briefing", "slot.never_fired:weekly-research",
                      "protection.90742a4d3a52", "warning.69242de3f041", "warning.0", "error.0", "", ":x",
                      "runs.paused.later", "RUNS.PAUSED"])
    func anUnknownIdWaitsForTheOwner(id: String) {
        #expect(HealthGroup.resolve(engine: nil, kind: id, severity: .warning) == .waiting)
        #expect(HealthGroup.resolve(engine: nil, kind: id, severity: .problem) == .broken)
        #expect(HealthGroup.resolve(engine: nil, kind: id, severity: .note) == .fyi)
    }

    /// The engine's group wins; one this build doesn't know waits for the owner (review focus 2).
    @Test func theEnginesGroupWins() {
        for group in HealthGroup.allCases {
            let name = ["broken", "waiting", "fix", "guarded", "fyi"][group.rawValue]
            #expect(HealthGroup(engine: name) == group)
            #expect(HealthGroup.resolve(engine: name, kind: "auth.expired", severity: .problem) == group)
        }
        #expect(HealthGroup(engine: "someday") == nil)
        #expect(HealthGroup.resolve(engine: "someday", kind: "runs.paused", severity: .note) == .waiting)
    }

    /// Anything broken until the owner acts is never folded away, whatever the table says.
    @Test func aProblemIsNeverFoldedAway() {
        #expect(HealthGroup.resolve(engine: nil, kind: "slot.fired_silent:weekly-research", severity: .problem) == .broken)
        #expect(HealthGroup.resolve(engine: nil, kind: "changes.unbrokered_attribution", severity: .problem) == .fix)
    }

    @Test func titlesNotesAndOrder() {
        #expect(HealthGroup.allCases.map(\.title) == ["Scout isn't working", "Waiting for you", "Quick fixes",
                                                      "Stopped by Scout's safety checks", "For your information"])
        #expect(HealthGroup.allCases.filter(\.isFolded) == [.guarded, .fyi])
        #expect(HealthGroup.guarded.note == "Scout stopped these. Nothing got out.")
        #expect(HealthGroup.fyi.note == "These clear by themselves, or are here so you know.")
        #expect([HealthGroup.broken, .waiting, .fix].allSatisfy { $0.note == nil })
    }
}

@Suite("Health page groups")
struct HealthPanelGroupTests {
    private final class FixtureAnchor {}

    private static func doctorFixture() throws -> DoctorReport {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "doctor-run-health", withExtension: "json"))
        return try #require(DoctorReport.parse(stdout: try Data(contentsOf: url), stderr: Data()))
    }

    /// The engine's shared doctor fixture, sorted into the five groups.
    @Test func theSharedDoctorFixtureSortsIntoTheFiveGroups() throws {
        let doctor = try Self.doctorFixture()
        let model = HealthPanelModel(ledger: RunLedger(runs: [], health: doctor.runHealth), doctor: doctor, now: H.now)
        #expect(model.cardGroups.map(\.group) == [.broken, .waiting, .fix, .guarded, .fyi])
        let ids = Dictionary(uniqueKeysWithValues: model.cardGroups.map { ($0.group, $0.cards.map(\.id)) })
        // The expired sign-in stops every run.
        #expect(ids[.broken] == ["finding:auth.expired"])
        // The script that reads notes directly and mentions the network waits for the owner's review.
        // So does the engine branch a run made.
        #expect(ids[.waiting] == ["finding:engine.review_pending", "issue:warning.2"])
        // A schedule that hasn't run, with no cause the owner can't fix by checking again.
        #expect(ids[.fix] == ["finding:slot.stale:morning-briefing"])
        // What Scout stopped: a run's engine push, and the privacy check's block.
        #expect(ids[.guarded] == ["finding:engine.push_refused", "issue:warning.0"])
        // The Skip schedule the Mac slept through (its stale finding and its note), a run that didn't
        // record how it ended, the last update, and the scripts that send nothing. The two script
        // warnings sit in different groups now, so they are no longer one card.
        #expect(ids[.fyi] == ["finding:slot.asleep_skipped:dreaming-evening", "finding:slot.fired_silent:weekly-research",
                              "finding:slot.stale:dreaming-evening", "finding:update.last", "issue:note.0",
                              "issue:warning.1"])
        #expect(!model.cardGroups.flatMap(\.cards).contains { $0.id.hasPrefix("merged:") })
        // The reviewed warning is not a card.
        #expect(model.reviewedCards.map(\.id) == model.reviewedIssues.map { "issue:\($0.id)" })
        #expect(model.reviewedCards.count == 1)
        #expect(model.verdict.level == .problem)
        #expect(model.verdict.sentence.hasPrefix("Scout isn't working: "))
    }

    /// The engine's real findings about a Skip schedule the Mac slept through (the shared fixture):
    /// its row, its card, its plain problem and its note's card all say so, by the engine's cause.
    @Test func aSkipScheduleTheMacSleptThroughIsWordedFromTheSharedFixture() throws {
        let health = try #require(try Self.doctorFixture().runHealth)
        let stale = try #require(health.findings.first { $0.id == "slot.stale:dreaming-evening" })
        let note = try #require(health.findings.first { $0.id == "slot.asleep_skipped:dreaming-evening" })
        #expect(RunOutcomeDisplay.becauseAsleep(stale) && RunOutcomeDisplay.becauseAsleep(note))
        #expect(!health.findings.filter { !$0.id.hasSuffix(":dreaming-evening") }.contains(where: RunOutcomeDisplay.becauseAsleep))
        #expect(RunOutcomeDisplay.plainProblem(stale, now: H.now).fix == RunOutcomeDisplay.skipAsleepFix)
        let words = HealthPlainWords.words(for: stale, context: .init(runs: [], mode: nil, group: .waiting, now: H.now,
                                                                        calendar: .current, locale: Locale(identifier: "en_US")))
        #expect(words.line == RunOutcomeDisplay.skipAsleepFix)
        let model = HealthPanelModel(ledger: RunLedger(runs: [], health: health))
        let fyi = model.cardGroups.first { $0.group == .fyi }?.cards ?? []
        #expect(fyi.map { HealthPlainWords.words(for: $0, context: .init(group: .fyi)).title }
                .contains("Evening dreaming skipped a run: the Mac was asleep or off at its time, and it's set to Skip."))
        // The morning briefing's stale finding has no cause: it keeps the generic awake fix.
        let briefing = try #require(health.findings.first { $0.id == "slot.stale:morning-briefing" })
        #expect(RunOutcomeDisplay.plainProblem(briefing, now: H.now).fix != RunOutcomeDisplay.skipAsleepFix)
    }

    @Test func installWarningsAreWordedByTheEnginesOwnId() throws {
        let issues = HealthSummary(doctor: try Self.doctorFixture()).issues
        let kinds = Dictionary(uniqueKeysWithValues: issues.filter { $0.source == .install }.map { ($0.id, $0.kind) })
        #expect(kinds["warning.0"] == "doctor.privacy-blocked")
        #expect(kinds["warning.1"] == "privacy.script-raw-kb-read.internal")
        #expect(kinds["warning.2"] == "privacy.script-raw-kb-read")
        // An older engine names only the group's kind, or nothing: the plain warning stays unknown.
        let older = DoctorReport(severity: .yellow, errors: [], warnings: ["grouped", "plain"],
                                 warningGroups: [.init(kind: "privacy.script-raw-kb-read", summary: "grouped",
                                                       items: ["scripts/a.py", "scripts/b.py"])])
        let model = HealthPanelModel(ledger: H.ledger(), doctor: older, now: H.now)
        #expect(model.cardGroups.map(\.group) == [.waiting, .fix])
        #expect(model.cardGroups.first?.cards.map(\.id) == ["issue:warning.1"])
    }

    /// An engine error is broken: never folded away, and the verdict says so.
    @Test func anEngineErrorIsBroken() {
        let red = HealthPanelModel.Card.finding(H.finding("slot.fired_silent:weekly-research", "red"))
        #expect(HealthPanelModel.group(for: red) == .broken)
        let yellow = HealthPanelModel.Card.finding(H.finding("slot.fired_silent:weekly-research"))
        #expect(HealthPanelModel.group(for: yellow) == .fyi)
        let doctor = DoctorReport(severity: .red, errors: ["the scheduler job is missing"], warnings: [])
        let model = HealthPanelModel(ledger: H.ledger(), doctor: doctor, now: H.now)
        #expect(model.cardGroups.map(\.group) == [.broken])
        #expect(model.verdict.level == .problem && model.verdict.needsAction)
    }

    @Test func aGroupWithNoCardsIsNotDrawn() {
        let onlyQuiet = HealthPanelModel(ledger: H.ledger([H.finding("slot.fired_silent:weekly-research"),
                                                           H.finding("lease.held", "note")],
                                                          severity: .yellow),
                                         doctor: H.green, now: H.now)
        #expect(onlyQuiet.cardGroups.map(\.group) == [.fyi])
        #expect(HealthView.groupLabel(onlyQuiet.cardGroups[0]) == "For your information (2)")
        #expect(onlyQuiet.verdict.level == .ok)
        // Folded groups are never counted.
        #expect(onlyQuiet.verdict.sentence == "Scout is running normally")

        let none = HealthPanelModel(ledger: H.ledger(), doctor: H.green, now: H.now)
        #expect(none.cardGroups.isEmpty)
        #expect(none.verdict.sentence == "Scout is running normally")
    }

    @Test func anOpenGroupIsLabelledWithoutItsCount() {
        let model = HealthPanelModel(ledger: H.ledger([H.finding("runs.failed_today")], severity: .yellow),
                                     doctor: H.green, now: H.now)
        #expect(model.cardGroups.map(\.group) == [.waiting])
        #expect(HealthView.groupLabel(model.cardGroups[0]) == "Waiting for you")
        #expect(model.verdict.sentence == "1 thing waits for you")
    }

    /// The run ledger's shared fixture: every finding carries the engine's group.
    @Test func theSharedLedgerFixtureIsBrokenAndWaiting() throws {
        let model = HealthPanelModel(ledger: try RunLedgerContractTests.fixture(), doctor: H.green, now: H.now)
        #expect(model.cardGroups.map(\.group) == [.broken, .waiting, .guarded, .fyi])
        let ids = Dictionary(uniqueKeysWithValues: model.cardGroups.map { ($0.group, $0.cards.map(\.id)) })
        #expect(ids[.broken] == ["finding:gates.probe_unsafe"])
        #expect(ids[.waiting] == ["finding:run.integrity_restored"])
        #expect(ids[.guarded] == ["finding:agent_runtime.denied_calls"])
        #expect(ids[.fyi] == ["finding:lease.held", "finding:runs.failed_today"])
        #expect(model.verdict.level == .problem)
        #expect(model.verdict.sentence.hasPrefix("Scout isn't working: "))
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
        #expect(H.compose(nil, engine: .done, broken: "x", waiting: 3).level == .loading)
        let model = HealthPanelModel(ledger: nil)
        #expect(model.verdict.level == .loading && model.cardGroups.isEmpty)
    }

    @Test func untilTheEnginesOwnCheckAnswersItNeverSaysAllWell() {
        let v = H.compose(H.ledger(), engine: .pending)
        #expect(v.level == .loading)
        #expect(v.sentence == "Still checking Scout's engine…")
        #expect(!v.needsAction)
        // What the run history already shows is said, with the rest still owed.
        let some = H.compose(H.ledger(severity: .yellow), engine: .pending, waiting: 1)
        #expect(some.level == .needsYou)
        #expect(some.sentence == "1 thing waits for you. Still checking Scout's engine…")
        let model = HealthPanelModel(ledger: H.ledger(), doctor: nil, now: H.now)
        #expect(model.verdict.level == .loading)
        #expect(!model.verdict.sentence.contains("normally"))
    }

    @Test func anEngineCheckThatDidNotAnswerIsNotAllWell() {
        let v = H.compose(H.ledger(), engine: .failed)
        #expect(v.level == .problem && v.needsAction)
        #expect(!v.sentence.contains("normally"))
        let model = HealthPanelModel(ledger: H.ledger(), doctor: nil, doctorError: "no answer", now: H.now)
        #expect(model.verdict.level == v.level && model.verdict.sentence == v.sentence)
        let some = H.compose(H.ledger(severity: .yellow), engine: .failed, waiting: 2)
        #expect(some.sentence.hasPrefix("2 things wait for you. "))
    }

    // MARK: Nothing needs the reader

    @Test func allWell() {
        let v = H.compose(H.ledger())
        #expect(v.level == .ok && !v.needsAction)
        #expect(v.sentence == "Scout is running normally")
        // 13:04 UTC is 8:04 in New York, the same day.
        #expect(v.detail?.hasPrefix("Last finished run: Morning briefing, today at 8:04") == true)
    }

    @Test func quickFixesAloneSayScoutIsRunning() {
        let v = H.compose(H.ledger(severity: .yellow), fixes: 2)
        #expect(v.level == .needsYou && !v.needsAction)
        #expect(v.sentence == "Scout is running · 2 quick fixes")
    }

    @Test func noRunsYetIsNotCalledRunning() {
        let v = H.compose(H.ledger(runs: []))
        #expect(v.level == .ok)
        #expect(v.sentence == "No scheduled runs in the last two weeks.")
        #expect(v.detail == nil)
    }

    // MARK: Something needs the reader

    @Test func somethingWaitsForTheReader() {
        let one = H.compose(H.ledger(severity: .yellow), waiting: 1)
        #expect(one.level == .needsYou && one.needsAction)
        #expect(one.sentence == "1 thing waits for you")
        #expect(H.compose(H.ledger(severity: .yellow), waiting: 3, fixes: 1).sentence == "3 things wait for you · 1 quick fix")
    }

    @Test func somethingBrokenIsAProblem() {
        let v = H.compose(H.ledger([H.finding("gates.probe_unsafe", "red")], severity: .red),
                          broken: "Write protection isn't working", waiting: 2)
        #expect(v.level == .problem && v.needsAction)
        // Broken leads; what waits is behind it on the page.
        #expect(v.sentence == "Scout isn't working: Write protection isn't working")
    }

    @Test func runsThatCannotHappenSayWhy() {
        let signedOut = HealthPanelModel(ledger: H.ledger([H.finding("auth.expired", "red"),
                                                           H.finding(HealthVerdict.pausedFindingID)], severity: .red),
                                         doctor: H.green, now: H.now)
        #expect(signedOut.verdict.level == .problem)
        let title = signedOut.cardGroups.first?.cards.first.map {
            HealthPlainWords.words(for: $0, context: .init(group: .broken)).title
        }
        #expect(signedOut.verdict.sentence == "Scout isn't working: \(title ?? "")")

        let runs = [H.run(finished: "2026-11-15T13:00:00Z"),
                    H.run(outcome: "failed", failureClass: "timeout", finished: "2026-11-16T09:00:00Z"),
                    H.run(outcome: "failed", failureClass: "network", finished: "2026-11-16T13:00:00Z")]
        let failing = HealthPanelModel(ledger: H.ledger([H.finding("runs.failing", "red")], severity: .red, runs: runs),
                                       doctor: H.green, now: H.now)
        #expect(failing.verdict.level == .problem)
        #expect(failing.verdict.sentence.hasPrefix("Scout isn't working: "))
        // The model words the time in the machine's own zone (CI runs in UTC):
        // theLastFinishedRunIsTheNewestThatFinished pins the words in a fixed one.
        #expect(failing.verdict.detail?.hasPrefix(HealthVerdict.lastFinished(runs, now: H.now) ?? "-") == true)
        #expect(failing.verdict.detail?.hasPrefix("Last finished run: Morning briefing, ") == true)

        // A short streak the engine still calls a warning doesn't stop Scout.
        let early = HealthPanelModel(ledger: H.ledger([H.finding("runs.failing")], severity: .yellow), doctor: H.green, now: H.now)
        #expect(early.verdict.level == .needsYou)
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
        let waiting = H.compose(ledger, waiting: 2)
        #expect(waiting.level == .paused && waiting.needsAction)
        #expect(waiting.sentence.hasSuffix("start again by themselves. 2 things wait for you"))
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
        let model = HealthPanelModel(ledger: ledger, doctor: H.green, now: H.now)
        #expect(model.verdict.level == .paused && !model.verdict.needsAction)
        #expect(model.verdict.sentence.hasSuffix("Nothing to do."))
        #expect(model.cardGroups.map(\.group) == [.fyi])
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
