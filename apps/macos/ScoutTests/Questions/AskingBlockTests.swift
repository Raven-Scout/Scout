import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Scout

/// "Scout is asking", the Daily Briefing's block of open questions (design D8): when it shows, which rows
/// and count it holds, and where it sits among the day's sections.
@Suite("Scout is asking: what the block holds")
struct AskingBlockModelTests {

    static func question(_ id: String, space: String? = "work", state: QuestionState = .open,
                         source: String = "marker", reason: String = "pick-one") -> Question {
        Question(id: id, source: source, kind: source == "digest" ? "unsorted" : "decision", reason: reason,
                 question: "Should Sam take \(id) for PROJ-1234?", file: "knowledge-base/projects/the-demo.md",
                 line: 4, heading: nil, passage: nil, space: space, about: nil, due: nil, askedAt: nil,
                 askedBy: nil, stale: false, state: state, snoozedUntil: nil, answer: nil)
    }

    static func document(_ questions: [Question]) -> QuestionsDocument {
        QuestionsDocument(
            schemaVersion: 1,
            kinds: [QuestionKind(key: "decision", label: "Your decision",
                                 reasons: [QuestionReason(key: "pick-one", label: "Your choice")])],
            counts: .init(open: questions.filter { $0.state == .open }.count, snoozed: 0, waiting: 0),
            questions: questions, malformed: [], reasked: [])
    }

    private static func content(_ document: QuestionsDocument?, availability: QuestionsAvailability = .ready,
                                showsToday: Bool = true, space: String? = nil,
                                searching: Bool = false) -> AskingBlockModel.Content? {
        AskingBlockModel.content(document: document, availability: availability, showsToday: showsToday,
                                 space: space, searching: searching)
    }

