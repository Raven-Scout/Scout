import Foundation
import Testing
@testable import Scout

/// The engine disappears between `gatedEngine` handing out its path and the launch (an engine upgrade swaps the
/// checkout or venv): the call must succeed on the engine that's there now, apply once, or fail in plain words.
@MainActor
@Suite("EngineRelaunchingRunner")
struct EngineRelaunchingRunnerTests {
    private let fm = FileManager.default
    private static let args = ["changes", "undo", "chg-0123456789ab", "--surface", "app"]

    private func tempHome() throws -> URL {
        let home = fm.temporaryDirectory.appendingPathComponent("engine-relaunch-\(UUID().uuidString)")
        try fm.createDirectory(at: home, withIntermediateDirectories: true)
        return home
    }

    /// An executable file. The default body records its arguments in `<its folder>/ran.log`, one line a run.
    private func script(_ url: URL, _ body: String = "#!/bin/sh\necho \"$@\" >> \"$(dirname \"$0\")/ran.log\"\necho done\n") throws {
        try fm.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try body.write(to: url, atomically: true, encoding: .utf8)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: url.path)
    }

    private func runs(_ scoutctl: URL) -> [String] {
        let log = scoutctl.deletingLastPathComponent().appendingPathComponent("ran.log")
        return ((try? String(contentsOf: log, encoding: .utf8)) ?? "").split(separator: "\n").map(String.init)
    }

    private func pointer(_ layout: EngineLayout, version: String, managedBy: String = "scout-app") throws {
        let pointer = EnginePointer(
            schemaVersion: 1, version: version, engineRoot: layout.engineRoot(version: version).path,
            python: layout.venv(version: version).appendingPathComponent("bin/python").path,
            scoutctl: layout.scoutctl(version: version).path, vault: layout.home.path, managedBy: managedBy, writtenAt: "")
        try fm.createDirectory(at: layout.stateDir, withIntermediateDirectories: true)
        try JSONEncoder().encode(pointer).write(to: layout.pointerURL)
    }

    private func managed(_ scoutctl: URL) -> EngineState {
        .managed(EngineInstall(root: scoutctl, scoutctl: scoutctl, python: nil, version: nil, vault: nil), vaultBootstrapped: true)
    }

    private final class Counter: @unchecked Sendable {
        private let lock = NSLock()
        private var n = 0
        func bump() { lock.withLock { n += 1 } }
        var value: Int { lock.withLock { n } }
    }

    /// A recovery over a fixed list of located states (the last one repeats) that never really sleeps.
    private func recovery(_ states: [EngineState], fallback: URL? = nil, pauses: Counter = Counter(),
                          locates: Counter = Counter()) -> EngineRecovery {
        EngineRecovery(
            locate: {
                let i = locates.value
                locates.bump()
                return states[min(i, states.count - 1)]
            },
            fallback: fallback,
            sleep: { _ in pauses.bump() })
    }

    // MARK: - The real thing: files on disk, a real process

    /// The upgrade finished between resolve and launch: the old version is gone and the pointer names the new one.
    @Test func anEngineReplacedBetweenResolveAndLaunchRunsOnceOnTheNewEngine() async throws {
        let layout = EngineLayout(home: try tempHome())
        defer { try? fm.removeItem(at: layout.home) }
        let old = layout.scoutctl(version: "0.10.0")   // what gatedEngine handed out; never on disk
        let new = layout.scoutctl(version: "0.11.0")
        try script(new)
        try pointer(layout, version: "0.11.0")

        let health = EngineHealthService(locator: EngineLocator(layout: layout), runner: RuleBasedRunner(), initialState: managed(old))
        let runner = EngineRelaunchingRunner(
            base: SystemProcessRunner(),
            recovery: AppState.engineRecovery(layout: layout, fallback: layout.shimURL, health: health))
        let decisions = ChangesDecisions(runner: runner, scoutctl: { health.state.gatedScoutctl })

        #expect(health.state.gatedScoutctl == old)
        let outcome = await decisions.perform(.undo(changeID: "chg-0123456789ab"))

        #expect(outcome == .done("done"))
        #expect(runs(new) == [Self.args.joined(separator: " ")])   // applied exactly once
        // The health service catches up, so the next call is handed the new path directly.
        for _ in 0..<400 where health.state.scoutctl != new { try await Task.sleep(for: .milliseconds(25)) }
        #expect(health.state.gatedScoutctl == new)
    }

    /// The venv is half rebuilt: scoutctl is there but its interpreter isn't. The shim still reaches an engine.
    @Test func aScoutctlWhoseInterpreterIsMissingFallsBackToTheShim() async throws {
        let layout = EngineLayout(home: try tempHome())
        defer { try? fm.removeItem(at: layout.home) }
        let found = layout.scoutctl(version: "0.11.0")
        try script(found, "#!\(layout.home.path)/no-such-venv/bin/python\nprint('never')\n")
        try script(layout.shimURL)
        try pointer(layout, version: "0.11.0")

        let runner = EngineRelaunchingRunner(
            base: SystemProcessRunner(),
            recovery: EngineRecovery(locate: { EngineLocator(layout: layout).locate() }, fallback: layout.shimURL,
                                     sleep: { _ in }))
        let result = try await runner.run(executable: found, arguments: Self.args, environment: [:], workingDirectory: nil)

        #expect(result.exitCode == 0)
        #expect(runs(layout.shimURL) == [Self.args.joined(separator: " ")])
    }

    /// What `Process.run()` throws before a child exists is what the retry keys on.
    @Test func theSystemRunnersLaunchErrorsAreLaunchFailures() async throws {
        let home = try tempHome()
        defer { try? fm.removeItem(at: home) }
        let missing = home.appendingPathComponent("gone/scoutctl")
        let noInterpreter = home.appendingPathComponent("venv/scoutctl")
        try script(noInterpreter, "#!\(home.path)/no-such-python\n")
        let notExecutable = home.appendingPathComponent("plain/scoutctl")
        try script(notExecutable)
        try fm.setAttributes([.posixPermissions: 0o644], ofItemAtPath: notExecutable.path)

        for exe in [missing, noInterpreter, notExecutable] {
            do {
                _ = try await SystemProcessRunner().run(executable: exe, arguments: [], environment: [:], workingDirectory: nil)
                Issue.record("\(exe.path) started")
            } catch {
                #expect(EngineRelaunchingRunner.isLaunchFailure(error), "\(exe.lastPathComponent): \(error)")
            }
        }
    }

    // MARK: - Never twice

    @Test func aCallThatStartsIsNeverRetried() async throws {
        let exe = URL(fileURLWithPath: "/engine/old/scoutctl")
        for exit: Int32 in [0, 1, 2, 127] {
            let base = RuleBasedRunner()
            base.on(tool: "scoutctl", stderr: "no", exit: exit)
            let locates = Counter()
            let runner = EngineRelaunchingRunner(base: base, recovery: recovery([managed(exe)], locates: locates))
            let result = try await runner.run(executable: exe, arguments: Self.args, environment: [:], workingDirectory: nil)
            #expect(result.exitCode == exit)
            #expect(base.calls.count == 1)
            #expect(locates.value == 0)
        }
    }

    /// An error that isn't "never started" (the process may have run) goes back as it is, first try or retry.
    @Test func anErrorThatIsNotALaunchFailureIsNeverRetried() async {
        struct Interrupted: Error {}
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let new = URL(fileURLWithPath: "/engine/new/scoutctl")

        let base = RuleBasedRunner()
        base.on({ _, _ in true }) { _, _, _ in throw Interrupted() }
        let locates = Counter()
        let runner = EngineRelaunchingRunner(base: base, recovery: recovery([managed(new)], locates: locates))
        await #expect(throws: Interrupted.self) {
            _ = try await runner.run(executable: old, arguments: Self.args, environment: [:], workingDirectory: nil)
        }
        #expect(base.calls.count == 1)
        #expect(locates.value == 0)

        let second = RuleBasedRunner()   // old: ENOENT (no rule). new: starts, then is interrupted.
        second.on({ url, _ in url == new }) { _, _, _ in throw Interrupted() }
        let retried = EngineRelaunchingRunner(base: second, recovery: recovery([managed(new)], fallback: old))
        await #expect(throws: Interrupted.self) {
            _ = try await retried.run(executable: old, arguments: Self.args, environment: [:], workingDirectory: nil)
        }
        #expect(second.calls.map(\.executable) == [old, new])   // the fallback is not tried after it
    }

    @Test func onlyScoutctlIsLookedForAgain() async {
        let base = RuleBasedRunner()
        let locates = Counter()
        let runner = EngineRelaunchingRunner(base: base, recovery: recovery([.notInstalled], locates: locates))
        await #expect(throws: NSError.self) {
            _ = try await runner.run(executable: URL(fileURLWithPath: "/usr/bin/git"), arguments: [], environment: [:], workingDirectory: nil)
        }
        #expect(locates.value == 0)
    }

    @Test func eachPathIsTriedOnceWithTheSameCall() async throws {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let new = URL(fileURLWithPath: "/engine/new/scoutctl")
        let started = Counter()
        let base = RuleBasedRunner()
        base.on({ url, _ in url == new }) { _, _, _ in
            started.bump()
            return ProcessResult(exitCode: 0, stdout: Data("ok".utf8), stderr: Data())
        }
        let runner = EngineRelaunchingRunner(base: base, recovery: recovery([managed(new)], fallback: new))
        let result = try await runner.run(executable: old, arguments: Self.args, environment: ["K": "v"], workingDirectory: nil)

        #expect(String(decoding: result.stdout, as: UTF8.self) == "ok")
        #expect(started.value == 1)
        #expect(base.calls.map(\.executable) == [old, new])
        #expect(base.calls.allSatisfy { $0.arguments == Self.args && $0.environment == ["K": "v"] })
    }

    // MARK: - The gate still holds, and the failure is said plainly

    @Test func aGatedEngineIsNotRunAndTheOwnerIsToldPlainly() async {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let shim = URL(fileURLWithPath: "/home/.local/bin/scoutctl")
        let install = EngineInstall(root: old, scoutctl: old, python: nil, version: nil, vault: nil)
        let gated: [EngineState] = [
            .notInstalled,
            .managed(install, vaultBootstrapped: false),
            .broken(install, reason: "engine pointer names a missing scoutctl"),
        ]
        for state in gated {
            let base = RuleBasedRunner()
            base.on({ url, _ in url == shim }) { _, _, _ in ProcessResult(exitCode: 0, stdout: Data(), stderr: Data()) }
            let runner = EngineRelaunchingRunner(base: base, recovery: recovery([state], fallback: shim))
            let decisions = ChangesDecisions(runner: runner, scoutctl: { old })

            let outcome = await decisions.perform(.undo(changeID: "chg-0123456789ab"))

            #expect(outcome == .refused(EngineLaunchFailure.message), "\(state)")
            #expect(base.calls.map(\.executable) == [old], "the shim must not run while the engine is gated: \(state)")
        }
    }

    @Test func inboxReviewSaysTheSameWords() async {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let runner = EngineRelaunchingRunner(base: RuleBasedRunner(), recovery: recovery([.notInstalled]))
        let review = InboxReviewService(runner: runner, environment: [:], scoutctl: { old })
        await review.open("alpha")
        #expect(review.failed)
        #expect(review.message == EngineLaunchFailure.message)
    }

    // MARK: - Waiting for an upgrade to land

    /// The pointer names a scoutctl that isn't there yet: wait, look again, and run once it is.
    @Test func aBrokenPointerIsWaitedForThenTheNewEngineRuns() async throws {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let new = URL(fileURLWithPath: "/engine/new/scoutctl")
        let broken = EngineState.broken(EngineInstall(root: new, scoutctl: new, python: nil, version: nil, vault: nil), reason: "missing")
        let pauses = Counter()
        let base = RuleBasedRunner()
        base.on({ url, _ in url == new }) { _, _, _ in ProcessResult(exitCode: 0, stdout: Data(), stderr: Data()) }
        let runner = EngineRelaunchingRunner(base: base, recovery: recovery([broken, broken, managed(new)], pauses: pauses))

        let result = try await runner.run(executable: old, arguments: Self.args, environment: [:], workingDirectory: nil)

        #expect(result.exitCode == 0)
        #expect(pauses.value == 2)
        #expect(base.calls.map(\.executable) == [old, new])
    }

    @Test func theWaitIsBoundedAndOnlyForABrokenPointer() async {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let install = EngineInstall(root: old, scoutctl: old, python: nil, version: nil, vault: nil)

        let pauses = Counter()
        var waiting = recovery([.broken(install, reason: "missing")], pauses: pauses)
        waiting.maxPauses = 4
        #expect(await waiting.candidates(after: old).isEmpty)
        #expect(pauses.value == 4)

        let none = Counter()
        #expect(await recovery([.notInstalled], pauses: none).candidates(after: old).isEmpty)
        #expect(none.value == 0)
    }

    /// Nothing moved (a venv rebuilt in place): one pause, a second look, then the same path once more.
    @Test func theSamePathIsRetriedAfterOnePause() async {
        let exe = URL(fileURLWithPath: "/engine/dev/scoutctl")
        let pauses = Counter()
        let locates = Counter()
        let found = await recovery([managed(exe)], fallback: exe, pauses: pauses, locates: locates).candidates(after: exe)
        #expect(found == [exe])
        #expect(pauses.value == 1)
        #expect(locates.value == 2)
    }

    @Test func gatedScoutctlIsTheGate() {
        let exe = URL(fileURLWithPath: "/engine/scoutctl")
        let install = EngineInstall(root: exe, scoutctl: exe, python: nil, version: nil, vault: nil)
        var foreign = install
        foreign.managedBy = "install.sh"
        #expect(EngineState.notInstalled.gatedScoutctl == nil)
        #expect(EngineState.managed(install, vaultBootstrapped: false).gatedScoutctl == nil)
        #expect(EngineState.broken(install, reason: "x").gatedScoutctl == nil)
        #expect(EngineState.broken(foreign, reason: "x").gatedScoutctl == nil)   // no gate, but nothing to run
        #expect(EngineState.managed(install, vaultBootstrapped: true).gatedScoutctl == exe)
        #expect(EngineState.external(install, .devCheckout).gatedScoutctl == exe)
    }
}
