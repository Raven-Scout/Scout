import Foundation
import Testing
@testable import Scout

/// One-off runs: one button per kind of run, belonging to no schedule, started
/// with the engine's `schedule run-once`.

/// Records what it was asked to run and answers as told. Never starts a process.
private actor OneOffRecordingRunner: ProcessRunner {
    struct Call: Equatable {
        let executable: URL
        let arguments: [String]
        let workingDirectory: URL?
    }

    private(set) var calls: [Call] = []
    private let exitCode: Int32
    private let stdout: String
    private let stderr: String
    private let launchFails: Bool
    /// An engine older than `run-once --json`: refuses the option as typer does.
    private let knowsNoJSON: Bool

    init(exitCode: Int32 = 0, stdout: String = "", stderr: String = "", launchFails: Bool = false,
         knowsNoJSON: Bool = false) {
        self.exitCode = exitCode
        self.stdout = stdout
        self.stderr = stderr
        self.launchFails = launchFails
        self.knowsNoJSON = knowsNoJSON
    }

    private func record(_ call: Call) { calls.append(call) }

    nonisolated func run(
        executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?
    ) async throws -> ProcessResult {
        await record(Call(executable: executable, arguments: arguments, workingDirectory: workingDirectory))
        if launchFails { throw CocoaError(.fileNoSuchFile) }
        if knowsNoJSON, arguments.contains("--json") {
            return ProcessResult(exitCode: 2, stdout: Data(),
                                 stderr: Data("Usage: scoutctl schedule run-once [OPTIONS] KIND\nError: No such option: --json\n".utf8))
        }
        return ProcessResult(exitCode: exitCode, stdout: Data(stdout.utf8), stderr: Data(stderr.utf8))
    }
}

@Suite("Schedules — one-off runs")
struct OneOffRunsTests {
    static let scoutctl = URL(fileURLWithPath: "/usr/bin/env")
    static let folder = URL(fileURLWithPath: "/tmp/example-notes")

    @Test("the buttons are on: the engine's run-once starts a run that belongs to no schedule")
    func onNowTheEngineCan() {
        #expect(OneOffRuns.engineCanStartThem)
    }

    // The engine's kinds, pinned on its side too
    // (plugin/engine/tests/unit/test_run_once_app_contract.py).
    @Test("four kinds of run, each a plain word")
    func kinds() {
        #expect(OneOffRunKind.allCases.map(\.title) == ["Briefing", "Consolidation", "Dreaming", "Research"])
        #expect(OneOffRunKind.allCases.map(\.rawValue) == ["briefing", "consolidation", "dreaming", "research"])
        #expect(Set(OneOffRunKind.allCases.map(\.phrase)).count == 4)
    }

