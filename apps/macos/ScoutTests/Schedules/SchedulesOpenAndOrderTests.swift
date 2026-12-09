import Foundation
import Testing
@testable import Scout

/// The Schedules page lists schedules by time of day, opens on the schedule
/// the app already holds, and counts nothing it hasn't loaded.

private func slot(_ key: String, at time: String, type: SlotType = .consolidation) -> Slot {
    Slot(key: key, type: type, runner: "run-scout.sh", firesAtLocal: time,
         weekdays: ["Mon", "Tue", "Wed", "Thu", "Fri"],
         missedWindowHours: 4, onMiss: .fire, cooldownMinutes: 60)
}

// MARK: - Order

@Suite("Schedules — time order")
@MainActor
struct SchedulesOrderTests {
    @Test("earliest first, whatever order the engine listed them in")
    func earliestFirst() {
        let listed = [slot("research", at: "14:30"), slot("morning-briefing", at: "07:45"),
                      slot("dreaming-nightly", at: "22:15"), slot("late-check", at: "00:20")]
        #expect(SchedulesOrder.byTimeOfDay(listed).map(\.firesAtLocal) == ["00:20", "07:45", "14:30", "22:15"])
    }

    @Test("two at the same time go by the name shown, not the key")
    func sameTimeGoesByName() {
        // By key, dreaming-evening comes first; it reads "Evening dreaming",
        // which sorts after "Evening consolidation".
        let listed = [slot("dreaming-evening", at: "18:00", type: .dreaming),
                      slot("evening-consolidation", at: "18:00"),
                      slot("morning-briefing", at: "06:10", type: .briefing)]
        let ordered = SchedulesOrder.byTimeOfDay(listed)
        #expect(ordered.map(\.key) == ["morning-briefing", "evening-consolidation", "dreaming-evening"])
        // The same answer from the other starting order.
        #expect(SchedulesOrder.byTimeOfDay(listed.reversed()).map(\.key) == ordered.map(\.key))
    }

    @Test("times compare as times, and one that isn't a time goes last")
    func timesCompareAsTimes() {
        #expect(SchedulesOrder.minuteOfDay("00:00") == 0)
        #expect(SchedulesOrder.minuteOfDay("09:05") == 545)
        #expect(SchedulesOrder.minuteOfDay("23:59") == 1439)
        let listed = [slot("broken", at: "soon"), slot("late", at: "21:00"), slot("early", at: "06:30")]
        #expect(SchedulesOrder.byTimeOfDay(listed).map(\.key) == ["early", "late", "broken"])
    }

    @Test("an empty schedule stays empty")
    func emptyStaysEmpty() {
        #expect(SchedulesOrder.byTimeOfDay([]).isEmpty)
    }

    @Test("every view and the arrow keys get the filtered list in time order")
    func listedSlotsAreFilteredThenOrdered() {
        let listed = [slot("evening-consolidation", at: "19:40"), slot("research", at: "15:10", type: .research),
                      slot("midday-consolidation", at: "12:20"), slot("morning-briefing", at: "06:50", type: .briefing)]
        let all = SchedulesView.listedSlots(listed, filter: .all)
        #expect(all.map(\.key) == ["morning-briefing", "midday-consolidation", "research", "evening-consolidation"])
        #expect(SchedulesView.listedSlots(listed, filter: .type(.consolidation)).map(\.key)
                == ["midday-consolidation", "evening-consolidation"])
        // The arrow keys walk the rows as drawn: a new, unsaved one first.
        let draft = SchedulesView.makeNewDraftSlot(key: "new-slot-1")
        #expect(SchedulesMasterTable.keyboardOrder(slots: all, newDraftSlot: draft)
                == ["new-slot-1", "morning-briefing", "midday-consolidation", "research", "evening-consolidation"])
    }
}

// MARK: - Opening the page on a held schedule

private let morningJSON = """
[{"key":"morning-briefing","type":"briefing","runner":"run-scout.sh",
  "fires_at_local":"08:00","weekdays":["Mon","Tue","Wed","Thu","Fri"],
  "missed_window_hours":4,"on_miss":"fire","cooldown_minutes":60,
  "budget_usd":null,"tz":null,"runtime":"local"}]
"""

private let movedJSON = """
[{"key":"morning-briefing","type":"briefing","runner":"run-scout.sh",
  "fires_at_local":"09:15","weekdays":["Mon","Tue","Wed","Thu","Fri"],
  "missed_window_hours":4,"on_miss":"fire","cooldown_minutes":60,
  "budget_usd":null,"tz":null,"runtime":"local"}]
"""

