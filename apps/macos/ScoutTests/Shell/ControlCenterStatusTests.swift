import Foundation
import Testing
@testable import Scout

/// The Control Center's one status line: the level, the sentence and whether
/// the owner has anything to do. Dates and names are invented.
@MainActor
@Suite("Control Center status line")
struct ControlCenterStatusTests {
    /// A fixed zone six hours behind UTC, so a local time never reads like
    /// the UTC one.
    private static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: -6 * 3600)!
        return calendar
    }
    private static let locale = Locale(identifier: "en_US")

    /// 2026-03-10, 9:30 in the morning in `calendar`'s zone.
    private static let now = Self.utc("2026-03-10T15:30:00Z")

    private static func utc(_ iso: String) -> Date {
        try! Date(iso, strategy: .iso8601)
    }

    nonisolated private static func runHealth(_ severity: DoctorReport.Severity,
                                  _ findings: [RunHealth.Finding] = []) -> RunHealth {
        RunHealth(severity: severity, evaluatedAt: "2026-03-10T15:30:00Z", lastOkAt: nil,
                  findings: findings, slots: [])
    }

    private static func finding(_ id: String, _ severity: String, since: String? = nil, until: String? = nil,
                                summary: String = "engine words") -> RunHealth.Finding {
        RunHealth.Finding(id: id, severity: severity, since: since, summary: summary,
                          fix: "Open Settings.", source: "schedule", detail: nil, log: nil, until: until)
    }

    /// The briefing that finished at 8:02 that morning.
    private static let finished = Run.make(type: .morningBriefing, startedAt: Self.utc("2026-03-10T13:55:00Z"),
                                           endedAt: Self.utc("2026-03-10T14:02:00Z"), status: .success)

    private static func status(
        loaded: Bool = true, runs: [Run] = [finished], today: [Run]? = nil,
        health: RunHealth? = runHealth(.green), firstSeen: [String: Date] = [:],
        ledgerRuns: [RunLedgerEntry] = [], alerts: [ConnectorAlert] = [], onBattery: Bool = false
    ) -> ControlCenterStatus {
        ControlCenterStatus.compose(loaded: loaded, runs: runs, todayRuns: today ?? runs, health: health,
                                    firstSeen: firstSeen, ledgerRuns: ledgerRuns, connectorAlerts: alerts,
                                    onBattery: onBattery, now: now, calendar: calendar, locale: locale)
    }

    // MARK: - The four states

    @Test("all well is one line that names when the last run finished")
    func allWell() {
        let status = Self.status()
        #expect(status.level == .ok)
        #expect(!status.needsAction)
        #expect(status.sentence.contains(Self.finished.displayName))
        #expect(status.sentence.contains("8:02"), "the local time, not 14:02 UTC: \(status.sentence)")
        #expect(!status.sentence.contains("14:02"))
        #expect(!status.sentence.contains("\n"))
    }

    @Test("a usage-limit pause is a notice that names the local resume time and asks for nothing")
    func pausedForUsageLimit() {
        let limited = Run.make(type: .consolidation, startedAt: Self.utc("2026-03-10T15:05:00Z"),
                               endedAt: Self.utc("2026-03-10T15:06:00Z"), status: .rateLimited)
        // The limit lifts at 19:00 UTC, which is 1:00 in the afternoon here.
        let paused = Self.finding(ControlCenterStatus.pausedFindingID, "yellow", since: "2026-03-10T15:05:00Z",
                                  until: "2026-03-10T19:00:00Z")
        let status = Self.status(runs: [limited, Self.finished], health: Self.runHealth(.yellow, [paused]))
        #expect(status.level == .notice)
        #expect(!status.needsAction)
        #expect(status.sentence.contains("paused until"))
        #expect(status.sentence.contains("1:00"), "the resume time in local time: \(status.sentence)")
        #expect(!status.sentence.contains("19:00"))
        #expect(!status.sentence.contains("7:00"))
        #expect(status.sentence.contains("Nothing to fix"))
    }

    @Test("a run that failed today is a problem with something to do")
    func failedToday() {
        let failed = Run.make(type: .consolidation, startedAt: Self.utc("2026-03-10T15:01:00Z"),
                              endedAt: Self.utc("2026-03-10T15:03:00Z"), status: .failure, exitCode: 1)
        let status = Self.status(runs: [failed, Self.finished])
        #expect(status.level == .problem)
        #expect(status.needsAction)
        #expect(status.sentence.contains(failed.displayName))
        #expect(status.sentence.contains("9:01"))
        #expect(status.sentence.contains("Details"))
    }

    @Test("before anything is read there is no verdict: not all well, no warning, no count")
    func notLoaded() {
        let empty = Self.status(loaded: false, runs: [], health: nil)
        #expect(empty.level == .loading)
        #expect(!empty.needsAction)
        #expect(empty.sentence == ControlCenterStatus.loadingSentence)
        #expect(!empty.sentence.localizedCaseInsensitiveContains("normally"))
        #expect(!empty.sentence.contains("0"))

        // Whatever happens to be in memory already, a half-read state says nothing.
        let failed = Run.make(startedAt: Self.utc("2026-03-10T15:01:00Z"), status: .failure, exitCode: 1)
        let alert = ConnectorAlert(ts: Self.now, level: .critical, connector: "github", reason: "down",
                                   firstSeen: Self.now)
        let half = Self.status(loaded: false, runs: [failed], health: Self.runHealth(.red, [
            Self.finding("gates.probe_unsafe", "red"),
        ]), alerts: [alert], onBattery: true)
        #expect(half == empty)
    }

    // MARK: - Loaded, with nothing to show

    @Test("a vault that has never run says so, without a warning")
    func neverRan() {
        let status = Self.status(runs: [])
        #expect(status.level == .ok)
        #expect(!status.needsAction)
        #expect(status.sentence == "Scout is set up and hasn't run yet.")
    }

    @Test("a run going now is named with its local start time")
    func runningNow() {
        let live = Run.make(type: .consolidation, startedAt: Self.utc("2026-03-10T15:20:00Z"), status: .running,
                            exitCode: nil)
        let status = Self.status(runs: [live, Self.finished])
        #expect(status.level == .ok)
        #expect(status.sentence.contains(live.displayName))
        #expect(status.sentence.contains("9:20"))
    }

    @Test("no run health to go by is a notice, never all well")
    func noRunHealth() {
        let status = Self.status(health: nil)
        #expect(status.level == .notice)
        #expect(!status.sentence.contains("normally"))
        #expect(status.sentence.contains("8:02"))
    }

    // MARK: - Usage limit

    @Test("the ledger's own reset time pauses the status when run health doesn't say")
    func pausedFromLedger() {
        let row = RunLedgerEntry(slot: "morning-briefing", startedAt: Self.utc("2026-03-10T15:05:00Z"),
                                 finishedAt: Self.utc("2026-03-10T15:06:00Z"), exitCode: 1, outcome: "failed",
                                 failureClass: "rate_limited", resetsAt: Self.utc("2026-03-11T13:00:00Z"))
        let status = Self.status(ledgerRuns: [row])
        #expect(status.level == .notice)
        #expect(!status.needsAction)
        #expect(status.sentence.contains("7:00"))
        #expect(status.sentence.contains("tomorrow"))
    }

    @Test("a limit that has already lifted is no longer a pause")
    func pauseOver() {
        let paused = Self.finding(ControlCenterStatus.pausedFindingID, "yellow", until: "2026-03-10T15:00:00Z")
        #expect(ControlCenterStatus.pause(runs: [], health: Self.runHealth(.yellow, [paused]), ledgerRuns: [],
                                          now: Self.now) == nil)
        let row = RunLedgerEntry(slot: "morning-briefing", startedAt: Self.utc("2026-03-10T10:05:00Z"),
                                 finishedAt: Self.utc("2026-03-10T10:06:00Z"), exitCode: 1, outcome: "failed",
                                 failureClass: "rate_limited", resetsAt: Self.utc("2026-03-10T15:00:00Z"))
        #expect(ControlCenterStatus.pause(runs: [], health: Self.runHealth(.green), ledgerRuns: [row],
                                          now: Self.now) == nil)
    }

    @Test("a paused schedule that is behind isn't a second problem")
    func pausedAndBehind() {
        let paused = Self.finding(ControlCenterStatus.pausedFindingID, "red", until: "2026-03-10T19:00:00Z")
        let stale = Self.finding("slot.stale:morning-briefing", "red", since: "2026-03-10T10:00:00Z")
        let seen = [stale.id: Self.now.addingTimeInterval(-3600)]
        let status = Self.status(health: Self.runHealth(.red, [paused, stale]), firstSeen: seen)
        #expect(status.level == .notice)
        #expect(!status.needsAction)
    }

    @Test("paused with something else red leads with the pause and says more is waiting")
    func pausedWithAnotherProblem() {
        let paused = Self.finding(ControlCenterStatus.pausedFindingID, "yellow", until: "2026-03-10T19:00:00Z")
        let other = Self.finding("engine.push_refused", "red", since: "2026-03-10T10:00:00Z")
        let seen = [other.id: Self.now.addingTimeInterval(-3600)]
        let status = Self.status(health: Self.runHealth(.red, [paused, other]), firstSeen: seen)
        #expect(status.level == .notice)
        #expect(status.needsAction)
        #expect(status.sentence.hasPrefix("Scout is paused until"), "\(status.sentence)")
        #expect(status.sentence.contains("Health page"))
        #expect(!status.sentence.contains("Nothing to fix"))
    }

    @Test("paused, but runs couldn't start anyway: the blocker is the news")
    func pausedButBlocked() {
        let paused = Self.finding(ControlCenterStatus.pausedFindingID, "yellow", until: "2026-03-10T19:00:00Z")
        let blocked = Self.finding("auth.expired", "red", since: "2026-03-10T10:00:00Z")
        let seen = [blocked.id: Self.now.addingTimeInterval(-3600)]
        let status = Self.status(health: Self.runHealth(.red, [paused, blocked]), firstSeen: seen)
        #expect(status.level == .problem)
        #expect(!status.sentence.hasPrefix("Scout is paused"))
    }

    // MARK: - Failures

    @Test("a failure that clears by itself is a notice with nothing to do")
    func softFailure() {
        let failed = Run.make(type: .consolidation, startedAt: Self.utc("2026-03-10T15:01:00Z"),
                              endedAt: Self.utc("2026-03-10T15:03:00Z"), status: .failure, exitCode: 1,
                              failureClass: "network")
        let status = Self.status(runs: [failed, Self.finished])
        #expect(status.level == .notice)
        #expect(!status.needsAction)
        #expect(status.sentence.contains(failed.displayName))
    }

    @Test("several failed runs are counted once, newest named")
    func severalFailures() {
        let first = Run.make(type: .morningBriefing, startedAt: Self.utc("2026-03-10T14:01:00Z"), status: .failure,
                             exitCode: 1)
        let second = Run.make(type: .consolidation, startedAt: Self.utc("2026-03-10T15:01:00Z"), status: .timeout,
                              exitCode: 1)
        let status = Self.status(runs: [second, first])
        #expect(status.level == .problem)
        #expect(status.sentence.contains("2 runs failed"))
        #expect(status.sentence.contains(second.displayName))
        #expect(status.sentence.contains("9:01"))
    }

    @Test("a safety skip is a problem: every later run stops the same way")
    func safetySkip() {
        let skipped = Run.make(type: .consolidation, startedAt: Self.utc("2026-03-10T15:00:00Z"),
                               endedAt: Self.utc("2026-03-10T15:00:00Z"), status: .skippedGates)
        let status = Self.status(runs: [skipped, Self.finished])
        #expect(status.level == .problem)
        #expect(status.needsAction)
    }

    @Test("a routine skip is still all well, and says it was skipped")
    func routineSkip() {
        let skipped = Run.make(type: .consolidation, startedAt: Self.utc("2026-03-10T15:00:00Z"),
                               endedAt: Self.utc("2026-03-10T15:00:00Z"), status: .skippedBudget)
        let status = Self.status(runs: [skipped, Self.finished])
        #expect(status.level == .ok)
        #expect(status.sentence.contains("skipped"))
    }

    // MARK: - Run health

    @Test("the engine's own sentence never reaches the status line")
    func engineWordsStayOnHealth() {
        let raw = Self.finding("checks.unknown_kind", "red", summary: "Run scoutctl doctor --fix in the vault.")
        let status = Self.status(health: Self.runHealth(.red, [raw]))
        #expect(status.level == .problem)
        #expect(status.needsAction)
        #expect(!status.sentence.contains("scoutctl"))
        #expect(status.sentence.contains("Details"))
    }

    @Test("yellow run health is a notice that counts what is worth a look")
    func worthALook() {
        let status = Self.status(health: Self.runHealth(.yellow, [
            Self.finding("checks.one", "yellow"), Self.finding("checks.two", "yellow"),
            Self.finding("checks.note", "note"),
        ]))
        #expect(status.level == .notice)
        #expect(!status.needsAction)
        #expect(status.sentence.contains("2 things"))
        #expect(!status.sentence.contains("engine words"))
    }

    // MARK: - Battery

    @Test("battery is mentioned only once a run was missed on it")
    func battery() {
        let stale = Self.finding("slot.stale:morning-briefing", "yellow", since: "2026-03-10T10:00:00Z")
        let lasted = [stale.id: Self.now.addingTimeInterval(-3600)]
        let fresh = [stale.id: Self.now.addingTimeInterval(-60)]
        let behind = Self.runHealth(.yellow, [stale])

        // On battery and nothing missed: all well, and not a word about power.
        let fine = Self.status(onBattery: true)
        #expect(fine.level == .ok)
        #expect(!fine.sentence.localizedCaseInsensitiveContains("battery"))

        // A missed run while on battery: the one thing to do is plug in.
        let missed = Self.status(health: behind, firstSeen: lasted, onBattery: true)
        #expect(missed.level == .notice)
        #expect(missed.needsAction)
        #expect(missed.sentence.contains("battery"))
        #expect(missed.sentence.contains("plug it in"))

        // The same missed run on mains power says nothing about the battery.
        let plugged = Self.status(health: behind, firstSeen: lasted, onBattery: false)
        #expect(!plugged.sentence.localizedCaseInsensitiveContains("battery"))

        // Just after a wake the scheduler can only look behind: not yet.
        let justWoke = Self.status(health: behind, firstSeen: fresh, onBattery: true)
        #expect(!justWoke.sentence.localizedCaseInsensitiveContains("battery"))
    }

    @Test("a red missed run on battery is a problem whose fix is to plug in")
    func batteryRed() {
        let stale = Self.finding("slot.stale:morning-briefing", "red", since: "2026-03-08T10:00:00Z")
        let seen = [stale.id: Self.now.addingTimeInterval(-3600)]
        let status = Self.status(health: Self.runHealth(.red, [stale]), firstSeen: seen, onBattery: true)
        #expect(status.level == .problem)
        #expect(status.needsAction)
        #expect(status.sentence.contains("plug it in"))
        #expect(!status.sentence.contains("engine words"))
    }

    // MARK: - Connectors

    @Test("a connector that is down is a problem; one that is only slow is a notice")
    func connectors() {
        let down = ConnectorAlert(ts: Self.now, level: .critical, connector: "github", reason: "down",
                                  firstSeen: Self.now)
        let slow = ConnectorAlert(ts: Self.now, level: .warning, connector: "linear", reason: "slow",
                                  firstSeen: Self.now)

        let critical = Self.status(alerts: [slow, down])
        #expect(critical.level == .problem)
        #expect(critical.needsAction)
        #expect(critical.sentence.contains(DisplayName.connector("github")))
        #expect(critical.sentence.contains("Connectors"))
        #expect(!critical.sentence.contains("down"), "the engine's reason stays behind Connectors")

        let warning = Self.status(alerts: [slow])
        #expect(warning.level == .notice)
        #expect(!warning.needsAction)
        #expect(warning.sentence.contains(DisplayName.connector("linear")))
    }

    // MARK: - Times

    @Test("a time on another day says which day")
    func clock() {
        func clock(_ iso: String) -> String {
            ControlCenterStatus.clock(Self.utc(iso), now: Self.now, calendar: Self.calendar, locale: Self.locale)
        }
        #expect(clock("2026-03-10T14:02:00Z").hasPrefix("8:02"))
        #expect(!clock("2026-03-10T14:02:00Z").contains("day"))
        #expect(clock("2026-03-11T13:00:00Z").hasSuffix("tomorrow"))
        #expect(clock("2026-03-10T04:03:00Z").hasSuffix("yesterday"))
        // 03:00 UTC on the 10th is still the evening of the 9th here.
        #expect(clock("2026-03-10T03:00:00Z").hasPrefix("9:00"))
        #expect(clock("2026-03-14T13:00:00Z").contains("Saturday"))
    }

    // MARK: - The schedule card before its first read

    @Test("the schedule card doesn't say research is missing before it has read the schedule")
    func researchNoteWaitsForTheSchedule() {
        #expect(!UpcomingStripView.showsResearchNote(hasLoaded: false, upcoming: []))
        #expect(UpcomingStripView.showsResearchNote(hasLoaded: true, upcoming: []))
    }

    @Test("the schedule knows it has been read after the first answer, an error included")
    func scheduleHasLoaded() async {
        let service = ScheduleService(scoutctl: URL(fileURLWithPath: "/usr/bin/env"), runner: ThrowingRunner(),
                                      argumentsPrefix: ["scoutctl"], clock: FixedScheduleClock())
        #expect(!service.hasLoaded)
        await service.refresh()
        #expect(service.hasLoaded)
    }
}
