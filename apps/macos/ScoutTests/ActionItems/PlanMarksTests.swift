import Testing
import Foundation
@testable import Scout

@Suite("/scout-plan markers (estimate, block, actual)")
struct PlanMarksTests {
    /// Parse a minimal one-section document and return its tasks.
    private func parseTasks(_ taskLines: [String]) throws -> [ActionTask] {
        let text = (["# Action Items", "", "## 🟡 To Do", ""] + taskLines).joined(separator: "\n")
        let url = URL(fileURLWithPath: "/tmp/action-items-2026-09-30.md")
        let doc = try ActionItemsParser.parse(text: text, sourceURL: url, sourceBytes: text.utf8.count)
        return try #require(doc.sections.first { $0.kind == .todo }).tasks
    }

    private func parseTask(_ taskLines: [String]) throws -> ActionTask {
        try #require(try parseTasks(taskLines).first)
    }

    @Test func markersBecomeThePlanNotComments() throws {
        let task = try parseTask([
            "- [ ] [#PROJ1] **Draft the rollout note**",
            "  - estimate: 45m (raw: 30m, kind: deep)",
            "  - block: 2026-09-30 10:00-10:45 (event: abc123)",
            "  - actual: 1h (2026-09-30)",
        ])
        #expect(task.comments.isEmpty)
        #expect(task.details.isEmpty)
        #expect(task.plan.estimateMinutes == 45)
        #expect(task.plan.rawMinutes == 30)
        #expect(task.plan.kind == "deep")
        #expect(task.plan.block == PlannedBlock(date: "2026-09-30", start: "10:00", end: "10:45", eventID: "abc123"))
        #expect(task.plan.block?.minutes == 45)
        #expect(task.plan.actualMinutes == 60)
        #expect(task.plan.actualDate == "2026-09-30")
    }

    @Test func optionalTailsMayBeLeftOut() throws {
        let task = try parseTask([
            "- [ ] [#OPS2] **Review the runbook**",
            "  - estimate: 1h15m (kind: review)",
            "  - block: 2026-09-30 14:00-15:15",
            "  - actual: 30m",
        ])
        #expect(task.plan.estimateMinutes == 75)
        #expect(task.plan.rawMinutes == nil)
        #expect(task.plan.kind == "review")
        #expect(task.plan.block?.eventID == nil)
        #expect(task.plan.actualDate == nil)
    }

    @Test func thePlanSurvivesLaterSubLines() throws {
        // Every later sub-line rebuilds the task; the plan must be carried along.
        let task = try parseTask([
            "- [ ] [#PROJ1] **Draft the rollout note**",
            "  - estimate: 45m (raw: 30m, kind: deep)",
            "  - block: 2026-09-30 10:00-10:45 (event: abc123)",
            "  - snoozed-until: 2026-10-02",
            "  - Refs: [[people/alex]] · PROJ-1234",
            "  - State: doing",
            "  - alex: ping me when ready",
            "  > priya (2026-09-29 10:00): noted",
            "  //==<< inline note >>==//",
            "  - a plain note",
        ])
        #expect(task.plan.estimateMinutes == 45)
        #expect(task.plan.block?.start == "10:00")
        #expect(task.fields.state == .doing)
        #expect(task.comments.map(\.author) == ["alex", "priya", "user"])
    }

    @Test func unparseableValuesAndDuplicatesStayComments() throws {
        // The engine's rule: the first line per key whose value parses.
        let task = try parseTask([
            "- [ ] [#PROJ1] **Draft the rollout note**",
            "  - block: waiting on Priya",
            "  - estimate: 30m",
            "  - estimate: 1h",
            "  - actual: a while",
            "  - block: 2026-09-30 10:00-10:45",
        ])
        #expect(task.plan.estimateMinutes == 30)
        #expect(task.plan.block?.start == "10:00")
        #expect(task.plan.actualMinutes == nil)
        #expect(task.comments.map(\.author) == ["block", "estimate", "actual"])
    }