private let morningYAML = """
schema_version: 1
slots:
  morning-briefing:
    type: briefing
    runner: run-scout.sh
    fires_at_local: "08:00"
    weekdays: [Mon, Tue, Wed, Thu, Fri]
    missed_window_hours: 4
    on_miss: fire
    cooldown_minutes: 60
"""

/// Answers `schedule list` from a queue (the last answer repeats). With
/// `holdsAfterFirst`, every call after the first waits until the test lets it
/// through, so a test can look at the page while a refresh is in flight.
private actor HoldingScheduleRunner {
    private var outputs: [Data]
    private let holdsAfterFirst: Bool
    private(set) var calls = 0
    private var released = false
    private var waiting: [CheckedContinuation<Void, Never>] = []

    init(stdouts: [String], holdsAfterFirst: Bool = false) {
        self.outputs = stdouts.map { Data($0.utf8) }
        self.holdsAfterFirst = holdsAfterFirst
    }

    func release() {
        released = true
        waiting.forEach { $0.resume() }
        waiting = []
    }

    fileprivate func next() async -> Data {
        calls += 1
        if holdsAfterFirst, calls > 1, !released {
            await withCheckedContinuation { waiting.append($0) }
        }
        return outputs.count > 1 ? outputs.removeFirst() : (outputs.first ?? Data())
    }
}

extension HoldingScheduleRunner: ProcessRunner {
    nonisolated func run(
        executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?
    ) async throws -> ProcessResult {
        ProcessResult(exitCode: 0, stdout: await next(), stderr: Data())
    }
}

@MainActor
private func makeService(_ runner: HoldingScheduleRunner) throws -> (ScheduleEditService, URL) {
    let dir = URL(fileURLWithPath: NSTemporaryDirectory())
        .appendingPathComponent("schedule-open-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    let canonical = dir.appendingPathComponent("schedule.yaml")
    try morningYAML.write(to: canonical, atomically: true, encoding: .utf8)
    let service = ScheduleEditService(
        scoutctl: URL(fileURLWithPath: "/usr/bin/env"), runner: runner,
        canonicalSchedulePath: canonical, argumentsPrefix: ["scoutctl"])
    return (service, canonical)
}

/// What the page's list area shows for the service as it stands.
@MainActor
private func shown(_ service: ScheduleEditService, isRefreshing: Bool) -> SchedulesView.ContentState {
    SchedulesView.contentState(loadState: service.loadState, isRefreshing: isRefreshing,
                               hasVisibleSlots: !service.slots.isEmpty, hasNewDraft: false)
}

@Suite("Schedules — opening on the held schedule")
@MainActor
struct SchedulesHeldScheduleTests {
    @Test("the spinner is only for a schedule that has never loaded")
    func spinnerOnlyBeforeFirstLoad() {
        #expect(SchedulesView.contentState(loadState: .notLoaded, isRefreshing: true,
                                           hasVisibleSlots: false, hasNewDraft: false) == .loading)
        #expect(SchedulesView.contentState(loadState: .notLoaded, isRefreshing: false,
                                           hasVisibleSlots: false, hasNewDraft: false) == .loading)
        // Once loaded, a refresh in flight never hides the list or the empty state.
        #expect(SchedulesView.contentState(loadState: .loaded, isRefreshing: true,
                                           hasVisibleSlots: true, hasNewDraft: false) == .slots)
        #expect(SchedulesView.contentState(loadState: .loaded, isRefreshing: true,
                                           hasVisibleSlots: false, hasNewDraft: false) == .empty)
        #expect(SchedulesView.contentState(loadState: .loaded, isRefreshing: true,
                                           hasVisibleSlots: false, hasNewDraft: true) == .slots)
    }

    @Test("after a failed load the page shows the error, or the spinner while it tries again")
    func failedLoadWhileRetrying() {
        #expect(SchedulesView.contentState(loadState: .failed("no engine"), isRefreshing: true,
                                           hasVisibleSlots: false, hasNewDraft: false) == .loading)
        #expect(SchedulesView.contentState(loadState: .failed("no engine"), isRefreshing: false,
                                           hasVisibleSlots: false, hasNewDraft: false) == .loadFailed("no engine"))
    }

    @Test("a revisit shows the held schedule at once and starts nothing when the file is unchanged")
    func revisitWithUnchangedFile() async throws {
        let runner = HoldingScheduleRunner(stdouts: [morningJSON, movedJSON])
        let (service, _) = try makeService(runner)
        #expect(await service.reloadIfChangedOnDisk())          // the launch load
        #expect(shown(service, isRefreshing: true) == .slots)   // the page opens: list, no spinner

        #expect(await service.reloadIfChangedOnDisk() == false) // the page's own check
        #expect(await runner.calls == 1)
        #expect(service.slots.map(\.firesAtLocal) == ["08:00"])
    }

    @Test("the held schedule stays up while a refresh is in flight, then the new one replaces it")
    func heldListShownDuringRefresh() async throws {
        let runner = HoldingScheduleRunner(stdouts: [morningJSON, movedJSON], holdsAfterFirst: true)
        let (service, canonical) = try makeService(runner)
        try await service.loadAll()
        #expect(service.slots.map(\.firesAtLocal) == ["08:00"])

        // The schedule changes on disk while the page is closed; opening the
        // page starts a refresh, which the runner holds.
        try morningYAML.replacingOccurrences(of: "\"08:00\"", with: "\"09:15\"")
            .write(to: canonical, atomically: true, encoding: .utf8)
        let refresh = Task { await service.reloadIfChangedOnDisk() }
        var waited = 0
        while await runner.calls < 2, waited < 500 {
            try await Task.sleep(for: .milliseconds(10))
            waited += 1
        }
        #expect(await runner.calls == 2)

        // In flight: still loaded, still the held list, no spinner.
        #expect(service.loadState == .loaded)
        #expect(service.slots.map(\.firesAtLocal) == ["08:00"])
        #expect(shown(service, isRefreshing: true) == .slots)

        await runner.release()
        #expect(await refresh.value)
        #expect(service.slots.map(\.firesAtLocal) == ["09:15"])
        #expect(shown(service, isRefreshing: false) == .slots)
    }

    @Test("a schedule that never loaded is loaded when the page opens")
    func neverLoadedLoadsOnOpen() async throws {
        let runner = HoldingScheduleRunner(stdouts: [morningJSON])
        let (service, _) = try makeService(runner)
        #expect(shown(service, isRefreshing: true) == .loading)
        #expect(await service.reloadIfChangedOnDisk())
        #expect(service.loadState == .loaded)
        #expect(shown(service, isRefreshing: false) == .slots)
    }

    @Test("a load that failed is tried again when the page opens")
    func failedLoadRetriedOnOpen() async throws {
        let runner = HoldingScheduleRunner(stdouts: ["not json", morningJSON])
        let (service, _) = try makeService(runner)
        #expect(await service.reloadIfChangedOnDisk())
        guard case .failed = service.loadState else {
            Issue.record("expected a failed load, got \(service.loadState)"); return
        }
        #expect(await service.reloadIfChangedOnDisk())
        #expect(service.loadState == .loaded)
        #expect(service.slots.map(\.key) == ["morning-briefing"])
    }
}