    @Test("a one-off run names its kind and no schedule", arguments: OneOffRunKind.allCases)
    func arguments(_ kind: OneOffRunKind) {
        let arguments = OneOffRuns.arguments(argumentsPrefix: ["scoutctl"], kind: kind)
        #expect(arguments == ["scoutctl", "schedule", "run-once", kind.rawValue, "--json"])
        #expect(OneOffRuns.arguments(argumentsPrefix: ["scoutctl"], kind: kind, json: false)
                == ["scoutctl", "schedule", "run-once", kind.rawValue])
        // Not the command that starts a schedule's own run and counts as it.
        #expect(!arguments.contains("fire-now"))
    }

    @Test("starting asks the engine once, from the notes folder, and nil means it started")
    func startAsksTheEngine() async {
        let runner = OneOffRecordingRunner()
        let failure = await OneOffRuns.start(.research, runner: runner, scoutctl: Self.scoutctl,
                                             argumentsPrefix: ["scoutctl"], workingDirectory: Self.folder)
        #expect(failure == nil)
        #expect(await runner.calls == [OneOffRecordingRunner.Call(
            executable: Self.scoutctl, arguments: ["scoutctl", "schedule", "run-once", "research", "--json"],
            workingDirectory: Self.folder)])
    }

    @Test("a refusal brings the engine's reason code from --json, with its words for Details")
    func refusalBringsTheReasonCode() async {
        let refused = OneOffRecordingRunner(
            exitCode: 1,
            stdout: #"{"ok": false, "kind": "dreaming", "reason": "run_live", "error": "a nightly-dreaming run is going; Scout runs one at a time"}"# + "\n",
            stderr: "failed: a nightly-dreaming run is going; Scout runs one at a time\n")
        let failure = await OneOffRuns.start(.dreaming, runner: refused, scoutctl: Self.scoutctl,
                                             argumentsPrefix: [], workingDirectory: nil)
        #expect(failure == OneOffRuns.Failure(
            details: "failed: a nightly-dreaming run is going; Scout runs one at a time", reason: "run_live"))
        #expect(await refused.calls.count == 1)
    }

    @Test("an engine older than --json is asked again without it, and its words still say why")
    func anOlderEngineIsAskedAgain() async {
        let older = OneOffRecordingRunner(exitCode: 1, stderr: "failed: the scheduler is starting a run right now; try again in a minute\n",
                                          knowsNoJSON: true)
        let failure = await OneOffRuns.start(.briefing, runner: older, scoutctl: Self.scoutctl,
                                             argumentsPrefix: ["scoutctl"], workingDirectory: nil)
        #expect(await older.calls.map(\.arguments) == [["scoutctl", "schedule", "run-once", "briefing", "--json"],
                                                       ["scoutctl", "schedule", "run-once", "briefing"]])
        #expect(failure?.reason == nil)
        #expect(OneOffRuns.failedProblem(.failed(.briefing, details: failure?.details ?? "", reason: failure?.reason))?
                    .fix == "Try again in a minute.")
        // And when it starts the run, that is a start.
        let starts = OneOffRecordingRunner(knowsNoJSON: true)
        #expect(await OneOffRuns.start(.briefing, runner: starts, scoutctl: Self.scoutctl, argumentsPrefix: [],
                                       workingDirectory: nil) == nil)
    }

    // Every start is a paid run: only the engine's refusal of --json itself is asked again.
    @Test("any other failure asks the engine once", arguments: [
        (Int32(2), "Error: Missing argument 'KIND'.\n"),
        (Int32(2), "Error: No such option: --verbose\n"),
        (Int32(1), "failed: couldn't start run-scout.sh: No such option: --json\n"),
        (Int32(1), "failed: a nightly-dreaming run is going; Scout runs one at a time\n"),
    ])
    func noRetry(exitCode: Int32, stderr: String) async {
        let runner = OneOffRecordingRunner(exitCode: exitCode, stderr: stderr)
        let failure = await OneOffRuns.start(.briefing, runner: runner, scoutctl: Self.scoutctl,
                                             argumentsPrefix: [], workingDirectory: nil)
        #expect(failure != nil)
        #expect(await runner.calls.count == 1)
    }

    @Test("the reason code decides, whatever the words; a code this app doesn't know falls back to the words")
    func theCodeDecides() {
        let odd = "failed: words the app has never seen"
        #expect(OneOffRuns.Refusal(reason: "run_live", engineSaid: odd) == .busy)
        #expect(OneOffRuns.Refusal(reason: "run_starting", engineSaid: odd) == .busy)
        #expect(OneOffRuns.Refusal(reason: "lock_held", engineSaid: odd) == .schedulerStarting)
        #expect(OneOffRuns.Refusal(reason: "usage_limit", engineSaid: odd) == .usageLimit(until: nil))
        #expect(OneOffRuns.Refusal(reason: "usage_limit", engineSaid: "failed: held until 10:05 EDT")
                == .usageLimit(until: "10:05 EDT"))
        #expect(OneOffRuns.Refusal(reason: "spawn_failed", engineSaid: "failed: Scout runs one at a time") == .other)
        #expect(OneOffRuns.Refusal(reason: "unknown_kind", engineSaid: odd) == .other)
        #expect(OneOffRuns.Refusal(reason: "a_new_code", engineSaid: "failed: Scout runs one at a time") == .busy)
        #expect(OneOffRuns.Refusal(reason: nil, engineSaid: odd) == .other)
        let problem = OneOffRuns.failedProblem(.failed(.research, details: odd, reason: "run_starting"))
        #expect(problem?.severity == .info)
        #expect(problem?.details == odd)
    }

    @Test("only a refusal object on stdout gives a reason")
    func reasonInStdout() {
        #expect(OneOffRuns.reason(in: Data(#"{"ok": false, "reason": "usage_limit", "error": "x"}"#.utf8)) == "usage_limit")
        #expect(OneOffRuns.reason(in: Data(#"{"ok": true, "kind": "briefing", "pid": 7}"#.utf8)) == nil)
        #expect(OneOffRuns.reason(in: Data("started: briefing-oneoff (pid 7)".utf8)) == nil)
        #expect(OneOffRuns.reason(in: Data()) == nil)
    }

    @Test("a refusal comes back in the engine's own words, for Details")
    func refusalKeepsTheEngineWords() async {
        let refused = OneOffRecordingRunner(exitCode: 1, stderr: "failed: lock_held\n")
        #expect(await OneOffRuns.start(.briefing, runner: refused, scoutctl: Self.scoutctl, argumentsPrefix: [],
                                       workingDirectory: nil)?.details == "failed: lock_held")
        let silent = OneOffRecordingRunner(exitCode: 2)
        #expect(await OneOffRuns.start(.briefing, runner: silent, scoutctl: Self.scoutctl, argumentsPrefix: [],
                                       workingDirectory: nil)?.details == "The engine stopped with code 2.")
        #expect(await silent.calls.count == 1)
        let missing = OneOffRecordingRunner(launchFails: true)
        let failure = await OneOffRuns.start(.dreaming, runner: missing, scoutctl: Self.scoutctl, argumentsPrefix: [],
                                             workingDirectory: nil)
        #expect(failure?.details.isEmpty == false)
    }

    @Test("the buttons are off while runs are held or one is going, and say which")
    func blockedReasons() {
        #expect(OneOffRuns.blockedReason(held: nil, runningName: nil) == nil)
        let held = "Paused: runs start again at 15:00."
        #expect(OneOffRuns.blockedReason(held: held, runningName: nil) == held)
        #expect(OneOffRuns.blockedReason(held: nil, runningName: "Morning briefing")
                == "Morning briefing is running. Scout runs one at a time.")
        // A held run would stop at the same limit: that is the reason to give.
        #expect(OneOffRuns.blockedReason(held: held, runningName: "Morning briefing") == held)
    }

    @Test("the line under the buttons follows the start: starting, started, then the run that is going")
    func statusLine() {
        let running = "Research is running. Scout runs one at a time."
        #expect(OneOffRuns.statusText(.idle) == nil)
        #expect(OneOffRuns.statusText(.idle, blockedReason: running) == running)
        #expect(OneOffRuns.statusText(.starting(.research)) == "Starting a research run…")
        #expect(OneOffRuns.statusText(.starting(.research), blockedReason: running) == "Starting a research run…")
        #expect(OneOffRuns.statusText(.started(.briefing)) == "Started a briefing. It shows on the Today page in a moment.")
        #expect(OneOffRuns.statusText(.started(.research), blockedReason: running) == running)
        #expect(OneOffRuns.statusText(.failed(.dreaming, details: "boom")) == nil)
        #expect(OneOffRuns.Phase.starting(.briefing).isStarting)
        // Off from the click until the run shows as going: a second click is no second run.
        #expect(OneOffRuns.Phase.starting(.briefing).holdsTheButtons)
        #expect(OneOffRuns.Phase.started(.briefing).holdsTheButtons)
        #expect(!OneOffRuns.Phase.idle.holdsTheButtons)
        #expect(!OneOffRuns.Phase.failed(.briefing, details: "x").holdsTheButtons)
        #expect(!OneOffRuns.Phase.started(.briefing).isStarting)
        #expect(!OneOffRuns.Phase.idle.isStarting)
    }

    @Test("a failed start is a plain problem; the engine's words stay under Details")
    func failedProblem() throws {
        #expect(OneOffRuns.failedProblem(.idle) == nil)
        #expect(OneOffRuns.failedProblem(.started(.briefing)) == nil)
        let raw = "failed: Traceback (most recent call last): boom"
        let problem = try #require(OneOffRuns.failedProblem(.failed(.consolidation, details: raw)))
        #expect(problem.severity == .error)
        #expect(problem.title == "Couldn't start a consolidation")
        #expect(problem.details == raw)
        #expect(!(problem.impact ?? "").contains("Traceback"))
        #expect(!(problem.fix ?? "").contains("Traceback"))
        #expect((problem.impact ?? "").contains("schedules are unchanged"))
    }

    // The engine's own refusals (`scoutctl schedule run-once`), word for word.
    static let busyRefusals = [
        "failed: a nightly-dreaming run is going; Scout runs one at a time",
        "failed: another run is going; Scout runs one at a time",
        "failed: a briefing-oneoff run is starting; Scout runs one at a time",
        "failed: another run is starting; Scout runs one at a time",
    ]

    @Test("a run going or starting is no error, and never says to try again in a minute", arguments: busyRefusals)
    func busyRefusal(_ said: String) throws {
        #expect(OneOffRuns.Refusal(engineSaid: said) == .busy)
        let problem = try #require(OneOffRuns.failedProblem(.failed(.research, details: said)))
        #expect(problem.severity == .info)
        #expect((problem.impact ?? "").contains("one at a time"))
        #expect(!(problem.fix ?? "").contains("minute"))
        #expect(problem.details == said)
    }

    @Test("a usage limit says until when, on the engine's clock, and is no error")
    func usageLimitRefusal() throws {
        let said = "failed: a Claude usage limit is holding Scout's runs until 10:05 EDT"
        #expect(OneOffRuns.Refusal(engineSaid: said) == .usageLimit(until: "10:05 EDT"))
        let problem = try #require(OneOffRuns.failedProblem(.failed(.briefing, details: said)))
        #expect(problem.severity == .info)
        #expect(problem.impact == "A Claude usage limit is holding Scout's runs until 10:05 EDT.")
        #expect(problem.fix == "Start it after 10:05 EDT.")
        #expect(OneOffRuns.Refusal(engineSaid: "failed: a Claude usage limit is holding Scout's runs")
                == .usageLimit(until: nil))
    }

    @Test("the scheduler starting a run this moment is the one case that says to try again in a minute")
    func schedulerStartingRefusal() throws {
        let said = "failed: the scheduler is starting a run right now; try again in a minute"
        #expect(OneOffRuns.Refusal(engineSaid: said) == .schedulerStarting)
        let problem = try #require(OneOffRuns.failedProblem(.failed(.dreaming, details: said)))
        #expect(problem.severity == .info)
        #expect(problem.fix == "Try again in a minute.")
    }

    @Test("a start the engine couldn't make stays an error", arguments: [
        "failed: couldn't start dreaming: FileNotFoundError: run-dreaming.sh",
        "failed: unknown kind of run 'x': use one of briefing, consolidation, dreaming, research",
        "The engine stopped with code 2.",
    ])
    func otherRefusal(_ said: String) throws {
        #expect(OneOffRuns.Refusal(engineSaid: said) == .other)
        #expect(try #require(OneOffRuns.failedProblem(.failed(.dreaming, details: said))).severity == .error)
    }
}