    @Test func aReversedBlockParsesAsInTheEngine() throws {
        let task = try parseTask([
            "- [ ] [#PROJ1] **Draft the rollout note**",
            "  - block: 2026-09-30 10:45-10:00",
        ])
        #expect(task.plan.block?.minutes == -45)
        #expect(task.comments.isEmpty)
    }

    @Test func markersEndAtABlankLine() throws {
        let task = try parseTask([
            "- [ ] [#PROJ1] **Draft the rollout note**",
            "  - estimate: 15m",
            "",
            "  - actual: 15m",
        ])
        #expect(task.plan.estimateMinutes == 15)
        #expect(task.plan.actualMinutes == nil)
        #expect(task.comments.map(\.author) == ["actual"])
    }

    @Test func aChildTasksMarkerIsTheChilds() throws {
        let tasks = try parseTasks([
            "- [ ] [#PROJ1] **Plan the demo**",
            "  - [ ] [#OPS2] **Book the room**",
            "    - estimate: 30m",
        ])
        #expect(tasks.map(\.plan.estimateMinutes) == [nil, 30])
        #expect(tasks.allSatisfy { $0.comments.isEmpty })
    }

    @Test(arguments: [
        ("15m", 15), ("45m", 45), ("1h", 60), ("1h15m", 75), ("1h 15m", 75), ("2H", 120),
    ])
    func durationsParse(text: String, minutes: Int) {
        #expect(TaskPlan.parseDuration(text) == minutes)
    }

    @Test(arguments: ["", "0m", "15", "1.5h", "soon", "m15"])
    func garbageDurationsDoNotParse(text: String) {
        #expect(TaskPlan.parseDuration(text) == nil)
    }

    @Test func durationsFormatCanonically() {
        #expect(TaskPlan.formatDuration(45) == "45m")
        #expect(TaskPlan.formatDuration(60) == "1h")
        #expect(TaskPlan.formatDuration(75) == "1h15m")
    }

    @Test func unknownKeysAreNotPlanMarkers() {
        #expect(TaskPlan.none.merging(key: "Source", value: "slack") == nil)
    }

    // MARK: - Comment index (scoutctl counts the markers, for every app version)

    @Test func theEngineIndexCountsTheMarkersAboveTheComment() throws {
        let task = try parseTask([
            "- [ ] [#PROJ1] **Draft the rollout note**",
            "  - alex: first",
            "  - estimate: 45m",
            "  - block: 2026-09-30 10:00-10:45",
            "  - priya: second",
        ])
        #expect(task.comments.map(\.engineIndex) == [1, 4])
        #expect(task.commentSelector(at: 1) == .index(1, shown: task.comments[0]))
        #expect(task.commentSelector(at: 2) == .index(4, shown: task.comments[1]))
    }

    // MARK: - Comments scoutctl can't address (#556)

    @Test func anInlineNoteHasNoSelectorAndDoesNotShiftTheOthers() throws {
        // The engine never lists `//==<< … >>==//`, so the comment after it is
        // the engine's first. Counting shown comments would send 2, which is
        // the next comment, or another task's line.
        let task = try parseTask([
            "- [ ] [#PROJ1] **Draft the rollout note**",
            "  //==<< check the numbers first >>==//",
            "  > scout (2026-09-30 09:00 AM): quoted",
            "  - alex: first",
            "  - priya: second",
        ])
        #expect(task.comments.map(\.text) == ["check the numbers first", "quoted", "first", "second"])
        #expect(task.comments.map(\.engineIndex) == [nil, nil, 1, 2])
        #expect(task.commentSelector(at: 1) == nil)
        #expect(task.commentSelector(at: 2) == nil)
        #expect(task.commentSelector(at: 3) == .index(1, shown: task.comments[2]))
        #expect(task.commentSelector(at: 4) == .index(2, shown: task.comments[3]))
        #expect(task.commentSelector(at: 5) == nil)
    }

    @Test func aCommentAfterABlankLineHasNoSelector() throws {
        let task = try parseTask([
            "- [ ] [#PROJ1] **Draft the rollout note**",
            "  - alex: before the gap",
            "",
            "  - alex: after the gap",
        ])
        #expect(task.comments.map(\.engineIndex) == [1, nil])
    }

