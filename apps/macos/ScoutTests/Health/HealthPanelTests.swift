import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Scout

@Suite("Health panel model")
struct HealthPanelModelTests {
    @Test func groupsFindingsByWhoActsAndListsNotesAsCards() throws {
        let doctor = DoctorReport(severity: .green, errors: [], warnings: [], notes: ["write protection is on"])
        let model = HealthPanelModel(ledger: try RunLedgerContractTests.fixture(), doctor: doctor)
        #expect(model.cardGroups.map(\.group) == [.broken, .waiting, .guarded, .fyi])
        #expect(model.cardGroups[0].cards.map(\.id) == ["finding:gates.probe_unsafe"])
        #expect(model.cardGroups[1].cards.map(\.id) == ["finding:run.integrity_restored"])
        #expect(model.cardGroups[2].cards.map(\.id) == ["finding:agent_runtime.denied_calls"])
        // The run notes, then the doctor's: "Everything else" is gone, its lines are FYI cards.
        #expect(model.cardGroups[3].cards.map(\.id) == ["finding:lease.held", "finding:runs.failed_today", "issue:note.0"])
        let note = model.cardGroups[3].cards[2]
        // The engine's own sentence is never the title (spec §4.2): it is under Technical details.
        #expect(HealthPlainWords.words(for: note, context: .init(group: .fyi)).title == HealthPlainWords.noteTitle)
        #expect(HealthCardDetails(card: note).parts.map(\.summary) == ["write protection is on"])
    }

    /// T4 review: healthy runs beside an engine problem named the runs healthy next to
    /// Settings' "Needs attention". Now every surface leads with the same headline.
    @Test func anEngineProblemBesideHealthyRunsIsBroken() {
        let green = RunHealth(severity: .green, evaluatedAt: "x", lastOkAt: nil, findings: [], slots: [])
        let problem = HealthPanelModel(ledger: RunLedger(runs: [], health: green),
                                       doctor: DoctorReport(severity: .red, errors: ["launchd job missing"], warnings: []))
        #expect(problem.verdict.level == .problem)
        #expect(problem.verdict.sentence.hasPrefix("Scout isn't working: "))
        let warning = HealthSummary(doctor: DoctorReport(severity: .yellow, errors: [], warnings: ["w"]), runHealth: .some(green))
        #expect(warning.headline == "1 thing waits for you")
    }

    @Test func summarisesTheRuns() throws {
        let model = HealthPanelModel(ledger: try RunLedgerContractTests.fixture())
        #expect(model.summary == "17 runs in the last two weeks: 4 finished, 4 failed, 9 skipped.")
        #expect(HealthPanelModel.summary([]) == "No scheduled runs in the last two weeks.")
    }

    @Test func linesSpeakPlainly() throws {
        // A day's runs are worded when the day is opened, one line each.
        let runs = try RunLedgerContractTests.fixture().runs.map(HealthPanelModel.line)
        #expect(runs.count == 17)
        let gates = try #require(runs.first)
        #expect(gates.title == "Morning briefing")
        #expect(gates.outcome == DisplayName.runStatus("skipped_gates"))
        // C4's advice for this cause (`gates_unsafe_endpoint`), via Problem(failureClass:).
        #expect(gates.reason == DisplayName.failureClass("gates_unsafe_endpoint").why)
        #expect(gates.fix == DisplayName.failureClass("gates_unsafe_endpoint").fix)
        #expect(gates.length == nil)
        #expect(gates.tone == .warning)

        let off = try #require(runs.first { $0.protection != nil && $0.outcome == "Finished" })
        #expect(off.protection == "Write protection turned off in Settings")
        #expect(off.tone == .warning)

        let restored = try #require(runs.first { $0.integrity != nil })
        #expect(restored.integrity == "Scout put a protected file back")

        let timeout = try #require(runs.first { $0.outcome == "Stopped: took too long" })
        #expect(timeout.length == "1 h 30 min")
        #expect(timeout.agent == "Claude Code · opus")
        #expect(timeout.tone == .problem)
        #expect(timeout.reason == "The run reached its time limit and Scout stopped it.")
        #expect(timeout.fix != nil)

        // The sign-in race explains itself, never as "an error Scout doesn't recognise".
        let race = try #require(runs.first { $0.reason == DisplayName.failureClass("auth_race").why })
        #expect(race.fix == DisplayName.failureClass("auth_race").fix)

        let limited = try #require(runs.first { $0.resetsAt != nil })
        #expect(limited.outcome == "Paused: usage limit")

        let lock = try #require(runs.first { $0.outcome == "Skipped: another run was going" })
        #expect(lock.tone == .skipped)
    }

    @Test func emptyLedger() {
        let model = HealthPanelModel(ledger: nil)
        #expect(model.verdict.level == .loading)
        #expect(model.cardGroups.isEmpty)
    }

    @Test(arguments: [(nil, nil), (0, nil), (30, "1 min"), (360, "6 min"), (3600, "1 h"), (5400, "1 h 30 min")] as [(Int?, String?)])
    func lengths(seconds: Int?, expected: String?) {
        #expect(HealthPanelModel.length(seconds) == expected)
    }
}

