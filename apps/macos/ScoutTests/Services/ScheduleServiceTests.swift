import Testing
import Foundation
@testable import Scout

/// Mock `ProcessRunner` that returns canned stdout payloads from a FIFO
/// queue — each `run(...)` consumes one entry. Tests that exercise multi-
/// refresh sequences (e.g. "valid then malformed") rely on the queue so
/// they can drive the same service instance through a sequence of stubbed
/// outputs without juggling instances. If the queue is exhausted, the last
/// payload is reused — most single-refresh tests just push one entry.
///
/// Conforms in an extension: Swift 6.2 can reject an actor that takes a
/// `nonisolated protocol` conformance on its declaration.
actor StubScheduleRunner {
    struct Call: Sendable {
        let executable: URL
        let arguments: [String]
    }

    private(set) var calls: [Call] = []
    private var outputs: [Data]
    private let exitCode: Int32

    init(stdout: String, exitCode: Int32 = 0) {
        self.outputs = [stdout.data(using: .utf8) ?? Data()]
        self.exitCode = exitCode
    }

    init(stdouts: [String], exitCode: Int32 = 0) {
        self.outputs = stdouts.map { $0.data(using: .utf8) ?? Data() }
        self.exitCode = exitCode
    }

    private func record(executable: URL, arguments: [String]) {
        calls.append(.init(executable: executable, arguments: arguments))
    }

    private func consume() -> Data {
        // Pop from the front; reuse the last entry if exhausted so callers
        // that don't care about the queue (single-refresh tests) keep working.
        if outputs.count > 1 {
            return outputs.removeFirst()
        }
        return outputs.first ?? Data()
    }
}

extension StubScheduleRunner: ProcessRunner {
    nonisolated func run(
        executable: URL, arguments: [String],
        environment: [String: String], workingDirectory: URL?
    ) async throws -> ProcessResult {
        await record(executable: executable, arguments: arguments)
        let payload = await consume()
        return ProcessResult(exitCode: exitCode, stdout: payload, stderr: Data())
    }
}

/// Fixed clock pinned before the May 2026 test fixtures so the
/// "drop past entries" filter introduced for CC-2/CC-3 doesn't strip the
/// hard-coded fixture dates as the wall clock marches forward. Anchor:
/// 2026-04-01 UTC — before every `scheduled_at_utc` in this file.
struct FixedScheduleClock: ClockSource {
    func now() -> Date {
        var c = DateComponents()
        c.year = 2026; c.month = 4; c.day = 1
        c.hour = 0; c.minute = 0; c.second = 0
        c.timeZone = TimeZone(identifier: "UTC")
        return Calendar(identifier: .gregorian).date(from: c) ?? .distantPast
    }
}

/// Mock that throws to exercise error swallowing.
struct ThrowingRunner: ProcessRunner {
    struct E: Error {}
    func run(
        executable: URL, arguments: [String],
        environment: [String: String], workingDirectory: URL?
    ) async throws -> ProcessResult {
        throw E()
    }
}

@Suite("ScheduleService")
@MainActor
struct ScheduleServiceTests {
    private static let validJSON = """
    [
      {"slot_key": "morning-briefing", "slot_type": "briefing",
       "scheduled_at_local": "2026-05-08T08:00:00-04:00",
       "scheduled_at_utc": "2026-05-08T12:00:00Z"},
      {"slot_key": "evening-consolidation", "slot_type": "consolidation",
       "scheduled_at_local": "2026-05-07T19:00:00-04:00",
       "scheduled_at_utc": "2026-05-07T23:00:00Z"},
      {"slot_key": "dreaming-evening", "slot_type": "dreaming",
       "scheduled_at_local": "2026-05-07T18:30:00-04:00",
       "scheduled_at_utc": "2026-05-07T22:30:00Z"}
    ]
    """

    @Test func refreshDecodesJSONIntoUpcoming() async {
        let runner = StubScheduleRunner(stdout: Self.validJSON)
        let service = ScheduleService(
            scoutctl: URL(fileURLWithPath: "/usr/bin/env"),
            runner: runner,
            argumentsPrefix: ["scoutctl"],
            clock: FixedScheduleClock()
        )
        await service.refresh()
        let upcoming = service.upcoming
        #expect(upcoming.count == 3)
        // CC-2/CC-3: ScheduleService now sorts chronologically and filters
        // past entries. With FixedScheduleClock pinned at 2026-04-01, all
        // three fixture entries are future, and they come back in
        // soonest-first order: 5/7 22:30 → 5/7 23:00 → 5/8 12:00.
        #expect(upcoming[0].slotKey == "dreaming-evening")
        #expect(upcoming[0].type == .dreaming)
        #expect(upcoming[1].slotKey == "evening-consolidation")
        #expect(upcoming[1].type == .consolidation)
        #expect(upcoming[2].slotKey == "morning-briefing")
        #expect(upcoming[2].type == .morningBriefing)
    }