    @Test func inAOneSpaceListEachTaskKeepsItsOwnIndex() throws {
        // The issue's shape: the next task line is indented too. The inline
        // note on the first task has no selector, so nothing the card sends
        // can reach the second task's marker or comment.
        let tasks = try parseTasks([
            " - [ ] [#PROJ1] **Draft the rollout note**",
            "   //==<< check the numbers first >>==//",
            " - [ ] [#OPS2] **Review the runbook**",
            "   - estimate: 45m",
            "   - sam: ready",
        ])
        #expect(tasks.count == 2)
        #expect(tasks[0].commentSelector(at: 1) == nil)
        #expect(tasks[1].plan.estimateMinutes == 45)
        #expect(tasks[1].commentSelector(at: 1) == .index(2, shown: tasks[1].comments[0]))
    }

    @Test func aChildTasksCommentHasNoSelector() throws {
        // The engine addresses top-level tasks. It skips the child's own
        // sub-bullets when it numbers the parent's comments.
        let tasks = try parseTasks([
            "- [ ] [#PROJ1] **Draft the rollout note**",
            "  - alex: on the parent",
            "  - [ ] [#KID1] **Collect the numbers**",
            "    - sam: on the child",
        ])
        #expect(tasks.map { $0.comments.map(\.engineIndex) } == [[1], [nil]])
    }

    @Test func editAndDeleteAreOfferedOnlyForAnAddressableComment() {
        let reachable = TaskComment(author: "alex", timestamp: "", text: "hi", engineIndex: 1)
        let inline = TaskComment(author: "user", timestamp: "", text: "hi")
        #expect(CommentListView.offersActions(reachable, canEdit: true, canDelete: true))
        #expect(!CommentListView.offersActions(inline, canEdit: true, canDelete: true))
        #expect(!CommentListView.offersActions(reachable, canEdit: false, canDelete: false))
    }

    @Test func aCommentWriteSendsTheEngineIndexWithoutAskingTheEngine() async throws {
        // set-estimate puts the markers right under the task line, so every
        // comment on a planned task is shifted.
        let lines = [
            "- [ ] [#PROJ1] **Draft the rollout note**",
            "  - estimate: 45m",
            "  - block: 2026-09-30 10:00-10:45",
            "  - actual: 1h",
            "  - alex: first",
        ]
        let task = try parseTask(lines)
        // The writer looks for the comment in the day file first.
        let today = Date()
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("plan-marks-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        try (["# Action items", "", "## 🔴 Urgent", ""] + lines).joined(separator: "\n").write(
            to: dir.appendingPathComponent("action-items-\(ActionItemsDay.stem(for: today)).md"),
            atomically: true, encoding: .utf8)
        let runner = RecordingRunner()
        let writer = ActionItemsWriter(
            scoutctl: URL(fileURLWithPath: "/usr/local/bin/scoutctl"),
            actionItemsDirectory: dir,
            scoutDirectory: dir,
            runner: runner,
            gitService: nil
        )
        let selector = try #require(task.commentSelector(at: 1))
        _ = try await writer.submit(
            .editComment(subject: "X", shortPrefix: "PROJ1", selector: selector, newText: "later"),
            displayedDate: today
        )
        let calls = await runner.calls
        #expect(calls.count == 1)
        let args = try #require(calls.first?.arguments)
        #expect(args.contains("edit-comment"))
        #expect(args.firstIndex(of: "--index").map { args[$0 + 1] } == "4")
    }

    // MARK: - Card

    @Test func chipLabelShowsTheDayOnlyWhenItIsNotToday() throws {
        var plan = TaskPlan()
        plan.block = PlannedBlock(date: "2026-09-30", start: "10:00", end: "10:45", eventID: nil)
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        let sameDay = try #require(f.date(from: "2026-09-30"))
        let dayBefore = try #require(f.date(from: "2026-09-29"))
        #expect(TaskStatusLabels.planChipLabel(plan, today: sameDay) == "10:00-10:45")
        plan.estimateMinutes = 45
        #expect(TaskStatusLabels.planChipLabel(plan, today: sameDay) == "10:00-10:45 · 45m")
        let other = try #require(TaskStatusLabels.planChipLabel(plan, today: dayBefore))
        #expect(other.hasSuffix(" 10:00-10:45 · 45m"))
        #expect(other.count > "10:00-10:45 · 45m".count)
    }

