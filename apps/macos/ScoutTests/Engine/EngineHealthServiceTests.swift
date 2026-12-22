import Testing
import Foundation
@testable import Scout

@Suite("EngineHealthService")
@MainActor
struct EngineHealthServiceTests {
    /// A temp home holding an app-managed engine. Every caller removes it with
    /// `defer { try? FileManager.default.removeItem(at: layout.home) }`.
    func managedHome() throws -> EngineLayout {
        let fm = FileManager.default
        let layout = EngineLayout(home: fm.temporaryDirectory.appendingPathComponent("health-\(UUID().uuidString)"))
        let scoutctl = layout.scoutctl(version: "0.10.0")
        try fm.createDirectory(at: scoutctl.deletingLastPathComponent(), withIntermediateDirectories: true)
        try "#!/bin/sh\n".write(to: scoutctl, atomically: true, encoding: .utf8)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: scoutctl.path)
        try fm.createDirectory(at: layout.stateDir, withIntermediateDirectories: true)
        try """
        {"schema_version": 1, "version": "0.10.0", "engine_root": "\(layout.engineRoot(version: "0.10.0").path)", "python": "x",
         "scoutctl": "\(scoutctl.path)", "vault": "\(layout.home.path)/Scout", "managed_by": "scout-app", "written_at": "2026-09-08T00:00:00Z"}
        """.write(to: layout.pointerURL, atomically: true, encoding: .utf8)
        return layout
    }

    @Test func refreshLocatesAndRunsDoctorWithVaultEnv() async throws {
        let layout = try managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["bootstrap", "doctor"], stdout: #"{"severity": "green", "errors": [], "warnings": []}"#)
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner, environment: ["SCOUT_DATA_DIR": "/v"])
        await svc.refresh()
        #expect(svc.state.isManaged)
        #expect(svc.doctor?.severity == .green)
        #expect(!svc.needsAttention)
        #expect(runner.calls.first?.arguments == ["bootstrap", "doctor", "--json"])
        #expect(runner.calls.first?.environment["SCOUT_DATA_DIR"] == "/v")
    }

    /// A red doctor from an engine ≤ v0.11.x, emitted the way the real engine
    /// does: `--json` is rejected, then the text form prints `severity:` on
    /// stdout and every `error:` line on **stderr**.
    @Test func redDoctorNeedsAttention() async throws {
        let layout = try managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["bootstrap", "doctor", "--json"], stderr: "Error: No such option: --json", exit: 2)
        runner.on(tool: "scoutctl", prefix: ["bootstrap", "doctor"], stdout: "severity: red\n",
                  stderr: "error: vault directory missing: /x\n", exit: 2)
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner)
        await svc.refresh()
        #expect(svc.doctor?.severity == .red)
        #expect(svc.doctor?.errors == ["vault directory missing: /x"])
        #expect(svc.lastError == nil)
        #expect(svc.needsAttention)
        // …and the stderr reason reaches Settings ▸ Engine, not just the service.
        let model = EngineSettingsModel(state: svc.state, doctor: svc.doctor, lastError: svc.lastError, bundledVersion: nil)
        #expect(model.healthLabel.hasPrefix("Scout isn't working: "))
        #expect(model.summary.issues.first?.title == "vault directory missing: /x")
    }

    /// Install health green but the runs themselves are failing: the sidebar dot lights.
    @Test func redRunHealthNeedsAttentionEvenWhenInstallIsGreen() async throws {
        let layout = try managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["bootstrap", "doctor"], stdout: """
        {"severity": "green", "errors": [], "warnings": [],
         "run_health": {"severity": "red", "evaluated_at": "x", "last_ok_at": null, "findings": [], "slots": []}}
        """)
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner)
        await svc.refresh()
        #expect(svc.doctor?.severity == .green)
        #expect(svc.doctor?.runHealth?.severity == .red)
        #expect(svc.needsAttention)
    }

    @Test func yellowRunHealthDoesNotNeedAttention() async throws {
        let layout = try managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["bootstrap", "doctor"], stdout: """
        {"severity": "green", "errors": [], "warnings": [],
         "run_health": {"severity": "yellow", "evaluated_at": "x", "last_ok_at": null, "findings": [], "slots": []}}
        """)
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner)
        await svc.refresh()
        #expect(!svc.needsAttention)
    }

    @Test func notInstalledSkipsDoctorAndNeedsAttention() async throws {
        let layout = EngineLayout(home: FileManager.default.temporaryDirectory.appendingPathComponent("empty-\(UUID().uuidString)"))
        let runner = RuleBasedRunner()
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner)
        await svc.refresh()
        #expect(svc.state == .notInstalled)
        #expect(runner.calls.isEmpty)
        #expect(svc.needsAttention)
    }

    /// Older adopted engines (pre E3) don't understand `--json` and exit
    /// non-zero with a Click-style usage error; `refresh()` retries once
    /// without `--json` and falls back to legacy `severity: …` text parsing.
    @Test func fallsBackToLegacyTextWhenJsonFlagIsRejected() async throws {
        let layout = try managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let runner = RuleBasedRunner()
        // Register the more specific (--json) rule before the plain-prefix rule,
        // since `on(tool:prefix:)` matches by prefix and "bootstrap doctor" is a
        // prefix of "bootstrap doctor --json".
        runner.on(tool: "scoutctl", prefix: ["bootstrap", "doctor", "--json"], stderr: "Error: No such option: --json", exit: 2)
        runner.on(tool: "scoutctl", prefix: ["bootstrap", "doctor"], stdout: "severity: yellow\nwarning: snapshot missing: x\n")
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner)
        await svc.refresh()
        #expect(svc.doctor?.severity == .yellow)
        #expect(svc.lastError == nil)
        #expect(runner.calls(to: "scoutctl").count == 2)
        #expect(runner.calls(to: "scoutctl").first == ["bootstrap", "doctor", "--json"])
        #expect(runner.calls(to: "scoutctl").last == ["bootstrap", "doctor"])
    }

    /// Re-entrant refresh: a slow first call must not clobber a fresher,
    /// faster second call's result (finding #1 — generation guard).
    @Test func latestStartedRefreshWins() async throws {
        let layout = try managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let runner = RuleBasedRunner()
        let callCount = Locked(0)
        runner.on({ url, args in url.lastPathComponent == "scoutctl" && args.starts(with: ["bootstrap", "doctor"]) }) { _, _, _ in
            let n = callCount.increment()
            if n == 1 {
                Thread.sleep(forTimeInterval: 0.3)
                return ProcessResult(exitCode: 2, stdout: Data(#"{"severity": "red", "errors": ["vault directory missing: /x"], "warnings": []}"#.utf8), stderr: Data())
            }
            return ProcessResult(exitCode: 0, stdout: Data(#"{"severity": "green", "errors": [], "warnings": []}"#.utf8), stderr: Data())
        }
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner)
        async let a: Void = svc.refresh()
        // Start the second refresh only once the first is inside its (slow)
        // doctor call — a fixed 50 ms head start lost the race under full-
        // suite load, and then the SECOND call got the slow red answer.
        for _ in 0..<400 where callCount.current < 1 { try await Task.sleep(for: .milliseconds(10)) }
        #expect(callCount.current == 1)
        await svc.refresh()
        await a
        #expect(svc.doctor?.severity == .green)
    }

    /// `scoutctl` is on disk but the doctor can't be run at all (the runner
    /// throws): no report, an error to show, and the sidebar dot on.
    @Test func doctorThatCannotRunNeedsAttention() async throws {
        let layout = try managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let runner = RuleBasedRunner()  // no rules: every call throws ENOENT
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner)
        await svc.refresh()
        #expect(svc.state.isManaged)
        #expect(!svc.state.gatesTabs)
        #expect(svc.doctor == nil)
        #expect(svc.lastError?.hasPrefix("could not run scoutctl") == true)
        #expect(svc.needsAttention)
        // …and Settings ▸ Engine shows it instead of a silent "Unknown".
        let model = EngineSettingsModel(state: svc.state, doctor: svc.doctor, lastError: svc.lastError, bundledVersion: nil)
        #expect(model.healthLabel == "Could not run doctor")
        #expect(model.problemMessage == svc.lastError)
    }

    /// The doctor runs but prints a traceback instead of a report, on both
    /// the `--json` and the legacy attempt.
    @Test func doctorPrintingATracebackNeedsAttention() async throws {
        let layout = try managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["bootstrap", "doctor"],
                  stderr: "Traceback (most recent call last):\n  File \"cli.py\", line 1\nImportError: x\n", exit: 1)
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner)
        await svc.refresh()
        #expect(svc.doctor == nil)
        #expect(svc.lastError?.contains("doctor output not understood") == true)
        #expect(svc.lastError?.contains("Traceback") == true)
        #expect(svc.needsAttention)
    }

    /// A doctor failure must not outlive the state it described: once the
    /// engine is gone, `refresh()` takes the no-doctor early return and that
    /// path clears `lastError` too.
    @Test func earlyReturnClearsAStaleDoctorError() async throws {
        let layout = try managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: RuleBasedRunner())
        await svc.refresh()
        #expect(svc.lastError != nil)

        try FileManager.default.removeItem(at: layout.home)
        await svc.refresh()
        #expect(svc.state == .notInstalled)
        #expect(svc.doctor == nil)
        #expect(svc.lastError == nil)
    }
}

