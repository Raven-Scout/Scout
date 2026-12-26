import Foundation
import Testing
@testable import Scout

/// UI audit R1 and Health groups step 1: one list of issues, in five groups, and one headline for
/// every health surface.
@Suite("Health summary")
struct HealthSummaryTests {
    private func finding(_ id: String, _ severity: String, _ summary: String) -> RunHealth.Finding {
        RunHealth.Finding(id: id, severity: severity, since: "2026-11-17T07:00:00Z", summary: summary, fix: "fix \(id)",
                          source: "ledger")
    }

    private func runs(_ severity: DoctorReport.Severity, _ findings: [RunHealth.Finding]) -> RunHealth {
        RunHealth(severity: severity, evaluatedAt: "2026-11-17T12:00:00Z", lastOkAt: nil, findings: findings, slots: [])
    }

    @Test func worstFirstWithRunsBeforeTheInstall() {
        let doctor = DoctorReport(severity: .red, errors: ["install error"], warnings: ["install warning"],
                                  runHealth: runs(.red, [finding("n", "note", "a note"), finding("w", "yellow", "a run warning"),
                                                         finding("r", "red", "a run problem")]))
        let s = HealthSummary(doctor: doctor)
        #expect(s.issues.map(\.title) == ["a run problem", "install error", "a run warning", "install warning", "a note"])
        // An engine with no groups: red and errors are broken, warnings wait for the owner, notes are FYI.
        #expect(s.issues.map(\.group) == [.broken, .broken, .waiting, .waiting, .fyi])
        #expect(s.count(.broken) == 2 && s.count(.waiting) == 2 && s.count(.fyi) == 1)
        #expect(s.severity == .red)
        // The reason is in the card's words; a finding no table words is "something … broken".
        #expect(s.reason == "Something in Scout's setup is broken")
        #expect(s.headline == "Scout isn't working: Something in Scout's setup is broken")
        #expect(s.issues.first?.since == "2026-11-17T07:00:00Z")
        #expect(s.issues.first?.fix == "fix r")
    }

    @Test func nothingWrongIsGreenWithNoReason() {
        let s = HealthSummary(doctor: DoctorReport(severity: .green, errors: [], warnings: [],
                                                   runHealth: runs(.green, [finding("n", "note", "a note")])))
        #expect(s.severity == .green && s.reason == nil && s.readyTitle == nil)
        #expect(s.headline == "Scout is running normally")   // a note is never counted
        #expect(HealthSummary(doctor: nil).issues.isEmpty)
    }

