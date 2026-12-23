import Foundation
import Testing
@testable import Scout

/// `run-ledger.json` is the engine's generated
/// `plugin/engine/tests/fixtures/contract/run-ledger.json` (`scoutctl runs --json`),
/// which the test target bundles. Regenerate it from the engine, never by hand
/// (see the root CLAUDE.md), then update the pins below.
@Suite("Run ledger contract")
struct RunLedgerContractTests {
    private final class FixtureAnchor {}

    static func fixtureData() throws -> Data {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "run-ledger", withExtension: "json"))
        return try Data(contentsOf: url)
    }

    static func fixture() throws -> RunLedger {
        switch RunLedger.parse(try fixtureData()) {
        case .success(let ledger): return ledger
        case .failure(let error): Issue.record("fixture didn't parse: \(error)"); throw error
        }
    }

    @Test func decodesTheSharedFixture() throws {
        let ledger = try Self.fixture()
        #expect(ledger.schemaVersion == 1)
        #expect(ledger.truncated == false)
        #expect(ledger.runs.count == 17)
        #expect(ledger.generatedAt == RunLedgerTime.parse("2026-11-16T12:00:00Z"))
        #expect(ledger.since == RunLedgerTime.parse("2026-11-09T12:00:00Z"))
        // Newest first.
        #expect(ledger.runs.map(\.finishedAt) == ledger.runs.map(\.finishedAt).sorted(by: >))
    }

    @Test func everyRowFieldDecodes() throws {
        let ledger = try Self.fixture()
        let timeout = try #require(ledger.runs.first { $0.failureClass == "timeout" })
        #expect(timeout.slot == "weekly-research")
        #expect(timeout.runner == "research")
        #expect(timeout.exitCode == 124)
        #expect(timeout.awakeSeconds == 5400)
        #expect(timeout.durationSeconds == 5400)
        #expect(timeout.agentRuntime == "claude-code")
        #expect(timeout.model == "opus")
        #expect(timeout.sandbox == "enforced")
        #expect(timeout.integrity == "clean")
        #expect(timeout.trigger == "schedule")
        #expect(timeout.log == "research-2026-11-13_12-00.log")

        let limited = try #require(ledger.runs.first { $0.failureClass == "rate_limited" })
        #expect(limited.resetsAt == RunLedgerTime.parse("2026-11-16T15:00:00Z"))

        let race = try #require(ledger.runs.first { $0.failureClass == "auth_race" })
        #expect(race.problem?.title == "Couldn't sign in to Claude")
        #expect(race.problem?.severity == .warning)

        let restored = try #require(ledger.runs.first { $0.integrity == "restored" })
        #expect(restored.newestCommit == "3f9c2a1")

        // The owner's own budget, which the app offers to raise (#291); no other row says a reason.
        let overBudget = try #require(ledger.runs.first { $0.outcome == "skipped_budget" })
        #expect(overBudget.skipReason == "cost_cap")
        #expect(ledger.runs.filter(\.isOverBudgetSkip) == [overBudget])
        #expect(ledger.runs.compactMap(\.skipReason) == ["cost_cap"])

        let off = try #require(ledger.runs.first { $0.sandbox == "off" })
        #expect(off.sandboxSource == "switch")

        // A run on Antigravity, whose denied tool calls the health report names (plan 2F.1).
        let agy = try #require(ledger.runs.first { $0.agentRuntime == "antigravity" })
        #expect(agy.slot == "evening-consolidation")
        #expect(agy.model == "gemini-4-neon-medium")
        #expect(agy.log == "scout-2026-11-13_17-57.log")
    }

    @Test func everyOutcomeMapsToItsOwnStatus() throws {
        let statuses = try Self.fixture().runs.map { "\($0.outcome)/\($0.failureClass ?? "-")=\($0.runStatus.rawValue)" }
        #expect(Set(statuses) == [
            "ok/ok=success",
            "failed/timeout=timeout",
            "failed/rate_limited=rateLimited",
            "failed/network=failure",
            "failed/auth_race=failure",
            "skipped_lock/ok=skippedConcurrency",
            "queued/ok=skippedConcurrency",
            "skipped_budget/ok=skippedBudget",
            "skipped_redundant/ok=skippedRedundant",
            "skipped_lease/lease_held=skippedLease",
            "skipped_runtime/ok=skippedRuntime",
            "skipped_sandbox/ok=skippedSandbox",
            "skipped_gates/gates_unsafe_endpoint=skippedGates",
        ])
    }

    /// Every value the engine emits gets plain wording: never the raw key.
    @Test func everyValueHasPlainWording() throws {
        for run in try Self.fixture().runs {
            let words = [
                run.displayStatus,
                run.problem?.title, run.problem?.impact, run.problem?.fix,
                RunOutcomeDisplay.sandbox(run.sandbox, source: run.sandboxSource),
                RunOutcomeDisplay.integrity(run.integrity),
            ].compactMap { $0 }
            for text in words {
                #expect(!text.contains("_"), "\(text)")
                #expect(!text.lowercased().contains("sandbox"), "\(text)")
            }
            #expect(DisplayName.runStatus(run.runStatus) != run.runStatus.rawValue)
            // Every run that didn't finish cleanly explains itself; a finished one has no problem.
            #expect((run.problem == nil) == (run.outcome == "ok"))
        }
    }

    @Test func carriesTheHealthReport() throws {
        let health = try #require(try Self.fixture().health)
        #expect(health.severity == .red)
        #expect(health.findings.map(\.id) == ["gates.probe_unsafe", "run.integrity_restored", "agent_runtime.denied_calls",
                                               "lease.held", "runs.failed_today"])
        // Severity follows the engine's group: broken is red, waiting yellow, guarded and fyi notes.
        #expect(health.findings.map(\.group) == ["broken", "waiting", "guarded", "fyi", "fyi"])
        #expect(health.findings.map(\.severity) == ["red", "yellow", "note", "note", "note"])
        #expect(health.findings.allSatisfy { $0.check == $0.id })
        #expect(health.findings.allSatisfy { !$0.fix.isEmpty })
        // Vault-relative, never an absolute path (C8 review).
        #expect(health.findings.compactMap(\.log) == [".scout-logs/scout-2026-11-16_08-30.log",
                                                       ".scout-logs/scout-2026-11-14_08-56.log",
                                                       ".scout-logs/scout-2026-11-13_17-57.log",
                                                       ".scout-logs/research-2026-11-16_04-58.log"])
        // A run that failed today stays on the panel after a later run of another schedule finished (R1).
        let today = try #require(health.findings.first { $0.id == "runs.failed_today" })
        #expect(today.summary.hasPrefix("weekly-research (at 05:00, network) failed today"))
    }

    @Test func findingLogsResolveInsideTheVault() throws {
        let vault = FileManager.default.temporaryDirectory.appendingPathComponent("finding-log-\(UUID().uuidString)")
        let logs = vault.appendingPathComponent(".scout-logs")
        try FileManager.default.createDirectory(at: logs, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: vault) }
        let file = logs.appendingPathComponent("scout-1.log")
        try "x\n".write(to: file, atomically: true, encoding: .utf8)

        #expect(HealthCardDetails.logURL(".scout-logs/scout-1.log", vault: vault)?.standardizedFileURL == file.standardizedFileURL)
        #expect(HealthCardDetails.logURL(file.path, vault: nil) != nil)               // an older engine's absolute path
        #expect(HealthCardDetails.logURL(".scout-logs/missing.log", vault: vault) == nil)
        #expect(HealthCardDetails.logURL("../outside.log", vault: vault) == nil)
        #expect(HealthCardDetails.logURL(".scout-logs/../../outside.log", vault: vault) == nil)
        let dotted = logs.appendingPathComponent("scout..1.log")
        try "x\n".write(to: dotted, atomically: true, encoding: .utf8)
        #expect(HealthCardDetails.logURL(".scout-logs/scout..1.log", vault: vault) != nil)   // ".." inside a name is fine
        #expect(HealthCardDetails.logURL(".scout-logs/scout-1.log", vault: nil) == nil)
        #expect(HealthCardDetails.logURL(nil, vault: vault) == nil)
    }

    @Test func indexesRowsByLogName() throws {
        let ledger = try Self.fixture()
        #expect(ledger.entriesByLog.count == 17)
        #expect(ledger.entriesByLog["scout-2026-11-16_08-30.log"]?.outcome == "skipped_gates")
        // A lock skip started in the same minute as the run it was skipped for has its own log and row.
        #expect(ledger.entriesByLog["scout-2026-11-13_17-57.log"]?.outcome == "ok")
        #expect(ledger.entriesByLog["scout-2026-11-13_17-57-30-48213.log"]?.outcome == "skipped_lock")
    }
}

