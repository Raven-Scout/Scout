import Foundation
import Testing
@testable import Scout

/// A runner whose calls wait until `release()`, so a test can hold an engine read open. Every call after
/// `release()` answers at once.
final class HeldRunner: ProcessRunner, @unchecked Sendable {
    private let lock = NSLock()
    private var held: [CheckedContinuation<Void, Never>] = []
    private var open = false
    private var count = 0
    private let result: ProcessResult

    init(stdout: String) {
        result = ProcessResult(exitCode: 0, stdout: Data(stdout.utf8), stderr: Data())
    }

    var callCount: Int { lock.withLock { count } }

    func run(executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?) async throws -> ProcessResult {
        await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in
            let goNow: Bool = lock.withLock {
                count += 1
                if open { return true }
                held.append(continuation)
                return false
            }
            if goNow { continuation.resume() }
        }
        return result
    }

    func release() {
        let waiting: [CheckedContinuation<Void, Never>] = lock.withLock {
            open = true
            defer { held = [] }
            return held
        }
        waiting.forEach { $0.resume() }
    }

    /// Waits (up to a few seconds) until at least `calls` calls have started.
    func waitForCalls(_ calls: Int) async throws {
        for _ in 0..<1_000 where callCount < calls {
            try await Task.sleep(for: .milliseconds(5))
        }
        #expect(callCount >= calls)
    }
}

/// A runner whose every call fails to start the process.
final class CountingThrowingRunner: ProcessRunner, @unchecked Sendable {
    private let lock = NSLock()
    private var count = 0
    var callCount: Int { lock.withLock { count } }

    func run(executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?) async throws -> ProcessResult {
        lock.withLock { count += 1 }
        throw ProcessLaunchError(executable: executable, underlying: CocoaError(.fileNoSuchFile))
    }
}

/// A clock a test moves by hand.
@MainActor
final class HandClock {
    var date = Date(timeIntervalSince1970: 1_800_000_000)
}

/// #938: a poller's timer tick never starts a second engine read while the previous one is still running.
@MainActor
@Suite("PollTick")
struct PollTickTests {
    /// Holds the first read open, ticks (nothing runs), releases it, ticks again (a read runs).
    private func tickSkipsWhileReading(_ runner: HeldRunner, refresh: @escaping @MainActor () async -> Void,
                                       tick: @MainActor () async -> Void, isReading: @MainActor () -> Bool) async throws {
        let first = Task { await refresh() }
        try await runner.waitForCalls(1)
        #expect(isReading())
        let started = runner.callCount
        await tick()
        await tick()
        #expect(runner.callCount == started)
        runner.release()
        await first.value
        #expect(!isReading())
        await tick()
        #expect(runner.callCount > started)
    }

    @Test func changesService() async throws {
        let runner = HeldRunner(stdout: "{}")
        let svc = ChangesService(
            scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, runner: runner,
            logsDirectory: URL(fileURLWithPath: "/tmp/nonexistent-\(UUID().uuidString)"),
            pendingDirectory: URL(fileURLWithPath: "/tmp/nonexistent-\(UUID().uuidString)"),
            fileEvents: NoopFS())
        try await tickSkipsWhileReading(runner, refresh: { await svc.refresh() }, tick: { await svc.tick() },
                                        isReading: { svc.isReading })
    }