    @Test func refreshPassesExpectedArguments() async {
        let runner = StubScheduleRunner(stdout: Self.validJSON)
        let service = ScheduleService(
            scoutctl: URL(fileURLWithPath: "/usr/bin/env"),
            runner: runner,
            argumentsPrefix: ["scoutctl"],
            clock: FixedScheduleClock()
        )
        await service.refresh()
        let calls = await runner.calls
        #expect(calls.count == 1)
        #expect(calls[0].executable.path == "/usr/bin/env")
        #expect(calls[0].arguments == [
            "scoutctl", "schedule", "list-upcoming", "--window", "192", "--json",
        ])
    }

    /// Finding #17: a 24-hour window left out every slot that fires later
    /// in the week, so the look-ahead covers more than a whole week.
    @Test func lookAheadCoversAWholeWeek() {
        #expect(ScheduleService.lookAheadHours > 7 * 24)
    }

    /// Finding #17: a schedule made in the app (a key the app doesn't know)
    /// takes its type from `slot_type` and keeps its own name.
    @Test func refreshKeepsSlotsMadeInTheApp() async {
        let json = """
        [
          {"slot_key": "late-research", "slot_type": "research",
           "scheduled_at_local": "2026-05-09T21:00:00-04:00",
           "scheduled_at_utc": "2026-05-10T01:00:00Z"},
          {"slot_key": "saturday-weekend-briefing", "slot_type": "briefing",
           "scheduled_at_local": "2026-05-09T09:00:00-04:00",
           "scheduled_at_utc": "2026-05-09T13:00:00Z"},
          {"slot_key": "focus-hour", "slot_type": "consolidation",
           "scheduled_at_local": "2026-05-08T14:00:00-04:00",
           "scheduled_at_utc": "2026-05-08T18:00:00Z"},
          {"slot_key": "evening-consolidation", "slot_type": "consolidation",
           "scheduled_at_local": "2026-05-07T19:00:00-04:00",
           "scheduled_at_utc": "2026-05-07T23:00:00Z"}
        ]
        """
        let service = ScheduleService(
            scoutctl: URL(fileURLWithPath: "/usr/bin/env"),
            runner: StubScheduleRunner(stdout: json),
            argumentsPrefix: ["scoutctl"],
            clock: FixedScheduleClock()
        )
        await service.refresh()
        let byKey = Dictionary(uniqueKeysWithValues: service.upcoming.map { ($0.slotKey, $0) })
        #expect(service.upcoming.count == 4)
        #expect(byKey["late-research"]?.type == .research)
        #expect(byKey["late-research"]?.displayName == "Late research")
        #expect(byKey["saturday-weekend-briefing"]?.type == .weekendBriefing)
        #expect(byKey["focus-hour"]?.type == .consolidation)
        #expect(byKey["focus-hour"]?.displayName == "Focus hour")
        // A default schedule is named from its slot key too, as the Runs list
        // names its finished runs: not its type's "Consolidation".
        #expect(byKey["evening-consolidation"]?.displayName == "Evening consolidation")
        #expect(byKey["evening-consolidation"]?.displayName
                == DisplayName.ledgerRun(slot: "evening-consolidation", mode: "scout"))
    }

    @Test func refreshWithEmptyJSONProducesEmptyUpcoming() async {
        let runner = StubScheduleRunner(stdout: "[]")
        let service = ScheduleService(
            scoutctl: URL(fileURLWithPath: "/usr/bin/env"),
            runner: runner,
            argumentsPrefix: ["scoutctl"],
            clock: FixedScheduleClock()
        )
        await service.refresh()
        #expect(service.upcoming.isEmpty)
    }

    @Test func refreshWithMalformedJSONLeavesUpcomingUnchanged() async {
        // Queue: first refresh returns valid JSON; second returns garbage.
        // The service should keep the last-good `upcoming` instead of
        // resetting to `[]` when decoding throws.
        let runner = StubScheduleRunner(stdouts: [Self.validJSON, "{not valid json"])
        let service = ScheduleService(
            scoutctl: URL(fileURLWithPath: "/usr/bin/env"),
            runner: runner,
            argumentsPrefix: ["scoutctl"],
            clock: FixedScheduleClock()
        )
        await service.refresh()
        let lastGood = service.upcoming
        #expect(!lastGood.isEmpty)

        await service.refresh()  // malformed payload — should be swallowed.
        #expect(service.upcoming == lastGood)
        // lastError carries an actionable snippet, not just "not valid JSON".
        let err = service.lastError ?? ""
        #expect(err.contains("wasn't JSON"), "got: \(err)")
        #expect(err.contains("{not valid json"), "got: \(err)")
    }

    @Test func formatDecodeFailureIncludesStdoutSnippet() {
        let stdout = "Traceback (most recent call last):\n  File foo".data(using: .utf8)!
        let msg = ScheduleService.formatDecodeFailure(stdout: stdout, stderr: Data())
        #expect(msg.contains("Traceback"))
        #expect(msg.contains("wasn't JSON"))
        // Multi-line stdout should be flattened to one line.
        #expect(!msg.contains("\n"))
    }

    @Test func formatDecodeFailureFallsBackToStderr() {
        let stderr = "scoutctl: error: no such option: --json".data(using: .utf8)!
        let msg = ScheduleService.formatDecodeFailure(stdout: Data(), stderr: stderr)
        #expect(msg.contains("no such option"))
        #expect(msg.contains("stderr"))
    }

    @Test func formatDecodeFailureReportsEmpty() {
        let msg = ScheduleService.formatDecodeFailure(stdout: Data(), stderr: Data())
        #expect(msg.contains("empty output"))
    }

    @Test func previewBytesTruncatesAndAppendsEllipsis() {
        let long = String(repeating: "x", count: 500).data(using: .utf8)!
        let preview = ScheduleService.previewBytes(long, max: 50)
        #expect(preview.count == 51, "expected 50 chars + ellipsis, got \(preview.count)")
        #expect(preview.hasSuffix("…"))
    }

    @Test func refreshSwallowsRunnerErrors() async {
        let service = ScheduleService(
            scoutctl: URL(fileURLWithPath: "/usr/bin/env"),
            runner: ThrowingRunner(),
            argumentsPrefix: ["scoutctl"]
        )
        // Should not crash or throw; upcoming stays at default (empty).
        await service.refresh()
        #expect(service.upcoming.isEmpty)
    }

    /// A missing `scoutctl` (ENOENT) points the user at Settings ▸ Engine
    /// without promising an Install/Repair control Part B doesn't ship.
    @Test func missingScoutctlPointsAtSettingsEngine() async {
        let service = ScheduleService(
            scoutctl: URL(fileURLWithPath: "/Users/alex/.local/bin/scoutctl"),
            runner: RuleBasedRunner()  // no rules: every call throws ENOENT
        )
        await service.refresh()
        #expect(service.lastError == "Scout engine not found — see Settings ▸ Engine.")
    }

    @Test func startIsIdempotent() async {
        // Calling start() twice in a row should not crash and should not
        // orphan a still-firing timer. After stop(), the timer reference
        // is cleared.
        let runner = StubScheduleRunner(stdout: Self.validJSON)
        let service = ScheduleService(
            scoutctl: URL(fileURLWithPath: "/usr/bin/env"),
            runner: runner,
            argumentsPrefix: ["scoutctl"],
            clock: FixedScheduleClock()
        )
        service.start()
        service.start()
        service.stop()
        // No assertion on internal pollTimer — relying on no-crash + the
        // implementation's invalidate-before-reassign guard.
    }

    /// Only a `slot_type` this build doesn't know is dropped; an unknown
    /// key alone no longer is (finding #17).
    @Test func refreshSkipsUnknownSlotTypes() async {
        let mixedJSON = """
        [
          {"slot_key": "morning-briefing", "slot_type": "briefing",
           "scheduled_at_local": "2026-05-08T08:00:00-04:00",
           "scheduled_at_utc": "2026-05-08T12:00:00Z"},
          {"slot_key": "totally-made-up", "slot_type": "mystery",
           "scheduled_at_local": "2026-05-08T09:00:00-04:00",
           "scheduled_at_utc": "2026-05-08T13:00:00Z"}
        ]
        """
        let runner = StubScheduleRunner(stdout: mixedJSON)
        let service = ScheduleService(
            scoutctl: URL(fileURLWithPath: "/usr/bin/env"),
            runner: runner,
            argumentsPrefix: ["scoutctl"],
            clock: FixedScheduleClock()
        )
        await service.refresh()
        // The slot with the unknown type is dropped by compactMap.
        #expect(service.upcoming.count == 1)
        #expect(service.upcoming[0].slotKey == "morning-briefing")
    }
}
