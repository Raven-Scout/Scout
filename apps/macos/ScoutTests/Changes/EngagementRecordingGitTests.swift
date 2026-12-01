import Foundation
import Testing
@testable import Scout

/// A base git that records its commits and can be told to throw.
private final class FakeGit: GitServiceProtocol, @unchecked Sendable {
    struct Boom: Error {}
    private let lock = NSLock()
    private var _commits: [[String]] = []
    let fails: Bool
    init(fails: Bool = false) { self.fails = fails }
    var commits: [[String]] { lock.withLock { _commits } }
    func commitPaths(_ relPaths: [String], message: String) async throws {
        lock.withLock { _commits.append(relPaths) }
        if fails { throw Boom() }
    }
}

private final class Counter: @unchecked Sendable {
    private let lock = NSLock()
    private var n = 0
    var count: Int { lock.withLock { n } }
    func bump() { lock.withLock { n += 1 } }
}

/// Keeps each started recording, so a test can await it after the commit returned.
private final class Spawned: @unchecked Sendable {
    private let lock = NSLock()
    private var tasks: [Task<Void, Never>] = []
    var spawn: EngagementRecordingGit.Spawn {
        { [self] work in lock.withLock { tasks.append(Task { await work() }) } }
    }
    var count: Int { lock.withLock { tasks.count } }
    func drain() async { for t in lock.withLock({ tasks }) { await t.value } }
}

/// A gate a recording waits on, so a test can show the commit returned before the recording finished.
private actor Gate {
    private var open = false
    private var waiters: [CheckedContinuation<Void, Never>] = []
    func wait() async {
        if open { return }
        await withCheckedContinuation { waiters.append($0) }
    }
    func release() {
        open = true
        waiters.forEach { $0.resume() }
        waiters = []
    }
}

@MainActor
@Suite("EngagementRecordingGit")
struct EngagementRecordingGitTests {
    private static let exe = URL(fileURLWithPath: "/usr/bin/scoutctl")

    private func rig(recordExit: Int32 = 0) -> (RuleBasedRunner, ChangesDecisions, EngagementRecorder) {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["engagement", "record"], stderr: recordExit == 0 ? "" : "refused\n", exit: recordExit)
        let decisions = ChangesDecisions(runner: runner, scoutctl: { Self.exe })
        let recorder = EngagementRecorder()
        recorder.bind(decisions)
        return (runner, decisions, recorder)
    }

    @Test func aSuccessfulCommitRecordsOneAppEdit() async throws {
        let (runner, decisions, recorder) = rig()
        defer { withExtendedLifetime(decisions) {} }
        let base = FakeGit()
        let spawned = Spawned()
        let git = EngagementRecordingGit(base: base, record: { await recorder.record() }, spawn: spawned.spawn)
        try await git.commitPaths(["a.md"], message: "m")
        await spawned.drain()
        #expect(base.commits == [["a.md"]])
        #expect(runner.calls.count == 1)
        #expect(runner.calls.last?.arguments == ["engagement", "record", "app-edit", "--surface", "app"])
    }

    @Test func aFailedCommitRecordsNothing() async {
        let counter = Counter()
        let spawned = Spawned()
        let git = EngagementRecordingGit(base: FakeGit(fails: true), record: { counter.bump() }, spawn: spawned.spawn)
        await #expect(throws: FakeGit.Boom.self) { try await git.commitPaths(["a.md"], message: "m") }
        await spawned.drain()
        #expect(spawned.count == 0 && counter.count == 0)
    }

    @Test func aRefusedRecordNeverFailsTheWrite() async throws {
        let (runner, decisions, recorder) = rig(recordExit: 2)
        defer { withExtendedLifetime(decisions) {} }
        let base = FakeGit()
        let spawned = Spawned()
        let git = EngagementRecordingGit(base: base, record: { await recorder.record() }, spawn: spawned.spawn)
        try await git.commitPaths(["a.md"], message: "m")   // does not throw
        await spawned.drain()
        #expect(base.commits.count == 1)
        #expect(runner.calls.count == 1)
    }

    @Test func theCommitReturnsBeforeTheRecordingFinishes() async throws {
        let gate = Gate()
        let counter = Counter()
        let spawned = Spawned()
        let git = EngagementRecordingGit(
            base: FakeGit(),
            record: { await gate.wait(); counter.bump() },
            spawn: spawned.spawn
        )
        try await git.commitPaths(["a.md"], message: "m")   // returns with the recording still waiting
        #expect(spawned.count == 1 && counter.count == 0)
        await gate.release()
        await spawned.drain()
        #expect(counter.count == 1)
    }

    @Test func theDefaultSpawnStillRecords() async throws {
        let gate = Gate()
        let git = EngagementRecordingGit(base: FakeGit(), record: { await gate.release() })
        try await git.commitPaths(["a.md"], message: "m")
        await gate.wait()   // returns once the detached recording ran
    }

    @Test func anUnboundRecorderDoesNothing() async throws {
        let recorder = EngagementRecorder()
        let git = EngagementRecordingGit(base: FakeGit(), record: { await recorder.record() })
        try await git.commitPaths(["a.md"], message: "m")
    }

    @Test func aRecorderDoesNotKeepDecisionsAlive() async {
        let recorder = EngagementRecorder()
        weak var weakDecisions: ChangesDecisions?
        do {
            let d = ChangesDecisions(runner: RuleBasedRunner(), scoutctl: { nil })
            weakDecisions = d
            recorder.bind(d)
        }
        #expect(weakDecisions == nil)
        await recorder.record()   // no crash, nothing to do
    }
}
