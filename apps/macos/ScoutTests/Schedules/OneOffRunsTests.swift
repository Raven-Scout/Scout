import Foundation
import Testing
@testable import Scout

/// One-off runs: one button per kind of run, belonging to no schedule. The
/// buttons stay hidden until the engine has a command that starts such a run
/// (`OneOffRuns.engineCanStartThem`); these pin what they do once it has.

/// Records what it was asked to run and answers as told. Never starts a process.
private actor OneOffRecordingRunner: ProcessRunner {
    struct Call: Equatable {
        let executable: URL
        let arguments: [String]
        let workingDirectory: URL?
    }

    private(set) var calls: [Call] = []
    private let exitCode: Int32
    private let stderr: String
    private let launchFails: Bool

    init(exitCode: Int32 = 0, stderr: String = "", launchFails: Bool = false) {
        self.exitCode = exitCode
        self.stderr = stderr
        self.launchFails = launchFails
    }

    private func record(_ call: Call) { calls.append(call) }

    nonisolated func run(
        executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?
    ) async throws -> ProcessResult {
        await record(Call(executable: executable, arguments: arguments, workingDirectory: workingDirectory))
        if launchFails { throw CocoaError(.fileNoSuchFile) }
        return ProcessResult(exitCode: exitCode, stdout: Data(), stderr: Data(stderr.utf8))
    }
}

@Suite("Schedules — one-off runs")
struct OneOffRunsTests {
    static let scoutctl = URL(fileURLWithPath: "/usr/bin/env")
    static let folder = URL(fileURLWithPath: "/tmp/example-notes")

    @Test("the buttons are hidden: the engine has no command that starts a run without a schedule")
    func hiddenUntilTheEngineCan() {
        #expect(!OneOffRuns.engineCanStartThem)
    }

    @Test("four kinds of run, each a plain word")
    func kinds() {
        #expect(OneOffRunKind.allCases.map(\.title) == ["Briefing", "Consolidation", "Dreaming", "Research"])
        #expect(OneOffRunKind.allCases.map(\.rawValue) == ["briefing", "consolidation", "dreaming", "research"])
        #expect(Set(OneOffRunKind.allCases.map(\.phrase)).count == 4)
    }

    @Test("a one-off run names its kind and no schedule", arguments: OneOffRunKind.allCases)
    func arguments(_ kind: OneOffRunKind) {
        let arguments = OneOffRuns.arguments(argumentsPrefix: ["scoutctl"], kind: kind)
        #expect(arguments == ["scoutctl", "schedule", "run-once", kind.rawValue])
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
            executable: Self.scoutctl, arguments: ["scoutctl", "schedule", "run-once", "research"],
            workingDirectory: Self.folder)])
    }

    @Test("a refusal comes back in the engine's own words, for Details")
    func refusalKeepsTheEngineWords() async {
        let refused = OneOffRecordingRunner(exitCode: 1, stderr: "failed: lock_held\n")
        #expect(await OneOffRuns.start(.briefing, runner: refused, scoutctl: Self.scoutctl, argumentsPrefix: [],
                                       workingDirectory: nil) == "failed: lock_held")
        let silent = OneOffRecordingRunner(exitCode: 2)
        #expect(await OneOffRuns.start(.briefing, runner: silent, scoutctl: Self.scoutctl, argumentsPrefix: [],
                                       workingDirectory: nil) == "The engine stopped with code 2.")
        let missing = OneOffRecordingRunner(launchFails: true)
        let failure = await OneOffRuns.start(.dreaming, runner: missing, scoutctl: Self.scoutctl, argumentsPrefix: [],
                                             workingDirectory: nil)
        #expect(failure?.isEmpty == false)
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
}