    @Test func hiddenWithNoOpenQuestion() {
        #expect(Self.content(Self.document([])) == nil)
        // Snoozed and answered questions are not open.
        #expect(Self.content(Self.document([Self.question("a", state: .snoozed), Self.question("b", state: .answered),
                                            Self.question("c", state: .deciding),
                                            Self.question("d", state: .dismissed)])) == nil)
        #expect(Self.content(nil) == nil)
    }

    @Test func hiddenOnAnEarlierDay() {
        let document = Self.document([Self.question("a")])
        #expect(Self.content(document) != nil)
        #expect(Self.content(document, showsToday: false) == nil)
    }

    @Test func hiddenOnAnOldEngine() {
        #expect(Self.content(nil, availability: .engineTooOld) == nil)
        // Nor while there is no engine or before the first read, whatever list is at hand.
        let document = Self.document([Self.question("a")])
        for availability in [QuestionsAvailability.engineTooOld, .engineUnavailable, .loading] {
            #expect(Self.content(document, availability: availability) == nil, "\(availability)")
        }
    }

    /// A re-read that fails (a busy lock) keeps the last good list, as the Questions page does.
    @Test func aFailedReReadKeepsTheQuestionsItHad() throws {
        let document = Self.document([Self.question("a"), Self.question("b")])
        let content = try #require(Self.content(document, availability: .failed("questions lock busy")))
        #expect(content.rows.map(\.id) == ["a", "b"])
        #expect(content.countLabel == "2 open")
        #expect(content == Self.content(document))
    }

    @Test func aFailedFirstReadHasNothingToShow() {
        #expect(Self.content(nil, availability: .failed("questions lock busy")) == nil)
        #expect(Self.content(nil, availability: .loading) == nil)
    }

    @Test func hiddenWhileTheListIsSearched() {
        #expect(Self.content(Self.document([Self.question("a")]), searching: true) == nil)
    }

    @Test func atMostFiveRowsInTheDocumentsOrderAndTheCountNamesEveryOpenOne() throws {
        let ids = ["q7", "q1", "q5", "q3", "q6", "q2", "q4"]
        var questions = ids.map { Self.question($0) }
        questions.insert(Self.question("snoozed", state: .snoozed), at: 1)
        let content = try #require(Self.content(Self.document(questions)))
        #expect(content.rows.map(\.id) == ["q7", "q1", "q5", "q3", "q6"])
        #expect(content.openCount == 7)
        #expect(content.countLabel == "7 open")
    }

    @Test func onlyTheBriefingsSpace() throws {
        let document = Self.document([
            Self.question("w1"), Self.question("p1", space: "personal"), Self.question("w2"),
            Self.question("digest", space: nil, source: "digest", reason: "digest"),
            Self.question("p2", space: "personal", state: .snoozed),
        ])
        let all = try #require(Self.content(document))
        #expect(all.rows.map(\.id) == ["w1", "p1", "w2", "digest"])
        #expect(all.countLabel == "4 open")
        let work = try #require(Self.content(document, space: "work"))
        #expect(work.rows.map(\.id) == ["w1", "w2"])
        #expect(work.countLabel == "2 open")
        let personal = try #require(Self.content(document, space: "personal"))
        #expect(personal.rows.map(\.id) == ["p1"])
        #expect(personal.countLabel == "1 open")
        // A space with no open question hides the block.
        #expect(Self.content(document, space: "side") == nil)
    }

    @Test func theFixtureGivesItsFiveOpenQuestions() throws {
        let document = try QuestionsContractTests.fixture()
        let content = try #require(Self.content(document))
        #expect(content.rows.map(\.id) == document.questions.filter { $0.state == .open }.map(\.id))
        #expect(content.countLabel == "5 open")
        #expect(try #require(Self.content(document, space: "work")).countLabel == "3 open")
    }

    @Test func aRowNamesItsReasonOrTheDigest() throws {
        let document = Self.document([])
        #expect(AskingBlockModel.reasonLine(for: Self.question("a"), in: document) == "Your choice")
        #expect(AskingBlockModel.reasonLine(for: Self.question("d", space: nil, source: "digest", reason: "digest"),
                                            in: document) == "From the digest")
    }

    // MARK: - Where it sits

    private static func section(_ kind: ActionSection.Kind, _ title: String) -> ActionSection {
        ActionSection(id: ActionItemsParser.stableID("asking|s|\(title)"), emoji: "", title: title, kind: kind,
                      tasks: [], bullets: ["1. Reply to Priya"], tables: [], subheads: [], collapsed: [],
                      bulletGroups: [])
    }

    @Test func theBlockFollowsTodaysFocus() {
        let focus = Self.section(.focus, "Today's Focus")
        let urgent = Self.section(.urgent, "Urgent")
        let todo = Self.section(.todo, "To Do")
        #expect(BriefingLayout.sectionBeforeAsking([focus, urgent, todo]) == focus.id)
        // Wherever the file puts the focus.
        #expect(BriefingLayout.sectionBeforeAsking([urgent, focus, todo]) == focus.id)
    }

    @Test func withoutTodaysFocusTheBlockLeadsTheSections() {
        #expect(BriefingLayout.sectionBeforeAsking([Self.section(.urgent, "Urgent"), Self.section(.todo, "To Do")]) == nil)
        #expect(BriefingLayout.sectionBeforeAsking([]) == nil)
    }
}

/// Reads `host`'s tree until `done` holds, for a few seconds.
@MainActor
private func askingNodes(_ host: NSView, tries: Int = 20,
                         until done: ([AccessibilityTree.Node]) -> Bool) async -> [AccessibilityTree.Node] {
    var nodes: [AccessibilityTree.Node] = []
    for _ in 0..<tries {
        nodes = await AccessibilityTree.nodes(in: host)
        if done(nodes) { break }
        try? await Task.sleep(for: .milliseconds(100))
    }
    return nodes
}

/// The block hosted and read through its accessibility tree: its rows, the Answer toggle, the one open
/// answer bar and which verb a send asks for. The host draws the bar as the Daily Briefing's list does
/// (`questionAnswerBar`).
@MainActor
@Suite("Scout is asking: the block", .serialized)
struct AskingBlockTests {
    @MainActor
    final class Calls {
        var ops: [QuestionOp] = []
        var opened: [String] = []
        var allQuestions = 0
        var answer: Result<QuestionWrite, WriteProblem> = .success(QuestionWrite(change: nil, commitFailed: nil))