    @Test func chipLabelAddsTheActualAndHandlesAnEstimateAlone() throws {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = "yyyy-MM-dd"
        let day = try #require(f.date(from: "2026-09-30"))
        var plan = TaskPlan()
        #expect(TaskStatusLabels.planChipLabel(plan, today: day) == nil)
        plan.estimateMinutes = 45
        #expect(TaskStatusLabels.planChipLabel(plan, today: day) == "45m")
        plan.block = PlannedBlock(date: "2026-09-30", start: "10:00", end: "10:45", eventID: nil)
        plan.actualMinutes = 60
        #expect(TaskStatusLabels.planChipLabel(plan, today: day) == "10:00-10:45 · 45m · took 1h")
    }

    @Test func chipHelpSpellsOutThePlan() {
        var plan = TaskPlan()
        plan.estimateMinutes = 45
        plan.rawMinutes = 30
        plan.kind = "deep"
        #expect(TaskStatusLabels.planChipHelp(plan) == "Estimate 45m (raw 30m), deep")
        plan.block = PlannedBlock(date: "2026-09-30", start: "10:00", end: "10:45", eventID: "x")
        plan.actualMinutes = 60
        plan.actualDate = "2026-09-30"
        #expect(TaskStatusLabels.planChipHelp(plan)
                == "Planned 2026-09-30 10:00-10:45, estimate 45m (raw 30m), deep, took 1h on 2026-09-30")
    }

    // MARK: - Trailing status and the display profile

    private func plannedTask(done: Bool = false, snoozed: Bool = false) -> ActionTask {
        var plan = TaskPlan()
        plan.estimateMinutes = 45
        plan.block = PlannedBlock(date: "2026-09-30", start: "10:00", end: "10:45", eventID: nil)
        plan.actualMinutes = 60
        return ActionTask(
            id: UUID(), lineNumber: 4, done: done, subject: "Draft", plainSubject: "Draft", body: "",
            comments: [], deepLinks: [], details: [],
            snoozedUntil: snoozed ? Date(timeIntervalSince1970: 1_800_000_000) : nil,
            carriedInFrom: nil, plan: plan
        )
    }

    private var day: Date {
        get throws {
            let f = DateFormatter()
            f.locale = Locale(identifier: "en_US_POSIX")
            f.dateFormat = "yyyy-MM-dd"
            return try #require(f.date(from: "2026-09-30"))
        }
    }

    @Test func anOpenPlannedTaskShowsTheChipUnlessTheProfileHidesIt() throws {
        let task = plannedTask()
        #expect(TaskStatusLabels.trailingStatus(task, fields: .init(), today: try day) == .plan("10:00-10:45 · 45m · took 1h"))
        #expect(TaskStatusLabels.trailingStatus(task, fields: .init(plan: false), today: try day) == TaskStatusLabels.TrailingStatus.none)
    }

    @Test func aDoneTaskShowsTheActualTimeOnlyWithPlannedTimeOn() throws {
        let task = plannedTask(done: true)
        #expect(TaskStatusLabels.trailingStatus(task, fields: .init(), today: try day) == .done("Done · 1h"))
        #expect(TaskStatusLabels.trailingStatus(task, fields: .init(plan: false), today: try day) == .done("Done"))
    }

    @Test func aSnoozedTaskNeverShowsThePlanChip() throws {
        let task = plannedTask(snoozed: true)
        let until = try #require(task.snoozedUntil)
        #expect(TaskStatusLabels.trailingStatus(task, fields: .init(), today: try day) == .snoozed(until))
        // The profile hides the snooze date: the slot stays empty, no plan chip.
        #expect(TaskStatusLabels.trailingStatus(task, fields: .init(snooze: false), today: try day) == TaskStatusLabels.TrailingStatus.none)
    }
}