@Suite("Run outcome wording")
struct RunOutcomeDisplayTests {
    @Test func sandboxAndIntegrityWording() {
        #expect(RunOutcomeDisplay.sandbox(nil) == nil)
        #expect(RunOutcomeDisplay.sandbox("enforced") == "Write protection on")
        #expect(RunOutcomeDisplay.sandbox("off", source: "env") == "Write protection turned off for this Mac's runs")
        #expect(RunOutcomeDisplay.sandbox("unavailable") == "Write protection isn't available on this Mac")
        #expect(RunOutcomeDisplay.sandbox("conflict") != nil)
        #expect(RunOutcomeDisplay.sandbox("failed") == "Write protection couldn't start")
        #expect(RunOutcomeDisplay.sandbox("partial_mode") == "Write protection: partial mode")
        #expect(!RunOutcomeDisplay.sandboxIsConcern("enforced") && RunOutcomeDisplay.sandboxIsConcern("off"))
        #expect(RunOutcomeDisplay.integrity("unrestored") == "A protected file changed and couldn't be put back")
        #expect(RunOutcomeDisplay.integrity("error") != nil && RunOutcomeDisplay.integrity("unchecked") != nil)
        #expect(RunOutcomeDisplay.integrity(nil) == nil)
        #expect(!RunOutcomeDisplay.integrityIsConcern("clean") && RunOutcomeDisplay.integrityIsConcern("restored"))
    }

    /// Each ledger row's problem comes from C4's `Problem`: a cause-carrying
    /// skip from its failure class, any other skip from its status.
    @Test func rowsExplainThemselvesThroughProblem() throws {
        let runs = try RunLedgerContractTests.fixture().runs
        let gates = try #require(runs.first { $0.outcome == "skipped_gates" })
        #expect(gates.problem == Problem(failureClass: "gates_unsafe_endpoint", details: "Log: .scout-logs/\(gates.log!)"))
        let redundant = try #require(runs.first { $0.outcome == "skipped_redundant" })
        #expect(redundant.problem?.severity == .info)
        #expect(redundant.problem?.title == "Evening consolidation: Skipped: already done")
        let ok = try #require(runs.first { $0.outcome == "ok" })
        #expect(ok.problem == nil && ok.displayStatus == "Finished")
    }

    @Test func groupsAndHeadlines() {
        #expect(RunOutcomeDisplay.Group(severity: "red") == .red)
        #expect(RunOutcomeDisplay.Group(severity: "purple") == .note)
        #expect(RunOutcomeDisplay.Group.allCases.map(\.title) == ["Needs attention", "Worth a look", "Everything else"])
        #expect(RunOutcomeDisplay.overall(.green) == "Scheduled runs are healthy")
        #expect(RunOutcomeDisplay.overall(.yellow) == "Scheduled runs need a look")
    }
}

/// Renders the Health page in every state, against the shared fixture.
@MainActor
@Suite("View smoke — Health", .serialized)
struct HealthViewSmokeTests {
    private func ledgerService(stdout: Data, stderr: Data = Data()) -> RunLedgerService {
        RunLedgerService(scoutctl: URL(fileURLWithPath: "/usr/bin/false"),
                         runner: StubRunner(result: ProcessResult(exitCode: 0, stdout: stdout, stderr: stderr)),
                         logsDirectory: URL(fileURLWithPath: "/tmp/none"), fileEvents: NoopFS())
    }

    private func render(_ svc: RunLedgerService, vault: SmokeVault, width: CGFloat = 1280) {
        ViewHost.render(
            HealthView(logsDirectory: vault.root.appendingPathComponent(".scout-logs"))
                .environmentObject(svc)
                .environmentObject(vault.state.engineHealth)
                // Connectors, usage and the run list read the app's services.
                .environmentObject(vault.state),
            size: CGSize(width: width, height: 860))
    }

    @Test("the Health page renders the shared fixture at real widths")
    func rendersLoaded() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let svc = ledgerService(stdout: try RunLedgerContractTests.fixtureData())
        await svc.refresh()
        #expect(svc.ledger != nil)
        for width in LayoutSize.windowWidths { render(svc, vault: vault, width: width) }
    }

    @Test("the Health page renders loading, unsupported and failed")
    func rendersOtherStates() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        render(ledgerService(stdout: Data()), vault: vault)   // still loading
        let old = ledgerService(stdout: Data(), stderr: Data("Error: No such command 'runs'.".utf8))
        await old.refresh()
        render(old, vault: vault)
        let broken = ledgerService(stdout: Data("nope".utf8))
        await broken.refresh()
        render(broken, vault: vault)
    }

    @Test("a run row renders every tone")
    func rendersRows() throws {
        let lines = try RunLedgerContractTests.fixture().runs.map(HealthPanelModel.line)
        ViewHost.render(VStack { ForEach(lines) { RunLedgerRow(line: $0, logsDirectory: nil) {} } },
                        size: CGSize(width: 800, height: 1200))
    }

    @Test("every history row renders, opened and closed")
    func rendersHistoryRows() throws {
        let ledger = try RunLedgerContractTests.fixture()
        let history = RunHistory.build(runs: ledger.runs, since: nil, truncated: false,
                                       now: try #require(ledger.runs.map(\.finishedAt).max()))
        #expect(!history.rows.isEmpty)
        for open in [false, true] {
            ViewHost.render(VStack {
                ForEach(history.rows) { row in
                    RunHistoryRowView(row: row, isOpen: .constant(open), logsDirectory: nil) { _ in }
                }
            }, size: CGSize(width: 800, height: 1600))
        }
    }

    @Test("Health's every-run view renders, with and without a run to open")
    func rendersEveryRun() throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        for focus in [HealthEveryRunView.Focus(), HealthEveryRunView.Focus(day: Date(), log: "missing.log")] {
            for width in LayoutSize.windowWidths {
                ViewHost.render(HealthEveryRunView(focus: focus) {}.environmentObject(vault.state),
                                size: CGSize(width: width, height: 860))
            }
        }
    }

    @Test("the main window routes the Health row")
    func sidebarHasHealth() {
        #expect(SidebarItem.allCases.contains(.health))
        #expect(MainWindowView.showsOnboarding(state: .notInstalled, onboardingActive: false))
    }
}
