import Foundation
import Testing
@testable import Scout

/// `ActionItemWrites` is the one write path the Daily Briefing's rows, the action item page and the Board
/// share: the gate (engine check and day rule, read at call time), the write, the reparse and the undo.
@MainActor
@Suite("Action item writes", .serialized)
struct ActionItemWritesTests {
    private static let prague: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "Europe/Prague")!
        c.locale = Locale(identifier: "en_US_POSIX")
        return c
    }()

    /// The day rule compares days in `Calendar.current`, which `ActionItemWrites` does not take as a
    /// parameter. The midnight test builds its dates in that calendar's zone, so 23:59 and 00:01 fall on
    /// either side of the midnight the rule sees, on this Mac and on a UTC runner alike.
    private static let local: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = .current
        c.locale = Locale(identifier: "en_US_POSIX")
        return c
    }()

    private static func date(_ cal: Calendar, _ day: Int, _ hour: Int, _ minute: Int) -> Date {
        cal.date(from: DateComponents(year: 2026, month: 12, day: day, hour: hour, minute: minute))!
    }

    /// Settable "now" for `today()`.
    private final class Clock {
        var now: Date
        init(_ now: Date) { self.now = now }
    }

    private struct Fixture {
        let vault: SmokeVault
        let recorder: RecordingRunner
        let environment: ActionItemsEnvironmentState
        let writes: ActionItemWrites
    }

    private static let done = WriteOp.markDone(subject: "Reply to Priya", shortPrefix: "XI7391")

    private func fixture(displayed: Date, clock: Clock, undoManager: UndoManager? = nil) throws -> Fixture {
        let vault = try SmokeVault()
        let recorder = RecordingRunner()
        let writer = ActionItemsWriter(
            scoutctl: URL(fileURLWithPath: "/usr/local/bin/scoutctl"),
            actionItemsDirectory: vault.root.appendingPathComponent("action-items"),
            scoutDirectory: vault.root,
            runner: recorder,
            gitService: nil)
        let environment = ActionItemsEnvironmentState()
        let writes = ActionItemWrites(today: { clock.now })
        writes.context = .init(
            writer: writer,
            documents: vault.state.actionItemsDocumentService,
            environment: environment,
            vaultUndo: vault.state.vaultUndo,
            undoManager: undoManager,
            displayedDate: { displayed },
            reopened: { _, _ in })
        return Fixture(vault: vault, recorder: recorder, environment: environment, writes: writes)
    }

    @Test func anEarlierDayIsRefusedBeforeTheWriter() async throws {
        let f = try fixture(displayed: Self.date(Self.prague, 8, 12, 0),
                            clock: Clock(Self.date(Self.prague, 9, 12, 0)))
        defer { f.vault.tearDown() }
        await #expect(throws: ActionItemsWritesOffError(reason: .earlierDay)) {
            try await f.writes.submit(Self.done, lineNumber: nil)
        }
        #expect(await f.recorder.calls.isEmpty)
    }

    @Test func aFailedEngineCheckIsRefusedAsEngine() async throws {
        let day = Self.date(Self.prague, 9, 12, 0)
        let f = try fixture(displayed: day, clock: Clock(day))
        defer { f.vault.tearDown() }
        f.environment.result = .init(ok: false, message: "x")
        #expect(!f.writes.writesEnabled(displayed: day))
        await #expect(throws: ActionItemsWritesOffError(reason: .engine)) {
            try await f.writes.submit(Self.done, lineNumber: nil)
        }
        #expect(await f.recorder.calls.isEmpty)
    }

    @Test func midnightTurnsAnOpenPageReadOnly() async throws {
        let displayed = Self.date(Self.local, 8, 0, 0)
        let clock = Clock(Self.date(Self.local, 8, 23, 59))
        let f = try fixture(displayed: displayed, clock: clock)
        defer { f.vault.tearDown() }

        #expect(f.writes.writesEnabled(displayed: displayed))
        try await f.writes.submit(Self.done, lineNumber: nil)
        #expect(await f.recorder.calls.count == 1)

        clock.now = Self.date(Self.local, 9, 0, 1)
        #expect(!f.writes.writesEnabled(displayed: displayed))
        await #expect(throws: ActionItemsWritesOffError(reason: .earlierDay)) {
            try await f.writes.submit(Self.done, lineNumber: nil)
        }
        #expect(await f.recorder.calls.count == 1)
    }

    @Test func aDoneRegistersItsUndo() async throws {
        let day = Self.date(Self.prague, 9, 12, 0)
        let undoManager = UndoManager()
        let f = try fixture(displayed: day, clock: Clock(day), undoManager: undoManager)
        defer { f.vault.tearDown() }
        #expect(!undoManager.canUndo)
        try await f.writes.submit(Self.done, lineNumber: nil)
        #expect(undoManager.canUndo)
    }

    @Test func noContextRefusesTheWrite() async {
        let writes = ActionItemWrites()
        await #expect(throws: ActionItemsWritesOffError.self) {
            try await writes.submit(Self.done, lineNumber: nil)
        }
        #expect(!writes.writesEnabled(displayed: ActionItemsDay.today()))
    }

    @Test func aNewerToastReplacesTheOlder() {
        let writes = ActionItemWrites()
        #expect(writes.toast == nil)
        writes.showToast("a")
        #expect(writes.toast == "a")
        writes.showToast("b")
        #expect(writes.toast == "b")
    }
}