    @Test func aGroupedWarningIsOneIssueWithItsFiles() {
        let files = (1...34).map { "scripts/check-\($0).py" }
        let runners = ["run-a.sh", "run-b.sh"]
        let scriptsLine = "privacy: 34 vault scripts read the knowledge base directly …"
        let runnersLine = "privacy: 2 vault runners don't export SCOUT_READER=autonomous …"
        let futureLine = "something: 3 files do a new thing"
        let doctor = DoctorReport(severity: .yellow, errors: [], warnings: [scriptsLine, runnersLine, futureLine, "a lone warning"],
                                  warningGroups: [
                                      .init(kind: "privacy.script-raw-kb-read", summary: scriptsLine, items: files),
                                      .init(kind: "privacy.runner-no-reader", summary: runnersLine, items: runners),
                                      .init(kind: "future.kind", summary: futureLine, items: ["a", "b", "c"]),
                                  ])
        let s = HealthSummary(doctor: doctor)
        #expect(s.issues(.warning).count == 4)
        // What waits for the owner first; the scripts are a quick fix (the app's fallback table).
        #expect(s.issues.map(\.title) == [
            "2 run scripts in your Scout folder don't mark their reads as unattended",
            futureLine,   // a kind this build doesn't know keeps the engine's words
            "a lone warning",
            "34 scripts in your Scout folder read the knowledge base directly, without Scout's privacy labels",
        ])
        #expect(s.issues.map(\.group) == [.waiting, .waiting, .waiting, .fix])
        #expect(s.issues.map(\.items) == [runners, ["a", "b", "c"], [], files])
        #expect(s.issues[1].fix == nil)
        // The engine's fix for a runner names every export it needs (R1 review).
        #expect(s.issues[0].fix?.contains("export SCOUT_DATA_DIR=") == true)
        #expect(s.issues[0].fix?.contains("export SCOUT_MODE=") == true)
        #expect(s.issues[0].fix?.contains("export SCOUT_READER=autonomous") == true)
        #expect(s.headline == "3 things wait for you · 1 quick fix")
        #expect(s.issues.allSatisfy { $0.source == .install })
    }

    @Test func oneFileGroupsReadInTheSingular() {
        let issue = HealthSummary.issue(for: .init(kind: "privacy.script-raw-kb-read", summary: "s", items: ["scripts/x.py"]), id: "w")
        #expect(issue.title == "1 script in your Scout folder reads the knowledge base directly, without Scout's privacy labels")
        #expect(IssueFilesDisclosure.label(1) == "Show the file")
        #expect(IssueFilesDisclosure.label(34) == "Show all 34 files")
    }

    @Test func theHealthPageCanPassTheLedgersRunHealth() {
        let doctor = DoctorReport(severity: .yellow, errors: [], warnings: ["w"],
                                  runHealth: runs(.red, [finding("old", "red", "from the doctor")]))
        let ledger = runs(.yellow, [finding("runs.failed_today", "yellow", "from the ledger")])
        #expect(HealthSummary(doctor: doctor, runHealth: .some(ledger)).issues.map(\.title) == ["from the ledger", "w"])
        // An explicit "no run health" (a ledger without its block) doesn't fall back to the doctor's.
        #expect(HealthSummary(doctor: doctor, runHealth: .some(nil)).issues.map(\.title) == ["w"])
        #expect(HealthSummary(doctor: doctor).issues.map(\.title) == ["from the doctor", "w"])
    }

    // MARK: Lines run health already reports (spec §4.6.1, the item's `covered_by`)

    /// A doctor line whose item names the run-health check that already reports it is no card, no
    /// count and no headline of its own: the finding says it once, on every surface.
    @Test func aCoveredLineIsNoCardAndNoCount() throws {
        let probe = "gate probe failed: Scout couldn't check its write protection"
        let skipped = "the scheduled runs are skipped: the sandbox failed"
        let doctor = DoctorReport(
            severity: .red, errors: [skipped], warnings: [probe],
            runHealth: runs(.red, [finding("gates.probe_unsafe", "red", "The last scheduled run was skipped.")]),
            items: [.init(id: "error.a", check: "sandbox.status", group: "broken", severity: "red", text: skipped,
                          source: "error", coveredBy: "gates.probe_unsafe"),
                    .init(id: "warning.a", check: "gates.probe", group: "broken", severity: "yellow", text: probe,
                          source: "warning", coveredBy: "gates.probe_unsafe")])
        let shown = RunHealth.checks(doctor.runHealth)
        #expect(shown == ["gates.probe_unsafe"])
        #expect(doctor.isCovered("error", skipped, shown: shown) && doctor.isCovered("warning", probe, shown: shown))
        #expect(doctor.openErrors.isEmpty && doctor.openWarnings.isEmpty)
        let shared = HealthSummary(doctor: doctor)
        #expect(shared.issues.map(\.id) == ["gates.probe_unsafe.0"])
        #expect(shared.count(.broken) == 1)
        let page = HealthPanelModel(ledger: RunLedger(runs: [], health: doctor.runHealth), doctor: doctor, now: Date())
        #expect(page.cardGroups.flatMap(\.cards).map(\.id) == ["finding:gates.probe_unsafe"])

        let install = EngineInstall(root: URL(fileURLWithPath: "/tmp/engine"), scoutctl: URL(fileURLWithPath: "/tmp/engine/scoutctl"),
                                    python: nil, version: "0.20.0", vault: nil)
        let state = EngineState.managed(install, vaultBootstrapped: true)
        let settings = EngineSettingsModel(state: state, doctor: doctor, lastError: nil, bundledVersion: nil)
        #expect(settings.healthLabel == shared.headline)
        // The menu bar doesn't count the covered error as a problem with the engine.
        let status = ScoutStatus.derive(engine: state, doctor: doctor, doctorError: nil, latestRun: nil)
        #expect(!status.detail.contains("with the engine"))
        #expect(status.kind == .needsAttention)
    }

    /// The doctor saying a line is covered isn't enough: the run health the surface shows must hold
    /// that finding. A ledger that failed to load, or lags behind the doctor, leaves the line showing.
    @Test func aCoveredLineShowsWhenTheShownRunHealthLacksItsFinding() throws {
        let probe = "gate probe failed: Scout couldn't check its write protection"
        let doctor = DoctorReport(
            severity: .yellow, errors: [], warnings: [probe],
            runHealth: runs(.red, [finding("gates.probe_unsafe", "red", "The last scheduled run was skipped.")]),
            items: [.init(id: "warning.a", check: "gates.probe", group: "broken", severity: "yellow", text: probe,
                          source: "warning", coveredBy: "gates.probe_unsafe")])
        // The ledger lags: its run health has no gates.probe_unsafe.
        let lagging = runs(.yellow, [finding("runs.failed_today", "yellow", "A run failed today.")])
        let page = HealthPanelModel(ledger: RunLedger(runs: [], health: lagging), doctor: doctor, now: Date())
        let broken = try #require(page.cardGroups.first { $0.group == .broken })
        #expect(broken.cards.map(\.id) == ["issue:warning.0"])
        #expect(HealthSummary(doctor: doctor, runHealth: .some(lagging)).count(.broken) == 1)
        // The ledger failed to load: no run health, so nothing is covered.
        let failed = HealthPanelModel(ledger: nil, doctor: doctor, now: Date())
        #expect(failed.cardGroups.map(\.group) == [.broken])
        #expect(failed.cardGroups.first?.cards.map(\.id) == ["issue:warning.0"])
        #expect(HealthSummary(doctor: doctor, runHealth: .some(nil)).issues.map(\.id) == ["warning.0"])
        // A finding's check counts, not just its id.
        let byCheck = RunHealth(severity: .red, evaluatedAt: "x", lastOkAt: nil,
                                findings: [.init(id: "gates.probe_unsafe:morning-briefing", severity: "red", since: nil,
                                                 summary: "s", fix: "", source: "ledger")], slots: [])
        #expect(RunHealth.checks(byCheck) == ["gates.probe_unsafe"])
        #expect(HealthSummary(doctor: doctor, runHealth: .some(byCheck)).issues.map(\.id) == ["gates.probe_unsafe:morning-briefing.0"])
        // Settings and the menu bar use the doctor's own run health, which has the finding: hidden there.
        #expect(doctor.openWarnings.isEmpty)
        #expect(HealthSummary(doctor: doctor).issues.map(\.id) == ["gates.probe_unsafe.0"])
    }

    /// `covered_by: null`, and an item from an older engine with no `covered_by` at all: the line shows.
    @Test func anUncoveredLineStillShows() throws {
        let json = #"""
        {"severity": "yellow", "errors": [], "warnings": ["gate probe failed: x", "repo sync: y"],
         "items": [{"id": "w.0", "check": "gates.probe", "group": "broken", "severity": "yellow",
                    "text": "gate probe failed: x", "source": "warning", "covered_by": null},
                   {"id": "w.1", "check": "privacy.repo_sync_cache", "group": "fix", "severity": "yellow",
                    "text": "repo sync: y", "source": "warning"}]}
        """#
        let doctor = try #require(DoctorReport.parse(stdout: Data(json.utf8), stderr: Data()))
        #expect(doctor.items?.map(\.coveredBy) == [nil, nil])
        #expect(!doctor.isCovered("warning", "gate probe failed: x", shown: ["gates.probe_unsafe"]))
        #expect(!doctor.isCovered("warning", "repo sync: y", shown: ["gates.probe_unsafe"]))
        let shared = HealthSummary(doctor: doctor)
        #expect(shared.issues.map(\.id) == ["warning.0", "warning.1"])
        #expect(shared.issues.map(\.group) == [.broken, .fix])
        // A covered one decodes its check.
        let covered = try #require(DoctorReport.parse(stdout: Data(json.replacingOccurrences(of: #""covered_by": null"#,
                                                                                           with: #""covered_by": "sandbox.failed""#).utf8),
                                                      stderr: Data()))
        #expect(covered.items?.first?.coveredBy == "sandbox.failed")
        let sandbox = RunHealth(severity: .red, evaluatedAt: "2026-11-17T12:00:00Z", lastOkAt: nil,
                                findings: [finding("sandbox.failed", "red", "The run sandbox failed.")], slots: [])
        #expect(HealthSummary(doctor: covered, runHealth: .some(sandbox)).issues.map(\.id) == ["sandbox.failed.0", "warning.1"])
    }

    /// What the engine files as broken stays broken from an older engine that sends no group: never
    /// amber. The sandbox's status notes stay notes.
    @Test func brokenProtectionLinesAreBrokenWithoutTheEnginesGroup() {
        let withGroup = DoctorReport(severity: .yellow, errors: [], warnings: ["run sandbox: failed"],
                                     items: [.init(id: "w", check: "sandbox.status", group: "broken", severity: "yellow",
                                                   text: "run sandbox: failed", source: "warning")])
        #expect(HealthSummary(doctor: withGroup).issues.first?.group == .broken)
        let older = DoctorReport(
            severity: .yellow, errors: [],
            warnings: ["gate probe failed: the probe couldn't start",
                       "write protection is off. Scheduled runs are skipped until `scoutctl sandbox status` says it works",
                       "privacy: 3 saves in the last 7 days were made while the privacy check could not run"],
            notes: ["run sandbox: enforced (this session runs inside it)", "gate probe passed",
                    "run health could not be evaluated: KeyError"])
        let issues = HealthSummary(doctor: older).issues
        let groups = Dictionary(uniqueKeysWithValues: issues.map { ($0.id, $0.group) })
        #expect(groups["warning.0"] == .broken && groups["warning.1"] == .broken && groups["warning.2"] == .broken)
        #expect(groups["note.2"] == .broken)
        #expect(groups["note.0"] == .fyi && groups["note.1"] == .fyi)
        #expect(issues.first { $0.id == "warning.0" }?.kind == "doctor.protection-off")
        // An engine error no table knows is broken too.
        let error = HealthSummary(doctor: DoctorReport(severity: .red, errors: ["something new broke"], warnings: []))
        #expect(error.issues.first?.group == .broken)
    }

    /// The engine's run-health check failing is broken, and its exception never reaches a title:
    /// not the Settings headline, the menu bar or the card. It is under Technical details (spec §4.2).
    @Test func aRunHealthCheckThatFailedNeverShowsItsException() throws {
        let raw = "run health could not be evaluated: KeyError('slots') in scout/health.py"
        let doctor = DoctorReport(severity: .green, errors: [], warnings: [], notes: [raw],
                                  items: [.init(id: "note.x", check: "health.unavailable", group: "broken", severity: "note",
                                                action: HealthAction(kind: "investigate"), text: raw, source: "note")])
        let shared = HealthSummary(doctor: doctor)
        let issue = try #require(shared.issues.first)
        #expect(issue.group == .broken && issue.kind == "health.unavailable")
        #expect(shared.headline == "Scout isn't working: Scout couldn't check its health")
        #expect(shared.reason == "Scout couldn't check its health")

        let install = EngineInstall(root: URL(fileURLWithPath: "/tmp/engine"), scoutctl: URL(fileURLWithPath: "/tmp/engine/scoutctl"),
                                    python: nil, version: "0.20.0", vault: nil)
        let state = EngineState.managed(install, vaultBootstrapped: true)
        let settings = EngineSettingsModel(state: state, doctor: doctor, lastError: nil, bundledVersion: nil)
        #expect(settings.healthLabel == shared.headline)
        let status = ScoutStatus.derive(engine: state, doctor: doctor, doctorError: nil, latestRun: nil)
        for text in [settings.healthLabel, status.title, status.detail] {
            #expect(!text.contains("KeyError") && !text.contains("could not be evaluated"), "\(text)")
        }
        // The raw text is under Technical details.
        let card = HealthSummary.card(issue)
        #expect(HealthCardDetails(card: card).parts.map(\.summary) == [raw])
        // An older engine that sends no check: the line's opening words name it.
        let older = HealthSummary(doctor: DoctorReport(severity: .yellow, errors: [], warnings: [raw]))
        #expect(older.issues.first?.kind == "health.unavailable")
        #expect(HealthSummary.plainTitle(try #require(older.issues.first)) == "Scout couldn't check its health")
    }

    /// The acceptance case from the audit: every surface, one headline and one reason (spec §4.6.5).
    @Test func everySurfaceTellsTheSameStory() throws {
        let summaryLine = "privacy: 34 vault scripts read the knowledge base directly …"
        let doctor = DoctorReport(
            severity: .yellow, errors: [], warnings: [summaryLine],
            runHealth: runs(.yellow, [finding("runs.failed_today", "yellow",
                                              "morning-briefing (at 08:00, unknown) failed today and hasn't finished a run since.")]),
            warningGroups: [.init(kind: "privacy.script-raw-kb-read", summary: summaryLine, items: (1...34).map { "s\($0)" })])
        let install = EngineInstall(root: URL(fileURLWithPath: "/tmp/engine"), scoutctl: URL(fileURLWithPath: "/tmp/engine/scoutctl"),
                                    python: nil, version: "0.20.0", vault: nil)
        let state = EngineState.managed(install, vaultBootstrapped: true)

        let shared = HealthSummary(doctor: doctor)
        let settings = EngineSettingsModel(state: state, doctor: doctor, lastError: nil, bundledVersion: nil)
        #expect(settings.healthLabel == "1 thing waits for you · 1 quick fix")

        let doctorWindow = DoctorPresentation(state: state, doctor: doctor, lastError: nil)
        #expect(doctorWindow.headline == settings.healthLabel)

        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let ok = Run.make(type: .consolidation, startedAt: now.addingTimeInterval(-600), endedAt: now.addingTimeInterval(-60),
                          status: .success)
        let status = ScoutStatus.derive(engine: state, doctor: doctor, doctorError: nil, latestRun: ok, now: now)
        #expect(status.title == "Ready · 1 waits for you")
        #expect(status.detail == shared.reason)
        #expect(shared.reason == HealthSummary.plainTitle(shared.issues[0]))

        let ledger = try RunLedgerContractTests.fixture()
        let page = HealthPanelModel(ledger: ledger, doctor: doctor)
        let pageSummary = HealthSummary(doctor: doctor, runHealth: .some(ledger.health), runs: ledger.runs)
        #expect(page.verdict.sentence.contains(pageSummary.headline))
        #expect(pageSummary.issues.filter { $0.source == .install }.map(\.title)
                == ["34 scripts in your Scout folder read the knowledge base directly, without Scout's privacy labels"])
        #expect(page.cardGroups.flatMap(\.cards).flatMap(\.parts).contains { $0.id == "issue:warning.0" })
    }

    // MARK: Risk and reviews (UI audit R13)

    @Test func installWarningsListHighestRiskFirstAndReviewedOnesCountForNothing() {
        let low = "privacy: 30 vault scripts read … but mention no way to send …"
        let high = "privacy: scripts/digest.py reads the knowledge base directly …"
        let medium = "runner backup present: run-scout.sh.bak.1"
        let reviewed = "a warning the owner looked at"
        func entry(_ id: String, _ kind: String, _ risk: DoctorReport.Risk, _ summary: String, items: [String] = [],
                   reviewedAt: Date? = nil) -> DoctorReport.TriageEntry {
            .init(id: id, kind: kind, risk: risk, reason: "because", summary: summary, items: items,
                  fingerprint: "0123456789abcdef", reviewedAt: reviewedAt)
        }
        let files = (1...30).map { "scripts/c\($0).py" }
        let doctor = DoctorReport(
            severity: .yellow, errors: [], warnings: [low, medium, high],
            warningGroups: [.init(kind: "privacy.script-raw-kb-read.internal", summary: low, items: files)],
            warningTriage: [
                entry("privacy.script-raw-kb-read:scripts/digest.py", "privacy.script-raw-kb-read", .high, high,
                      items: ["scripts/digest.py"]),
                entry("warning.a", "install", .medium, medium),
                entry("warning.b", "install", .medium, reviewed, reviewedAt: Date(timeIntervalSince1970: 1_800_000_000)),
                entry("privacy.script-raw-kb-read.internal", "privacy.script-raw-kb-read.internal", .low, low, items: files),
            ])
        let s = HealthSummary(doctor: doctor)
        // By group first (the backup waits for the owner, the scripts are quick fixes), then risk.
        #expect(s.issues.map(\.risk) == [.medium, .high, .low])
        #expect(s.issues.map(\.title) == [
            medium,
            "1 script in your Scout folder reads the knowledge base directly, without Scout's privacy labels",
            "30 scripts in your Scout folder read the knowledge base directly, but mention no way to send what they read",
        ])
        #expect(s.issues.last?.items == files)
        #expect(s.issues.last?.fix?.contains("mark this reviewed") == true)
        #expect(s.issues.allSatisfy { $0.riskReason == "because" && $0.review != nil && $0.reviewedAt == nil })
        #expect(s.issues[1].review == .init(id: "privacy.script-raw-kb-read:scripts/digest.py", fingerprint: "0123456789abcdef"))
        #expect(s.issues(.warning).count == 3)
        #expect(s.reviewed.map(\.title) == [reviewed])
        #expect(s.reviewed.first?.reviewedAt == Date(timeIntervalSince1970: 1_800_000_000))
        #expect(s.reviewed.first?.review?.id == "warning.b")
        // The Health page lists the reviewed ones apart, for "Show again".
        let page = HealthPanelModel(ledger: nil, doctor: doctor)
        #expect(page.reviewedIssues.map(\.title) == [reviewed])
        #expect(page.cardGroups.flatMap(\.cards).flatMap(\.parts).count == 3)
    }

    @Test func anOlderEngineWithoutTriageKeepsTheDoctorsOrder() {
        let doctor = DoctorReport(severity: .yellow, errors: [], warnings: ["b", "a"])
        let s = HealthSummary(doctor: doctor)
        #expect(s.issues.map(\.title) == ["b", "a"])
        #expect(s.issues.allSatisfy { $0.risk == nil && $0.review == nil })
        #expect(s.reviewed.isEmpty)
    }

    @Test func aRunProtectionWarningOffersNoReview() {
        let line = "privacy: 2 blocked outbound checks or denied reads in the last 7 days …"
        let doctor = DoctorReport(severity: .yellow, errors: [], warnings: [line], warningTriage: [
            .init(id: "protection.abc", kind: "protection", risk: .high, reason: "it can't be marked reviewed",
                  summary: line, fingerprint: "0123456789abcdef", reviewable: false),
        ])
        let issue = HealthSummary(doctor: doctor).issues.first
        #expect(issue?.risk == .high && issue?.review == nil && issue?.title == line)
    }

    // MARK: Health groups step 1 (spec 2026-12-12)

    /// Review focus 1: an engine with no groups and no items still puts every item in a group, and
    /// the headline counts them.
    @Test func anOldEnginesItemsAllLandInAGroupAndAreCounted() {
        let doctor = DoctorReport(severity: .yellow, errors: [], warnings: ["an install warning"],
                                  runHealth: runs(.yellow, [finding("runs.failed_today", "yellow", "a run failed today"),
                                                            finding("changes.unbrokered_attribution", "yellow", "commits"),
                                                            finding("runs.paused", "yellow", "paused")]),
                                  notes: ["a note"])
        #expect(doctor.items == nil)
        let s = HealthSummary(doctor: doctor)
        #expect(s.issues.count == 5)
        #expect(s.issues.map(\.group) == [.waiting, .waiting, .fix, .fyi, .fyi])
        #expect(s.count(.waiting) == 2 && s.count(.fix) == 1)
        #expect(s.headline == "2 things wait for you · 1 quick fix")
        #expect(s.readyTitle == "Ready · 2 wait for you")
    }

    /// The engine's group wins over the app's table, and its item gives an install line its group.
    @Test func theEnginesGroupsAreUsedWhenSent() {
        var f = finding("runs.paused", "yellow", "paused")
        f = RunHealth.Finding(id: f.id, severity: f.severity, since: f.since, summary: f.summary, fix: f.fix,
                              source: f.source, check: "runs.paused", group: "broken")
        let doctor = DoctorReport(severity: .yellow, errors: [], warnings: ["w"], runHealth: runs(.yellow, [f]),
                                  items: [.init(id: "warning.x", check: "install.runner_backup", group: "guarded",
                                                text: "w", source: "warning")])
        let s = HealthSummary(doctor: doctor)
        #expect(s.issues.map(\.group) == [.broken, .guarded])
        #expect(s.issues[1].check == "install.runner_backup")
        #expect(s.headline.hasPrefix("Scout isn't working: "))
        // Only quick fixes: running, with the count.
        #expect(HealthSummary.headline(broken: nil, waiting: 0, fixes: 2) == "Scout is running · 2 quick fixes")
        #expect(HealthSummary.headline(broken: nil, waiting: 1, fixes: 0) == "1 thing waits for you")
    }

    /// Review focus 2: a group or action this build doesn't know waits for the owner, with no special button.
    @Test func anUnknownGroupOrActionWaitsWithNoSpecialButton() {
        let plain = RunHealth.Finding(id: "something.new", severity: "yellow", since: nil, summary: "s", fix: "", source: "x")
        let odd = RunHealth.Finding(id: "something.new", severity: "yellow", since: nil, summary: "s", fix: "", source: "x",
                                    group: "someday", action: HealthAction(kind: "teleport", target: "x"))
        #expect(HealthGroup.of(odd) == .waiting)
        let s = HealthSummary(doctor: DoctorReport(severity: .yellow, errors: [], warnings: [], runHealth: runs(.yellow, [odd])))
        #expect(s.count(.waiting) == 1)
        let context = HealthPlainWords.Context(group: .waiting)
        #expect(HealthPlainWords.words(for: .finding(odd), context: context).action
                == HealthPlainWords.words(for: .finding(plain), context: context).action)
        // A known action missing what it acts on keeps the card's own button too.
        #expect(HealthPlainWords.action(for: HealthAction(kind: "review_inbox"), otherwise: .checkAgain, context: context)
                == .checkAgain)
    }

    /// Review focus 5: a warning the owner reviewed stays reviewed, whatever group the engine gives it.
    @Test func aReviewedWarningStaysReviewedAndUncounted() {
        let at = Date(timeIntervalSince1970: 1_800_000_000)
        let doctor = DoctorReport(
            severity: .green, errors: [], warnings: [],
            warningTriage: [.init(id: "warning.b", kind: "install", risk: .medium, reason: "because", summary: "looked at",
                                  fingerprint: "0123456789abcdef", reviewedAt: at)],
            items: [.init(id: "warning.b", group: "waiting", text: "looked at", source: "warning",
                          review: .init(reviewable: true, fingerprint: "0123456789abcdef", reviewedAt: at))])
        let s = HealthSummary(doctor: doctor)
        #expect(s.issues.isEmpty)
        #expect(s.count(.waiting) == 0)
        #expect(s.headline == "Scout is running normally")
        #expect(s.reviewed.map(\.title) == ["looked at"])
        #expect(s.reviewed.first?.reviewedAt == at && s.reviewed.first?.group == .waiting)
    }
}