/// How a one-off run is named and filed once it has run.
@Suite("Runs — one-off runs")
struct OneOffRunNamesTests {
    @Test("each one-off key names its kind and says one-off", arguments: OneOffRunKind.allCases)
    func names(_ kind: OneOffRunKind) {
        let key = "\(kind.rawValue)-oneoff"
        #expect(DisplayName.oneOffKind(key) == kind)
        #expect(DisplayName.isHandRunKey(key))
        #expect(DisplayName.ledgerRun(slot: key, mode: key, runner: "scout") == "\(kind.title) (one-off)")
    }

    @Test("only the engine's four one-off keys count")
    func onlyTheFourKeys() {
        #expect(DisplayName.oneOffKind("weekly-oneoff") == nil)
        #expect(DisplayName.oneOffKind("briefing") == nil)
        #expect(DisplayName.oneOffKind("dreaming-manual") == nil)
        #expect(!DisplayName.isHandRunKey("weekly-oneoff"))
    }

    @Test("a schedule the owner named like a one-off keeps its schedule's name")
    func aScheduleWins() {
        #expect(DisplayName.ledgerRun(slot: "briefing-oneoff", mode: nil, schedules: ["briefing-oneoff"])
                == DisplayName.slotKey("briefing-oneoff"))
    }

    @Test("a one-off run has no Run again, no extra manual mark, and files under its own kind")
    func asARun() {
        // run-scout.sh, at an hour the log-name guess calls a briefing.
        let consolidation = Run.make(type: .morningBriefing, status: .success, slotKey: "consolidation-oneoff",
                                     trigger: "manual", ledgerName: "Consolidation (one-off)",
                                     ledgerKey: "consolidation-oneoff")
        #expect(consolidation.rerunSlotKey == nil)
        #expect(!consolidation.showsManualBadge)
        #expect(consolidation.listType() == .consolidation)
        #expect(consolidation.displayName == "Consolidation (one-off)")
        let dreaming = Run.make(type: .dreaming, status: .success, slotKey: "dreaming-oneoff", trigger: "manual",
                                ledgerKey: "dreaming-oneoff")
        #expect(dreaming.listType() == .dreaming)
    }
}