// MARK: - Header and chips before the schedule is known

@Suite("Schedules — header before and after the first load")
@MainActor
struct SchedulesHeaderTextTests {
    @Test("before the first load the header counts nothing")
    func noCountsBeforeFirstLoad() {
        #expect(SchedulesHeader.subtitle(isLoaded: false, slotCount: 0, typeCount: 0, time: "10:00") == nil)
        // A failed reload leaves the old list in the service: still no counts.
        #expect(SchedulesHeader.subtitle(isLoaded: false, slotCount: 3, typeCount: 2, time: "10:00") == nil)
    }

    @Test("a loaded schedule with nothing in it says so in words, with no zero")
    func emptyScheduleSaysSo() throws {
        let text = try #require(SchedulesHeader.subtitle(isLoaded: true, slotCount: 0, typeCount: 0, time: "10:00"))
        #expect(text == "Nothing is scheduled yet.")
        #expect(!text.contains("0"))
    }

    @Test("a loaded schedule shows its counts")
    func loadedCounts() {
        #expect(SchedulesHeader.subtitle(isLoaded: true, slotCount: 3, typeCount: 2, time: "10:00")
                == "3 active · 2 types · now 10:00")
        #expect(SchedulesHeader.subtitle(isLoaded: true, slotCount: 1, typeCount: 1, time: "10:00")
                == "1 active · 1 type · now 10:00")
    }

    @Test("the filter chips wait for a loaded schedule with something in it")
    func chipsNeedALoadedSchedule() {
        #expect(!SchedulesView.showsFilterChips(loadState: .notLoaded, slotCount: 0))
        #expect(!SchedulesView.showsFilterChips(loadState: .failed("no engine"), slotCount: 3))
        #expect(!SchedulesView.showsFilterChips(loadState: .loaded, slotCount: 0))
        #expect(SchedulesView.showsFilterChips(loadState: .loaded, slotCount: 3))
    }
}