/// Small thread-safe counter for the re-entrancy test's responder, which is
/// invoked concurrently from overlapping `refresh()` calls.
private final class Locked: @unchecked Sendable {
    private let lock = NSLock()
    private var value: Int
    init(_ value: Int) { self.value = value }
    func increment() -> Int { lock.withLock { value += 1; return value } }
    var current: Int { lock.withLock { value } }
}

// MARK: Reviewing a warning (UI audit R13)

@MainActor
extension EngineHealthServiceTests {

    @Test func markingAWarningReviewedPassesItsFingerprintAndRechecks() async throws {
        let layout = try managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["bootstrap", "review-warning"], stdout: #"{"id": "w"}"#)
        runner.on(tool: "scoutctl", prefix: ["bootstrap", "doctor"], stdout: #"{"severity": "green", "errors": [], "warnings": []}"#)
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner, environment: ["SCOUT_DATA_DIR": "/v"])
        await svc.refresh()
        let review = HealthSummary.Review(id: "privacy.script-raw-kb-read.internal", fingerprint: "0123456789abcdef")
        #expect(await svc.setReviewed(review, reviewed: true) == nil)
        #expect(await svc.setReviewed(review, reviewed: false) == nil)
        let calls = runner.calls(to: "scoutctl").filter { $0.starts(with: ["bootstrap", "review-warning"]) }
        #expect(calls == [
            ["bootstrap", "review-warning", review.id, "--json", "--fingerprint", review.fingerprint],
            ["bootstrap", "review-warning", review.id, "--json", "--undo"],
        ])
        // Each review re-runs the doctor, so the page shows the new state.
        #expect(runner.calls(to: "scoutctl").filter { $0.starts(with: ["bootstrap", "doctor"]) }.count == 3)
        #expect(runner.calls.allSatisfy { $0.environment["SCOUT_DATA_DIR"] == "/v" })
    }

    @Test func aRefusedOrUnknownReviewSaysWhy() async throws {
        let refused = EngineHealthService.reviewProblem(exitCode: 2, stderr: Data("refused: SCOUT_MODE is set (a scheduled run). Only…".utf8))
        #expect(refused.hasPrefix("Scout refused"))
        let live = EngineHealthService.reviewProblem(
            exitCode: 2, stderr: Data("refused: this command runs inside a scheduled run (dreaming, by detached). Only…".utf8))
        #expect(live.hasSuffix("Try again after the current run finishes."))
        let old = EngineHealthService.reviewProblem(exitCode: 2, stderr: Data("Error: No such command 'review-warning'.".utf8))
        #expect(old.contains("Update Scout"))
        #expect(EngineHealthService.reviewProblem(exitCode: 1, stderr: Data()).contains("exit 1"))
    }

    @Test func reviewingWithoutAnEngineChangesNothing() async {
        let runner = RuleBasedRunner()
        let svc = EngineHealthService(locator: EngineLocator(layout: EngineLayout(home: URL(fileURLWithPath: "/nonexistent-\(UUID())"))),
                                      runner: runner)
        let problem = await svc.setReviewed(.init(id: "w", fingerprint: "0123456789abcdef"), reviewed: true)
        #expect(problem != nil)
        #expect(runner.calls.isEmpty)
    }
}