        var write: QuestionsView.Write {
            { [self] op, _ in
                ops.append(op)
                return answer
            }
        }
    }

    private static let vault = URL(fileURLWithPath: "/tmp/asking-block-vault")
    /// Tuesday 15 December 2026, noon in Prague: the fixture's first question is due on Friday.
    private static let today = Date(timeIntervalSince1970: 1_797_332_400)

    private static let first = "q-6ca748e18769"
    private static let second = "q-8a9c4992a411"
    private static let personal = "q-eb0173b57335"
    private static let fieldID = RowComposerBar.Style.answer.fieldID
    private static let sendID = RowComposerBar.Style.answer.sendID

    private func service(_ results: [ProcessResult]) async -> QuestionsService {
        let service = QuestionsService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                                       runner: QuestionsStubRunner(results), vault: Self.vault, fileEvents: NoopFS())
        await service.refresh()
        return service
    }

    private func fixtureService() async throws -> QuestionsService {
        await service([QuestionsTestData.ok(try QuestionsTestData.fixtureData())])
    }

    private func host(_ service: QuestionsService, _ calls: Calls, undo: VaultUndoController? = nil,
                      showsToday: Bool = true, space: String? = nil, answering: String? = nil,
                      draft: String = "") -> (NSWindow, NSView) {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Europe/Prague")!
        let block = AskingBlock(service: service, showsToday: showsToday, space: space, searching: false,
                                write: calls.write, today: Self.today,
                                open: { calls.opened.append($0) }, allQuestions: { calls.allQuestions += 1 },
                                answering: answering, draft: draft)
            .environmentObject(undo ?? VaultUndoController())
            .environment(\.calendar, calendar)
            .environment(\.locale, Locale(identifier: "en_US"))
            .frame(maxHeight: .infinity, alignment: .top)
            .questionAnswerBar()
        let host = NSHostingView(rootView: block)
        host.frame = CGRect(x: 0, y: 0, width: 720, height: 900)
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        return (window, host)
    }

    private func nodes(_ host: NSView, until done: ([AccessibilityTree.Node]) -> Bool) async -> [AccessibilityTree.Node] {
        await askingNodes(host, until: done)
    }

    @Test func theBlockShowsItsHeaderAndTheOpenQuestions() async throws {
        let calls = Calls()
        let (window, host) = host(try await fixtureService(), calls)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(AskingBlockModel.answerID(Self.personal)) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        #expect(read.element(AskingBlockModel.blockID) != nil, "\(dump)")
        #expect(read.contains { $0.label == "Scout is asking" }, "\(dump)")
        #expect(read.shows("5 open"), "\(dump)")
        #expect(read.element(AskingBlockModel.allQuestionsID)?.label == "All questions ›", "\(dump)")
        #expect(read.contains { $0.label == "Should Scout reply to PROJ-1234 before the audit on Friday?" }, "\(dump)")
        // Links read as text, never as markup.
        #expect(read.contains { $0.label == "Does the renewal for Priya still need a quote?" }, "\(dump)")
        #expect(!read.shows("[[Priya]]"))
        // The row's short meta line: the reason and the due label.
        let row = read.element(AskingBlockModel.openID(Self.first))
        #expect(row?.role == "AXButton", "\(dump)")
        #expect(row?.value.contains("Needs your go-ahead") == true, "\(dump)")
        #expect(row?.value.contains("by Fri") == true, "\(dump)")
        // The snoozed and answered questions are not here.
        #expect(!read.shows("Which vendor did Sam pick for the renewal workshop?"))
        #expect(read.element(Self.fieldID) == nil)
        #expect(calls.ops.isEmpty)
    }

    @Test func nothingIsDrawnOnAnEarlierDay() async throws {
        let (window, host) = host(try await fixtureService(), Calls(), showsToday: false)
        defer { window.contentView = nil }
        let read = await nodes(host) { _ in true }
        #expect(read.element(AskingBlockModel.blockID) == nil)
        #expect(!read.shows("Scout is asking"))
    }

    @Test func nothingIsDrawnOnAnOldEngine() async throws {
        let service = await service([QuestionsTestData.failed(2, "Usage: scoutctl [OPTIONS] COMMAND\nError: No such command 'questions'.")])
        #expect(service.availability == .engineTooOld)
        let (window, host) = host(service, Calls())
        defer { window.contentView = nil }
        let read = await nodes(host) { _ in true }
        #expect(read.element(AskingBlockModel.blockID) == nil)
        #expect(!read.shows("Scout is asking"))
        #expect(!read.shows(QuestionsListModel.engineTooOld))
    }

    @Test func theSpaceFilterNarrowsRowsAndCount() async throws {
        let (window, host) = host(try await fixtureService(), Calls(), space: "personal")
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(AskingBlockModel.answerID(Self.personal)) != nil }
        #expect(read.shows("1 open"), "\(read.map(\.description).joined(separator: "\n"))")
        #expect(read.element(AskingBlockModel.answerID(Self.first)) == nil)
    }

    @Test func answerTogglesTheAnswerBarAndMovesNothing() async throws {
        let calls = Calls()
        let (window, host) = host(try await fixtureService(), calls)
        defer { window.contentView = nil }
        let shut = await nodes(host) { $0.element(AskingBlockModel.answerID(Self.first)) != nil }
        try #require(await AccessibilityTree.press(AskingBlockModel.answerID(Self.first), in: host))
        let open = await nodes(host) { $0.element(Self.fieldID) != nil }
        #expect(open.element(AskingBlockModel.barID(Self.first)) != nil, "\(open.map(\.description).joined(separator: "\n"))")
        // The comment bar's composer, saying Answer: one field, one button, no Cancel.
        #expect(open.element(Self.sendID)?.label == "Answer")
        #expect(open.element(Self.sendID)?.isEnabled == false)
        #expect(!open.contains { $0.role == "AXButton" && $0.label == "Cancel" })
        // It floats: the block and every row in it are where they were.
        let ids = [AskingBlockModel.blockID] + [Self.first, Self.second, Self.personal].map(AskingBlockModel.openID)
        for id in ids {
            let before = try #require(shut.element(id)).frame
            #expect(before != .zero)
            #expect(open.element(id)?.frame == before, "\(id) moved")
        }
        // The open row's button reads as on, the others as off.
        #expect(open.element(AskingBlockModel.answerID(Self.first))?.value == "answer bar open")
        #expect(open.element(AskingBlockModel.answerID(Self.second))?.value == "")
        // The same button closes it again.
        try #require(await AccessibilityTree.press(AskingBlockModel.answerID(Self.first), in: host))
        let closed = await nodes(host) { $0.element(Self.fieldID) == nil }
        #expect(closed.element(Self.fieldID) == nil)
        #expect(closed.element(AskingBlockModel.barID(Self.first)) == nil)
        #expect(calls.ops.isEmpty)
    }

    @Test func onlyOneBoxIsOpenAtATime() async throws {
        let calls = Calls()
        let (window, host) = host(try await fixtureService(), calls, answering: Self.first, draft: "Yes, before Friday")
        defer { window.contentView = nil }
        let before = await nodes(host) { $0.element(AskingBlockModel.barID(Self.first)) != nil }
        try #require(before.element(AskingBlockModel.barID(Self.first)) != nil)
        try #require(await AccessibilityTree.press(AskingBlockModel.answerID(Self.second), in: host))
        let after = await nodes(host) { $0.element(AskingBlockModel.barID(Self.second)) != nil }
        let dump = after.map(\.description).joined(separator: "\n")
        #expect(after.element(AskingBlockModel.barID(Self.second)) != nil, "\(dump)")
        #expect(after.element(AskingBlockModel.barID(Self.first)) == nil, "\(dump)")
        #expect(after.filter { $0.identifier == Self.fieldID }.count == 1, "\(dump)")
        // The other question's box starts empty: a draft never moves to another question.
        #expect(!after.contains { $0.value == "Yes, before Friday" }, "\(dump)")
        #expect(after.element(Self.sendID)?.isEnabled == false)
        #expect(calls.ops.isEmpty)
    }

    @Test func eachQuickActionSendsItsWriteForItsRow() async throws {
        let cases: [(QuestionsListModel.QuickAction, String, QuestionOp)] = [
            (.snooze, Self.first, .snooze(id: Self.first)),
            (.decide, Self.second, .decide(id: Self.second)),
            (.dismiss, Self.personal, .dismiss(id: Self.personal)),
        ]
        for (action, id, op) in cases {
            let calls = Calls()
            let (window, host) = host(try await fixtureService(), calls)
            defer { window.contentView = nil }
            let read = await nodes(host) { $0.element(AskingBlockModel.actionID(action, id)) != nil }
            // VoiceOver hears which question the button acts on.
            #expect(read.element(AskingBlockModel.actionID(action, id))?.label.hasPrefix("\(action.title): ") == true)
            try #require(await AccessibilityTree.press(AskingBlockModel.actionID(action, id), in: host))
            for _ in 0..<40 where calls.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
            #expect(calls.ops == [op])
        }
    }

    @Test func sendAnswersTheQuestionWithTheTrimmedText() async throws {
        let calls = Calls()
        let (window, host) = host(try await fixtureService(), calls, answering: Self.first,
                                  draft: "  Yes, before Friday.  ")
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(Self.sendID) != nil }
        try #require(await AccessibilityTree.press(Self.sendID, in: host))
        for _ in 0..<40 where calls.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        #expect(calls.ops == [.answer(id: Self.first, text: "Yes, before Friday.")])
        let after = await nodes(host) { $0.element(Self.fieldID) == nil }
        #expect(after.element(Self.fieldID) == nil)
    }

    @Test func aFailedAnswerKeepsTheBarAndShowsTheProblemUnderItsField() async throws {
        let calls = Calls()
        // An ordinary failure: the question is still open, so the bar stays and says it. (A question that is gone
        // closes its bar on the re-read, so its failure goes to the window instead: QuestionsViewTests.)
        calls.answer = .failure(WriteProblem(kind: .failed, title: "Couldn't answer question",
                                             message: "That question is no longer there.", retryable: true))
        let undo = VaultUndoController()
        let (window, host) = host(try await fixtureService(), calls, undo: undo, answering: Self.first, draft: "Sam")
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(Self.sendID) != nil }
        try #require(await AccessibilityTree.press(Self.sendID, in: host))
        let line = "Couldn't answer question. That question is no longer there."
        let after = await nodes(host) { $0.shows(line) }
        #expect(calls.ops == [.answer(id: Self.first, text: "Sam")])
        #expect(after.shows(line), "\(after.map(\.description).joined(separator: "\n"))")
        // Said once, in the bar: not in the window's toast as well.
        #expect(undo.problem == nil)
        #expect(after.element(AskingBlockModel.barID(Self.first)) != nil)
        #expect(after.element(Self.fieldID)?.value == "Sam")
        #expect(after.element(Self.sendID)?.isEnabled == true)
    }

    @Test func aDraftIsKeptForItsOwnQuestionWhenTheBarCloses() async throws {
        let calls = Calls()
        let (window, host) = host(try await fixtureService(), calls, answering: Self.first, draft: "Yes, before Friday")
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(Self.fieldID) != nil }
        // Closed by its own chip, then another question's bar, then back.
        try #require(await AccessibilityTree.press(AskingBlockModel.answerID(Self.first), in: host))
        let closed = await nodes(host) { $0.element(Self.fieldID) == nil }
        #expect(closed.element(Self.fieldID) == nil)
        try #require(await AccessibilityTree.press(AskingBlockModel.answerID(Self.second), in: host))
        let other = await nodes(host) { $0.element(AskingBlockModel.barID(Self.second)) != nil }
        #expect(other.element(Self.fieldID)?.value != "Yes, before Friday")
        try #require(await AccessibilityTree.press(AskingBlockModel.answerID(Self.first), in: host))
        let back = await nodes(host) { $0.element(AskingBlockModel.barID(Self.first)) != nil }
        #expect(back.element(Self.fieldID)?.value == "Yes, before Friday",
                "\(back.map(\.description).joined(separator: "\n"))")
        #expect(calls.ops.isEmpty)
    }

    @Test func aReReadWithoutTheQuestionClosesItsBoxAndDropsTheDraft() async throws {
        var json = try #require(JSONSerialization.jsonObject(with: QuestionsTestData.fixtureData()) as? [String: Any])
        let questions = try #require(json["questions"] as? [[String: Any]])
        json["questions"] = questions.filter { ($0["id"] as? String) != Self.first }
        let without = try JSONSerialization.data(withJSONObject: json)
        let service = await service([QuestionsTestData.ok(try QuestionsTestData.fixtureData()),
                                     QuestionsTestData.ok(without),
                                     QuestionsTestData.ok(try QuestionsTestData.fixtureData())])
        let calls = Calls()
        let (window, host) = host(service, calls, answering: Self.first, draft: "Priya")
        defer { window.contentView = nil }
        let before = await nodes(host) { $0.element(Self.fieldID) != nil }
        try #require(before.element(AskingBlockModel.barID(Self.first)) != nil)
        await service.refresh()
        let after = await nodes(host) { $0.element(Self.fieldID) == nil }
        #expect(after.element(Self.fieldID) == nil, "\(after.map(\.description).joined(separator: "\n"))")
        #expect(after.element(AskingBlockModel.answerID(Self.first)) == nil)
        #expect(after.shows("4 open"))
        // When a run writes the marker again, the box stays shut and the old draft is gone.
        await service.refresh()
        let back = await nodes(host) { $0.element(AskingBlockModel.answerID(Self.first)) != nil }
        #expect(back.element(AskingBlockModel.answerID(Self.first)) != nil)
        #expect(back.element(Self.fieldID) == nil)
        try #require(await AccessibilityTree.press(AskingBlockModel.answerID(Self.first), in: host))
        let reopened = await nodes(host) { $0.element(Self.fieldID) != nil }
        #expect(!reopened.contains { $0.value == "Priya" })
        #expect(calls.ops.isEmpty)
    }

    @Test func aFailedReReadKeepsTheBlockAndTheOpenBox() async throws {
        let service = await service([QuestionsTestData.ok(try QuestionsTestData.fixtureData()),
                                     QuestionsTestData.failed(1, "Error: questions lock busy\n")])
        let calls = Calls()
        let (window, host) = host(service, calls, answering: Self.first, draft: "Priya")
        defer { window.contentView = nil }
        let before = await nodes(host) { $0.element(Self.fieldID) != nil }
        try #require(before.element(AskingBlockModel.barID(Self.first)) != nil)
        await service.refresh()
        #expect(service.availability == .failed("Error: questions lock busy"))
        try await Task.sleep(for: .milliseconds(300))
        let after = await nodes(host) { _ in true }
        let dump = after.map(\.description).joined(separator: "\n")
        #expect(after.element(AskingBlockModel.blockID) != nil, "\(dump)")
        #expect(after.shows("5 open"), "\(dump)")
        #expect(after.element(AskingBlockModel.barID(Self.first)) != nil, "\(dump)")
        #expect(after.contains { $0.value == "Priya" }, "\(dump)")
        #expect(calls.ops.isEmpty)
    }

    @Test func allQuestionsAndARowsTextCallOut() async throws {
        let calls = Calls()
        let (window, host) = host(try await fixtureService(), calls)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(AskingBlockModel.allQuestionsID) != nil }
        try #require(await AccessibilityTree.press(AskingBlockModel.allQuestionsID, in: host))
        try #require(await AccessibilityTree.press(AskingBlockModel.openID(Self.second), in: host))
        for _ in 0..<40 where calls.opened.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        #expect(calls.allQuestions == 1)
        #expect(calls.opened == [Self.second])
        #expect(calls.ops.isEmpty)
    }
}