@Suite("Run ledger parsing")
struct RunLedgerParseTests {
    private func row(_ outcome: String, failure: String = "ok", log: String = "scout-1.log") -> String {
        #"{"slot":"morning-briefing","mode":"scout","started_at":"2026-11-16T08:00:00Z","finished_at":"2026-11-16T08:05:00Z","exit_code":0,"outcome":"\#(outcome)","failure_class":"\#(failure)","log":"\#(log)"}"#
    }

    private func parse(_ json: String) -> Result<RunLedger, RunLedger.ParseError> {
        RunLedger.parse(Data(json.utf8))
    }

    @Test func refusesANewerSchema() {
        #expect(parse(#"{"schema_version": 2, "runs": []}"#) == .failure(.unsupportedSchema(2)))
    }

    @Test func passesTheEnginesError() {
        #expect(parse(#"{"schema_version": 1, "error": "vault directory missing: /x"}"#)
                == .failure(.engine("vault directory missing: /x")))
    }

    @Test func garbageIsNotALedger() {
        #expect(parse("Usage: scoutctl [OPTIONS] COMMAND") == .failure(.notALedger))
        #expect(parse(#"{"severity": "green"}"#) == .failure(.notALedger))
    }

    @Test func oneBadRowCostsOnlyThatRow() throws {
        let json = #"{"schema_version":1,"runs":[\#(row("ok")),{"slot":"x"},\#(row("skipped_gates", log: "scout-2.log"))]}"#
        let ledger = try parse(json).get()
        #expect(ledger.runs.map(\.outcome) == ["ok", "skipped_gates"])
        #expect(ledger.health == nil)
    }

    @Test func anUnreadableHealthBlockKeepsTheRuns() throws {
        let json = #"{"schema_version":1,"runs":[\#(row("ok"))],"health":{"severity":"purple"}}"#
        let ledger = try parse(json).get()
        #expect(ledger.runs.count == 1 && ledger.health == nil)
    }

    @Test func anUnknownOutcomeReadsAsAFailure() throws {
        let ledger = try parse(#"{"schema_version":1,"runs":[\#(row("exploded", failure: "meteor"))]}"#).get()
        let run = try #require(ledger.runs.first)
        #expect(run.runStatus == .failure)
        #expect(run.displayStatus == "Failed")
        #expect(run.problem?.impact == "The run stopped with an error.")
        #expect(run.needsAttention)
    }

    @Test func routineSkipsDontNeedAttention() throws {
        let ledger = try parse(#"{"schema_version":1,"runs":[\#(row("skipped_lock")),\#(row("skipped_sandbox", log: "b.log"))]}"#).get()
        #expect(ledger.runs.map(\.needsAttention) == [false, true])
    }

    @Test func aQueuedRunReadsAsALockWaitNotAFailure() throws {
        let ledger = try parse(#"{"schema_version":1,"runs":[\#(row("queued"))]}"#).get()
        let run = try #require(ledger.runs.first)
        #expect(run.runStatus == .skippedConcurrency)
        #expect(run.isSkip)
        #expect(!run.needsAttention)
    }

    @Test func theNewestRowWinsADuplicateLog() throws {
        let newer = row("skipped_gates").replacingOccurrences(of: "08:05", with: "09:05")
        let ledger = try parse(#"{"schema_version":1,"runs":[\#(newer),\#(row("ok"))]}"#).get()
        #expect(ledger.entriesByLog["scout-1.log"]?.outcome == "skipped_gates")
    }
}
