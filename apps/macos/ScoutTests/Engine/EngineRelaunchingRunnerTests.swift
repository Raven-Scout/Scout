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

    /// A folder that isn't there.
    private func layoutless(_ name: String) -> URL {
        fm.temporaryDirectory.appendingPathComponent("engine-relaunch-none-\(UUID().uuidString)/\(name)")
    }

    /// `url` can't be started, the way `SystemProcessRunner` says it.
    private func gone(_ base: RuleBasedRunner, _ url: URL) {
        base.on({ exe, _ in exe == url }) { exe, _, _ in
            throw ProcessLaunchError(executable: exe, underlying: CocoaError(.fileNoSuchFile))
        }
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

    private func brokenPointer(_ scoutctl: URL) -> EngineState {
        .broken(EngineInstall(root: scoutctl, scoutctl: scoutctl, python: nil, version: nil, vault: nil, managedBy: "scout-app"),
                reason: "engine pointer names a missing scoutctl")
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

    /// The retry keys on `ProcessLaunchError`, which the system runner throws for `Process.run()` failing:
    /// before a child exists. It still reads like the error underneath.
    @Test func theSystemRunnerTypesItsLaunchErrors() async throws {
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
                #expect(error is ProcessLaunchError, "\(exe.lastPathComponent): \(error)")
                #expect((error as? ProcessLaunchError)?.executable == exe)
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

        // An untyped "no such file" may come from a process that did start: it is not a launch failure.
        let untyped = RuleBasedRunner()   // no rule: NSPOSIXErrorDomain ENOENT
        let untypedLocates = Counter()
        let unretried = EngineRelaunchingRunner(base: untyped, recovery: recovery([managed(new)], locates: untypedLocates))
        await #expect(throws: NSError.self) {
            _ = try await unretried.run(executable: old, arguments: Self.args, environment: [:], workingDirectory: nil)
        }
        #expect(untyped.calls.count == 1)
        #expect(untypedLocates.value == 0)

        let second = RuleBasedRunner()   // old: can't start. new: starts, then is interrupted.
        gone(second, old)
        second.on({ url, _ in url == new }) { _, _, _ in throw Interrupted() }
        let retried = EngineRelaunchingRunner(base: second, recovery: recovery([managed(new)], fallback: old))
        await #expect(throws: Interrupted.self) {
            _ = try await retried.run(executable: old, arguments: Self.args, environment: [:], workingDirectory: nil)
        }
        #expect(second.calls.map(\.executable) == [old, new])   // the fallback is not tried after it
    }

    @Test func onlyScoutctlIsLookedForAgain() async {
        let git = URL(fileURLWithPath: "/usr/bin/git")
        let base = RuleBasedRunner()
        gone(base, git)
        let locates = Counter()
        let runner = EngineRelaunchingRunner(base: base, recovery: recovery([.notInstalled], locates: locates))
        await #expect(throws: ProcessLaunchError.self) {
            _ = try await runner.run(executable: git, arguments: [], environment: [:], workingDirectory: nil)
        }
        #expect(locates.value == 0)
    }

    @Test func eachPathIsTriedOnceWithTheSameCall() async throws {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let new = URL(fileURLWithPath: "/engine/new/scoutctl")
        let started = Counter()
        let base = RuleBasedRunner()
        gone(base, old)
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
            gone(base, old)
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
        let base = RuleBasedRunner()
        gone(base, old)
        let runner = EngineRelaunchingRunner(base: base, recovery: recovery([.notInstalled]))
        let review = InboxReviewService(runner: runner, environment: [:], scoutctl: { old })
        await review.open("alpha")
        #expect(review.failed)
        #expect(review.message == EngineLaunchFailure.message)
    }

    /// Run protection, Agent copies and the Changes tab's own read say them too, with no "Couldn't run scoutctl:".
    @Test func everyGatedServiceSaysTheSameWords() async {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let base = RuleBasedRunner()
        gone(base, old)
        let runner = EngineRelaunchingRunner(base: base, recovery: recovery([.notInstalled]))

        let protection = RunProtectionService(runner: runner, environment: [:], scoutctl: { old })
        await protection.refresh()
        #expect(protection.lastError == EngineLaunchFailure.message)

        let delegates = DelegateStatusService(runner: runner, environment: [:], scoutctl: { old })
        await delegates.refresh()
        #expect(delegates.lastError == EngineLaunchFailure.message)

        let changes = ChangesService(scoutctl: { old }, runner: runner,
                                     logsDirectory: layoutless("logs"), pendingDirectory: layoutless("pending"),
                                     fileEvents: NoopFS())
        await changes.refresh()
        #expect(changes.state == .failed(EngineLaunchFailure.message))

        #expect(EngineLaunchFailure.explain(EngineLaunchFailure(details: "/a/path")) == EngineLaunchFailure.message)
        #expect(EngineLaunchFailure.explain(CocoaError(.fileNoSuchFile)).hasPrefix("Couldn't run scoutctl: "))
        #expect(!EngineLaunchFailure.message.contains("/"))
    }

    // MARK: - Waiting for an upgrade to land

    /// The pointer names a scoutctl that isn't there yet: wait, look again, and run once it is.
    @Test func aBrokenPointerIsWaitedForThenTheNewEngineRuns() async throws {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let new = URL(fileURLWithPath: "/engine/new/scoutctl")
        let broken = brokenPointer(new)
        let pauses = Counter()
        let base = RuleBasedRunner()
        gone(base, old)
        base.on({ url, _ in url == new }) { _, _, _ in ProcessResult(exitCode: 0, stdout: Data(), stderr: Data()) }
        let runner = EngineRelaunchingRunner(base: base, recovery: recovery([broken, broken, managed(new)], pauses: pauses))

        let result = try await runner.run(executable: old, arguments: Self.args, environment: [:], workingDirectory: nil)

        #expect(result.exitCode == 0)
        #expect(pauses.value == 2)
        #expect(base.calls.map(\.executable) == [old, new])
    }

    @Test func theWaitIsBoundedAndOnlyForABrokenPointer() async {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let pauses = Counter()
        var waiting = recovery([brokenPointer(old)], pauses: pauses)
        waiting.maxPauses = 4
        #expect(await waiting.candidates(after: old).isEmpty)
        #expect(pauses.value == 4)

        let none = Counter()
        #expect(await recovery([.notInstalled], pauses: none).candidates(after: old).isEmpty)
        #expect(none.value == 0)
    }

    /// Giving up is told to the health service too, or every call would wait again until the 10-minute check.
    @Test func theSearchSaysWhereItEndedWhetherOrNotItFoundAnEngine() async {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let new = URL(fileURLWithPath: "/engine/new/scoutctl")
        for states in [[brokenPointer(new)], [.notInstalled], [brokenPointer(new), managed(new)]] {
            let told = Counter()
            var search = recovery(states)
            let last = states[states.count - 1]
            search.settled = { state in if state == last { told.bump() } }
            _ = await search.candidates(after: old)
            #expect(told.value == 1, "\(states)")
        }
    }

    /// A pointer that stays broken costs the wait once: the health service then sees it, `gatedEngine` hands
    /// out nothing, and the next call is refused without a launch or a wait.
    @Test func aPointerThatStaysBrokenIsWaitedForOnlyOnce() async throws {
        let layout = EngineLayout(home: try tempHome())
        defer { try? fm.removeItem(at: layout.home) }
        let old = layout.scoutctl(version: "0.10.0")
        try pointer(layout, version: "0.11.0")   // names a scoutctl that never appears
        let base = RuleBasedRunner()
        gone(base, old)
        let health = EngineHealthService(locator: EngineLocator(layout: layout), runner: base, initialState: managed(old))
        let runner = EngineRelaunchingRunner(
            base: base,
            recovery: AppState.engineRecovery(layout: layout, fallback: layout.shimURL, health: health, pause: .milliseconds(1)))
        let decisions = ChangesDecisions(runner: runner, scoutctl: { health.state.gatedScoutctl })

        #expect(await decisions.perform(.undo(changeID: "chg-0123456789ab")) == .refused(EngineLaunchFailure.message))
        for _ in 0..<400 where health.state.gatedScoutctl != nil { try await Task.sleep(for: .milliseconds(25)) }
        #expect(health.state.gatedScoutctl == nil)
        #expect(health.needsAttention)

        let before = base.calls.count
        #expect(await decisions.perform(.undo(changeID: "chg-0123456789ab")) == .refused("Scout's engine isn't set up yet."))
        #expect(base.calls.count == before)
    }

    /// The Changes tab reads three things at once: one search serves all three.
    @Test func callsFailingTogetherShareOneSearch() async throws {
        let old = URL(fileURLWithPath: "/engine/old/scoutctl")
        let new = URL(fileURLWithPath: "/engine/new/scoutctl")
        let base = RuleBasedRunner()
        gone(base, old)
        base.on({ url, _ in url == new }) { _, _, _ in ProcessResult(exitCode: 0, stdout: Data(), stderr: Data()) }
        let locates = Counter()
        let state = managed(new)
        let runner = EngineRelaunchingRunner(base: base, recovery: EngineRecovery(locate: {
            locates.bump()
            try? await Task.sleep(for: .milliseconds(300))
            return state
        }))

        async let a = runner.run(executable: old, arguments: ["a"], environment: [:], workingDirectory: nil)
        async let b = runner.run(executable: old, arguments: ["b"], environment: [:], workingDirectory: nil)
        async let c = runner.run(executable: old, arguments: ["c"], environment: [:], workingDirectory: nil)
        let codes = try await [a, b, c].map(\.exitCode)

        #expect(codes == [0, 0, 0])
        #expect(locates.value == 1)
        let ranOnNew: [String] = base.calls.filter { $0.executable == new }.compactMap(\.arguments.first).sorted()
        #expect(ranOnNew == ["a", "b", "c"])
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