    @Test func engineHealthService() async throws {
        let layout = try EngineHealthServiceTests().managedHome()
        defer { try? FileManager.default.removeItem(at: layout.home) }
        let runner = HeldRunner(stdout: #"{"severity": "green", "errors": [], "warnings": []}"#)
        let svc = EngineHealthService(locator: EngineLocator(layout: layout), runner: runner)
        try await tickSkipsWhileReading(runner, refresh: { await svc.refresh() }, tick: { await svc.tick() },
                                        isReading: { svc.isReading })
    }

    @Test func runLedgerService() async throws {
        let runner = HeldRunner(stdout: "{}")
        let svc = RunLedgerService(scoutctl: URL(fileURLWithPath: "/usr/bin/false"), runner: runner,
                                   logsDirectory: URL(fileURLWithPath: "/tmp/nonexistent-\(UUID().uuidString)"),
                                   fileEvents: NoopFS())
        try await tickSkipsWhileReading(runner, refresh: { await svc.refresh() }, tick: { await svc.tick() },
                                        isReading: { svc.isReading })
    }

    @Test func scheduleService() async throws {
        let runner = HeldRunner(stdout: "[]")
        let svc = ScheduleService(scoutctl: URL(fileURLWithPath: "/usr/bin/scoutctl"), runner: runner)
        try await tickSkipsWhileReading(runner, refresh: { await svc.refresh() }, tick: { await svc.tick() },
                                        isReading: { svc.isReading })
    }

    /// A read the timer didn't start (a file event, a user action) still runs while another is in flight: only
    /// the timer's tick waits its turn.
    @Test func anExplicitRefreshStillRunsWhileAReadIsInFlight() async throws {
        let runner = HeldRunner(stdout: "[]")
        let svc = ScheduleService(scoutctl: URL(fileURLWithPath: "/usr/bin/scoutctl"), runner: runner)
        let first = Task { await svc.refresh() }
        try await runner.waitForCalls(1)
        let second = Task { await svc.refresh() }
        try await runner.waitForCalls(2)
        runner.release()
        await first.value
        await second.value
        #expect(runner.callCount == 2)
        #expect(!svc.isReading)
    }

    /// The process runner has no timeout: a read that never returns would stop the timer for good. Past three of its
    /// intervals it counts as dead, and the next tick reads again.
    @Test func aHungReadStopsBlockingTicksAfterThreeIntervals() async throws {
        let runner = HeldRunner(stdout: "[]")
        let svc = ScheduleService(scoutctl: URL(fileURLWithPath: "/usr/bin/scoutctl"), runner: runner)
        let clock = HandClock()
        svc.readGate.now = { clock.date }
        #expect(svc.readGate.staleAfter == 180)
        let hung = Task { await svc.refresh() }
        try await runner.waitForCalls(1)
        clock.date += 179
        let tick = Task { await svc.tick() }
        try await Task.sleep(for: .milliseconds(50))
        #expect(runner.callCount == 1)
        clock.date += 1
        let late = Task { await svc.tick() }
        try await runner.waitForCalls(2)
        #expect(runner.callCount == 2)
        runner.release()
        await hung.value
        await tick.value
        await late.value
        #expect(!svc.isReading)
    }

    /// `start(interval:)` sets the cutoff from the interval it was given.
    @Test func theCutoffFollowsTheInterval() {
        let svc = ChangesService(
            scoutctl: { nil }, runner: CountingThrowingRunner(),
            logsDirectory: URL(fileURLWithPath: "/tmp/nonexistent-\(UUID().uuidString)"),
            pendingDirectory: URL(fileURLWithPath: "/tmp/nonexistent-\(UUID().uuidString)"),
            fileEvents: NoopFS())
        #expect(svc.readGate.staleAfter == 900)
        svc.start(interval: 10)
        #expect(svc.readGate.staleAfter == 30)
    }

    /// A read that throws is over: the gate clears and the next tick reads.
    @Test func aReadThatThrowsClearsTheGate() async {
        let runner = CountingThrowingRunner()
        let svc = RunLedgerService(scoutctl: URL(fileURLWithPath: "/usr/bin/false"), runner: runner,
                                   logsDirectory: URL(fileURLWithPath: "/tmp/nonexistent-\(UUID().uuidString)"),
                                   fileEvents: NoopFS())
        await svc.refresh()
        #expect(!svc.isReading)
        await svc.tick()
        #expect(runner.callCount == 2)
    }
}