/// The block on the Daily Briefing itself: under Today's focus, and its two ways out of the list.
@MainActor
@Suite("Scout is asking: on the Daily Briefing", .serialized)
struct AskingBlockBriefingTests {
    @MainActor
    final class Pages {
        var opened: [SidebarItem] = []
    }

    static let day = """
        # Action Items, Tuesday December 15, 2026

        ## 🎯 Today's Focus
        1. Reply to Priya about PROJ-1234

        ## 🔴 Urgent
        - [ ] [#RENEW] Countersign the renewal for Sam

        ## 🟡 To Do
        - [ ] [#XI7391] Review the tracing job for Alex

        """

    /// The Daily Briefing over a temp vault whose questions are the fixture's (or `questions`), on `shown`
    /// (today when nil). The caller empties the window and tears the vault down.
    func briefing(_ vault: SmokeVault, pages: Pages, shown: Date? = nil,
                          questions: ProcessResult? = nil) async throws -> (NSWindow, NSView) {
        let today = ActionItemsDay.today()
        let day = shown ?? today
        try Self.day.write(to: vault.state.actionItemsDirectory
            .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: day)).md"),
                           atomically: true, encoding: .utf8)
        await vault.state.actionItemsDocumentService.load(date: day)
        let result = try questions ?? QuestionsTestData.ok(try QuestionsTestData.fixtureData())
        let service = QuestionsService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                                       runner: QuestionsStubRunner([result]), vault: vault.root, fileEvents: NoopFS())
        await service.refresh()
        let writer = QuestionsWriter(scoutctl: { nil }, argumentsPrefix: [], vault: vault.root,
                                     runner: QuestionsStubRunner([QuestionsTestData.failed(1, "Error: no engine")]),
                                     git: nil, service: service, undo: vault.state.vaultUndo)
        let host = NSHostingView(rootView:
            ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                            actionItemsDirectory: vault.state.actionItemsDirectory,
                            startingOn: day, openPage: { pages.opened.append($0) })
                .environmentObject(vault.state.actionItemsDocumentService)
                .environmentObject(vault.state.actionItemsWriterBox)
                .environmentObject(vault.state.actionItemsEnvState)
                .environmentObject(vault.state.displayProfileService)
                .environmentObject(vault.state.vaultUndo)
                .environmentObject(vault.state.knowledgeBaseService)
                .environment(\.questionsService, service)
                .environment(\.questionsWriter, writer)
                .environment(\.locale, Locale(identifier: "en_US")))
        host.frame = CGRect(x: 0, y: 0, width: 1280, height: 1400)
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        return (window, host)
    }

    @Test func theBlockSitsBetweenTodaysFocusAndTheNextSection() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let (window, host) = try await briefing(vault, pages: Pages())
        defer { window.contentView = nil }
        let read = await askingNodes(host, tries: 40) { $0.element(AskingBlockModel.blockID) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        let block = try #require(read.element(AskingBlockModel.blockID), "no block:\n\(dump)")
        let focus = try #require(read.first { [$0.label, $0.value].contains { $0.contains("Reply to Priya about PROJ-1234") } }, "\(dump)")
        let urgent = try #require(read.first { [$0.label, $0.value].contains { $0.contains("Countersign the renewal for Sam") } }, "\(dump)")
        // Screen coordinates, of one read: the block's frame lies between the focus line and the first row
        // of the next section, whichever way the y axis runs.
        let above = focus.frame.midY, below = urgent.frame.midY
        #expect(min(above, below) < block.frame.minY && block.frame.maxY < max(above, below),
                "focus \(focus.frame), block \(block.frame), urgent \(urgent.frame)")
        #expect(read.shows("5 open"), "\(dump)")
    }

    /// The answer bar floats over the day's list, as an action item's comment bar does: it is drawn by the
    /// list, outside the block, and the rows under the block stay where they are.
    @Test func answerOpensTheAnswerBarOverTheListAndMovesNothing() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let (window, host) = try await briefing(vault, pages: Pages())
        defer { window.contentView = nil }
        let id = "q-8a9c4992a411"
        let fieldID = RowComposerBar.Style.answer.fieldID
        let shut = await askingNodes(host, tries: 40) { $0.element(AskingBlockModel.answerID(id)) != nil }
        func frames(_ nodes: [AccessibilityTree.Node]) throws -> [CGRect] {
            let block = try #require(nodes.element(AskingBlockModel.blockID))
            let urgent = try #require(nodes.first { [$0.label, $0.value].contains { $0.contains("Countersign the renewal for Sam") } })
            return [block.frame, urgent.frame]
        }
        let before = try frames(shut)
        try #require(await AccessibilityTree.press(AskingBlockModel.answerID(id), in: host))
        let open = await askingNodes(host, tries: 40) { $0.element(fieldID) != nil }
        let dump = open.map(\.description).joined(separator: "\n")
        let bar = try #require(open.element(AskingBlockModel.barID(id)), "no answer bar:\n\(dump)")
        #expect(open.element(RowComposerBar.Style.answer.sendID)?.label == "Answer", "\(dump)")
        #expect(try frames(open) == before)
        // Under its row's Answer chip, and as wide as the row.
        let chip = try #require(open.element(AskingBlockModel.answerID(id)))
        let row = try #require(open.element(AskingBlockModel.openID(id)))
        #expect(bar.frame.width > row.frame.width, "bar \(bar.frame), row text \(row.frame)")
        #expect(abs(bar.frame.midY - chip.frame.midY) < 80, "bar \(bar.frame), chip \(chip.frame)")
        // The same chip closes it.
        try #require(await AccessibilityTree.press(AskingBlockModel.answerID(id), in: host))
        let closed = await askingNodes(host, tries: 40) { $0.element(fieldID) == nil }
        #expect(closed.element(fieldID) == nil)
        #expect(try frames(closed) == before)
    }

    @Test func anEarlierDayHasNoBlock() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let yesterday = try #require(Calendar.current.date(byAdding: .day, value: -1, to: ActionItemsDay.today()))
        let (window, host) = try await briefing(vault, pages: Pages(), shown: yesterday)
        defer { window.contentView = nil }
        let read = await askingNodes(host, tries: 40) { $0.shows("Countersign the renewal for Sam") }
        #expect(read.shows("Countersign the renewal for Sam"))
        #expect(read.element(AskingBlockModel.blockID) == nil)
    }

    @Test func anOldEngineHasNoBlock() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let (window, host) = try await briefing(vault, pages: Pages(), questions: QuestionsTestData.failed(
            2, "Usage: scoutctl [OPTIONS] COMMAND\nError: No such command 'questions'."))
        defer { window.contentView = nil }
        let read = await askingNodes(host, tries: 40) { $0.shows("Countersign the renewal for Sam") }
        #expect(read.shows("Countersign the renewal for Sam"))
        #expect(read.element(AskingBlockModel.blockID) == nil)
    }

    @Test func allQuestionsSelectsTheQuestionsPage() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let pages = Pages()
        let (window, host) = try await briefing(vault, pages: pages)
        defer { window.contentView = nil }
        _ = await askingNodes(host, tries: 40) { $0.element(AskingBlockModel.allQuestionsID) != nil }
        try #require(await AccessibilityTree.press(AskingBlockModel.allQuestionsID, in: host))
        for _ in 0..<40 where pages.opened.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        #expect(pages.opened == [.questions])
    }

    @Test func aRowsTextOpensTheQuestionUnderScoutIsAsking() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let (window, host) = try await briefing(vault, pages: Pages())
        defer { window.contentView = nil }
        let id = "q-8a9c4992a411"
        _ = await askingNodes(host, tries: 40) { $0.element(AskingBlockModel.openID(id)) != nil }
        // The press opens the question, which takes this row off screen before the app answers the press: the
        // client is told it failed (kAXErrorFailure, seen on CI) though the action ran. What counts is the page.
        _ = await AccessibilityTree.press(AskingBlockModel.openID(id), in: host)
        let read = await askingNodes(host, tries: 40) { $0.element(QuestionPage.sendID) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        #expect(read.element(QuestionPage.sendID) != nil, "\(dump)")
        // The crumbs: Daily Briefing › Scout is asking › the question.
        #expect(read.contains { $0.role == "AXButton" && $0.label == "Daily Briefing" }, "\(dump)")
        #expect(read.contains { $0.role == "AXStaticText" && $0.value == BriefingBreadcrumb.askingBlock }, "\(dump)")
        #expect(read.shows("Who owns the renewal thread now: Priya or Sam?"), "\(dump)")
        // The list under the page is out of reach.
        #expect(read.element(AskingBlockModel.answerID(id)) == nil, "\(dump)")
    }
}
