import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Scout

/// The Questions page, hosted and read through its accessibility tree: what it shows of the fixture, and
/// which verb each button sends.
@MainActor
@Suite("Questions page", .serialized)
struct QuestionsViewTests {
    /// The ops the page asked for, in order.
    @MainActor
    final class Writes {
        var ops: [QuestionOp] = []
        var answer: Result<QuestionWrite, WriteProblem> = .success(QuestionWrite(change: nil, commitFailed: nil))
        /// Re-read before the result comes back, as `QuestionsWriter.run` does whatever the outcome.
        var rereads: QuestionsService?

        var write: QuestionsView.Write {
            { [self] op, _ in
                ops.append(op)
                if let rereads { await rereads.refresh() }
                return answer
            }
        }
    }

    private static let vault = URL(fileURLWithPath: "/tmp/questions-view-vault")
    /// Tuesday 15 December 2026, noon in Prague: the fixture's questions were asked on the 13th, and the
    /// snoozed one comes back tomorrow.
    private static let today = Date(timeIntervalSince1970: 1_797_332_400)

    private func service(_ result: ProcessResult) async -> QuestionsService {
        let service = QuestionsService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                                       runner: QuestionsStubRunner([result]), vault: Self.vault,
                                       fileEvents: NoopFS())
        await service.refresh()
        return service
    }

    private func fixtureService() async throws -> QuestionsService {
        await service(QuestionsTestData.ok(try QuestionsTestData.fixtureData()))
    }

    /// The page in an off-screen window; the caller closes it.
    private func host(_ service: QuestionsService, _ writes: Writes, undo: VaultUndoController? = nil,
                      answering: String? = nil, draft: String = "",
                      startingRoute: BriefingRoute? = nil) -> (NSWindow, NSView) {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Europe/Prague")!
        let page = QuestionsView(scoutDirectory: Self.vault, write: writes.write, startingRoute: startingRoute,
                                 now: { Self.today }, answering: answering, draft: draft)
            .environmentObject(service)
            .environmentObject(undo ?? VaultUndoController())
            .environment(\.calendar, calendar)
            .environment(\.locale, Locale(identifier: "en_US"))
        let host = NSHostingView(rootView: page)
        host.frame = CGRect(x: 0, y: 0, width: 1100, height: 1600)
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        return (window, host)
    }

    private func nodes(_ host: NSView, until done: ([AccessibilityTree.Node]) -> Bool) async -> [AccessibilityTree.Node] {
        var nodes: [AccessibilityTree.Node] = []
        for _ in 0..<20 {
            nodes = await AccessibilityTree.nodes(in: host)
            if done(nodes) { break }
            try? await Task.sleep(for: .milliseconds(100))
        }
        return nodes
    }

    private static let open = "q-8a9c4992a411"
    private static let snoozed = "q-03a5c0c22d59"
    private static let answered = "q-4d7303e57005"
    private static let fieldID = RowComposerBar.Style.answer.fieldID
    private static let sendID = RowComposerBar.Style.answer.sendID
    private static let returnKey = ("\r", UInt16(36))
    private static let escapeKey = ("\u{1b}", UInt16(53))

    private func dump(_ nodes: [AccessibilityTree.Node]) -> String {
        nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
    }

    /// The page in a key window, for tests that type: the caller closes it. The answer bar's field has the
    /// keys when this returns.
    private func keyWindow(_ service: QuestionsService, _ writes: Writes, answering: String,
                           draft: String = "") async throws -> NSWindow {
        let (window, _) = host(service, writes, answering: answering, draft: draft)
        window.makeKeyAndOrderFront(nil)
        for _ in 0..<40 where !(window.firstResponder is NSTextView) { try await Task.sleep(for: .milliseconds(100)) }
        try #require(window.firstResponder is NSTextView, "the answer field never took the keys")
        return window
    }

    @Test func theFixtureShowsItsThreeSections() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionsListModel.cardID(Self.answered)) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        for heading in ["OPEN", "SNOOZED", "ANSWERED, WAITING FOR THE NEXT RUN"] {
            #expect(read.shows(heading), "no \(heading):\n\(dump)")
        }
        for group in ["Knowledge gap", "Your decision", "From the digest"] {
            #expect(read.shows(group), "no \(group) group:\n\(dump)")
        }
        for id in [Self.open, Self.snoozed, Self.answered] {
            #expect(read.element(QuestionsListModel.cardID(id)) != nil, "no card for \(id):\n\(dump)")
        }
        #expect(read.shows("Who owns the renewal thread now: Priya or Sam?"))
        #expect(read.shows("asked by the 11:00 consolidation, 2 days ago"))
        // Links and tags read as text, never as markup.
        #expect(read.shows("Does the renewal for Priya still need a quote?"))
        #expect(read.shows("Renewal letter for #RENEW"))
        #expect(!read.shows("[[Priya]]"))
        #expect(!read.shows("[#RENEW]"))
        #expect(read.shows("by Fri"))
        #expect(read.shows("open for a week"))
        #expect(read.shows("about #RENEW"))
        #expect(read.shows("until tomorrow"))
        #expect(read.shows("SCOUT DECIDES"))
        #expect(read.shows("Priya, until the end of January."))
        #expect(read.element(QuestionsListModel.answerID(Self.open)) != nil)
        #expect(writes.ops.isEmpty)
    }

    /// One list surface per group: the rows are stacked with no gap between them, never a card each.
    @Test func theOpenQuestionsOfAGroupShareOneSurface() async throws {
        let (window, host) = host(try await fixtureService(), Writes())
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionsListModel.cardID(Self.answered)) != nil }
        let document = try QuestionsContractTests.fixture()
        let groups = QuestionsListModel.sections(document: document, kind: nil, space: nil)
            .first { $0.kind == .open }?.groups ?? []
        let group = try #require(groups.first { $0.questions.count >= 2 }, "the fixture has no group of two")
        let frames = try group.questions.map { try #require(read.element(QuestionsListModel.cardID($0.id))).frame }
        let sorted = frames.sorted { $0.minY < $1.minY }
        for (above, below) in zip(sorted, sorted.dropFirst()) {
            #expect(abs(above.maxY - below.minY) < 0.5, "a gap between two rows: \(above) \(below)")
            #expect(above.minX == below.minX && above.width == below.width)
        }
    }

    @Test func anOpenRowOffersItsFourQuickActionsNamedByTheQuestion() async throws {
        let (window, host) = host(try await fixtureService(), Writes())
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionsListModel.answerID(Self.open)) != nil }
        let question = "Who owns the renewal thread now: Priya or Sam?"
        let expected: [(QuestionsListModel.QuickAction, String)] = [
            (.snooze, "Ask me tomorrow"), (.decide, "Let Scout decide"), (.dismiss, "Don't ask again"), (.answer, "Answer"),
        ]
        var frames: [CGRect] = []
        for (action, title) in expected {
            let button = try #require(read.element(action.identifier(Self.open)), "no \(title):\n\(dump(read))")
            #expect(button.role == "AXButton")
            #expect(button.isEnabled)
            #expect(button.label == "\(title): \(question)")
            frames.append(button.frame)
        }
        // Left to right as "Scout is asking" has them: three icons in the action items' 28 x 26 box, then the
        // titled Answer chip.
        #expect(frames.map(\.minX) == frames.map(\.minX).sorted())
        #expect(frames.dropLast().allSatisfy { $0.size == QuickIconButton.box }, "\(frames)")
        #expect(try #require(frames.last).width > QuickIconButton.box.width, "\(frames)")
        // The old card's gold button is gone, and closed rows have no quick actions.
        #expect(!read.shows("Write an answer"))
        for id in [Self.snoozed, Self.answered] {
            #expect(read.element(QuestionsListModel.QuickAction.snooze.identifier(id)) == nil)
        }
    }

    @Test(arguments: [QuestionsListModel.QuickAction.snooze, .decide, .dismiss])
    func aQuickActionSendsItsOpForItsQuestion(_ action: QuestionsListModel.QuickAction) async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(action.identifier(Self.open)) != nil }
        try #require(await AccessibilityTree.press(action.identifier(Self.open), in: host))
        for _ in 0..<40 where writes.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        let expected: QuestionOp = switch action {
        case .snooze: .snooze(id: Self.open)
        case .decide: .decide(id: Self.open)
        default: .dismiss(id: Self.open)
        }
        #expect(writes.ops == [expected])
        // No bar, no page: the write is the whole action.
        let after = await nodes(host) { _ in true }
        #expect(after.element(Self.fieldID) == nil)
        #expect(after.element(QuestionPage.sendID) == nil)
    }

    @Test func aFailedQuickActionShowsTheProblem() async throws {
        let writes = Writes()
        writes.answer = .failure(WriteProblem(kind: .failed, title: "Couldn't snooze question",
                                              message: "The questions file is busy.", retryable: true))
        let undo = VaultUndoController()
        let (window, host) = host(try await fixtureService(), writes, undo: undo)
        defer { window.contentView = nil }
        let id = QuestionsListModel.QuickAction.snooze.identifier(Self.open)
        _ = await nodes(host) { $0.element(id) != nil }
        try #require(await AccessibilityTree.press(id, in: host))
        for _ in 0..<40 where undo.problem == nil { try await Task.sleep(for: .milliseconds(50)) }
        #expect(undo.problem?.title == "Couldn't snooze question")
    }

    @Test func answerOpensTheAnswerBarAndMovesNoRow() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        let shut = await nodes(host) { $0.element(QuestionsListModel.cardID(Self.answered)) != nil }
        try #require(await AccessibilityTree.press(QuestionsListModel.answerID(Self.open), in: host))
        let read = await nodes(host) { $0.element(Self.fieldID) != nil }
        #expect(read.element(QuestionsListModel.answerBarID(Self.open)) != nil, "\(dump(read))")
        // The comment bar's composer, saying Answer: nothing in it yet to send, and no Cancel.
        #expect(read.element(Self.sendID)?.label == "Answer")
        #expect(read.element(Self.sendID)?.isEnabled == false)
        #expect(!read.contains { $0.role == "AXButton" && $0.label == "Cancel" })
        #expect(read.element(QuestionsListModel.answerID(Self.open))?.value == "answer bar open")
        // It floats over the list: every row is where it was.
        let rows = shut.filter { $0.identifier.hasPrefix("question-card-") }
        #expect(rows.count >= 3)
        for row in rows {
            #expect(row.frame != .zero)
            #expect(read.element(row.identifier)?.frame == row.frame, "\(row.identifier) moved")
        }
        // Spanning its row, just under the row's quick actions.
        let bar = try #require(read.element(QuestionsListModel.answerBarID(Self.open)))
        let row = try #require(read.element(QuestionsListModel.cardID(Self.open)))
        #expect(abs(bar.frame.width - row.frame.width) < 1, "bar \(bar.frame), row \(row.frame)")
        // The same button closes it.
        try #require(await AccessibilityTree.press(QuestionsListModel.answerID(Self.open), in: host))
        let closed = await nodes(host) { $0.element(Self.fieldID) == nil }
        #expect(closed.element(Self.fieldID) == nil)
        #expect(writes.ops.isEmpty)
    }

    @Test func onlyOneAnswerBarIsOpenAtATime() async throws {
        let document = try QuestionsContractTests.fixture()
        let other = try #require(document.questions.first { $0.state == .open && $0.id != Self.open }).id
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes, answering: Self.open, draft: "Priya")
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionsListModel.answerBarID(Self.open)) != nil }
        try #require(await AccessibilityTree.press(QuestionsListModel.answerID(other), in: host))
        let after = await nodes(host) { $0.element(QuestionsListModel.answerBarID(other)) != nil }
        #expect(after.element(QuestionsListModel.answerBarID(other)) != nil, "\(dump(after))")
        #expect(after.element(QuestionsListModel.answerBarID(Self.open)) == nil)
        #expect(after.filter { $0.identifier == Self.fieldID }.count == 1)
        // A draft never moves to another question, and comes back with its own.
        #expect(after.element(Self.fieldID)?.value != "Priya")
        try #require(await AccessibilityTree.press(QuestionsListModel.answerID(Self.open), in: host))
        let back = await nodes(host) { $0.element(QuestionsListModel.answerBarID(Self.open)) != nil }
        #expect(back.element(Self.fieldID)?.value == "Priya", "\(dump(back))")
        #expect(writes.ops.isEmpty)
    }

    @Test func theAnswerButtonSendsTheTrimmedText() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes, answering: Self.open,
                                  draft: "  Priya took it over.  \n")
        defer { window.contentView = nil }
        let before = await nodes(host) { $0.element(Self.sendID) != nil }
        #expect(before.element(Self.sendID)?.isEnabled == true)
        try #require(await AccessibilityTree.press(Self.sendID, in: host))
        for _ in 0..<40 where writes.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        #expect(writes.ops == [.answer(id: Self.open, text: "Priya took it over.")])
        // A landed answer closes the bar and drops the draft.
        let after = await nodes(host) { $0.element(Self.fieldID) == nil }
        #expect(after.element(Self.fieldID) == nil)
        try #require(await AccessibilityTree.press(QuestionsListModel.answerID(Self.open), in: host))
        let again = await nodes(host) { $0.element(Self.fieldID) != nil }
        #expect(again.element(Self.sendID)?.isEnabled == false)
        #expect(!again.shows("Priya took it over."))
    }

    @Test func returnSendsTheTrimmedTextAndClosesTheBar() async throws {
        try await KeyWindowGate.run {
            let writes = Writes()
            let window = try await keyWindow(try await fixtureService(), writes, answering: Self.open)
            defer { window.close() }
            let host = try #require(window.contentView)
            // Nothing but spaces sends nothing.
            WindowEvents.type("   ", in: window)
            WindowEvents.press(Self.returnKey, in: window)
            try await Task.sleep(for: .milliseconds(200))
            #expect(writes.ops.isEmpty)
            WindowEvents.type("Sam, from January ", in: window)
            try await Task.sleep(for: .milliseconds(100))
            WindowEvents.press(Self.returnKey, in: window)
            for _ in 0..<40 where writes.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
            #expect(writes.ops == [.answer(id: Self.open, text: "Sam, from January")])
            let after = await nodes(host) { $0.element(Self.fieldID) == nil }
            #expect(after.element(Self.fieldID) == nil, "\(dump(after))")
        }
    }

    @Test func escapeClosesTheBarAndKeepsTheDraft() async throws {
        try await KeyWindowGate.run {
            let writes = Writes()
            let window = try await keyWindow(try await fixtureService(), writes, answering: Self.open)
            defer { window.close() }
            let host = try #require(window.contentView)
            WindowEvents.type("Priya, until", in: window)
            try await Task.sleep(for: .milliseconds(100))
            WindowEvents.press(Self.escapeKey, in: window)
            let closed = await nodes(host) { $0.element(Self.fieldID) == nil }
            #expect(closed.element(Self.fieldID) == nil, "\(dump(closed))")
            // Escape closed the bar, not the page, and wrote nothing.
            #expect(closed.element(QuestionsListModel.cardID(Self.open)) != nil)
            #expect(writes.ops.isEmpty)
            try #require(await AccessibilityTree.press(QuestionsListModel.answerID(Self.open), in: host))
            let again = await nodes(host) { $0.element(Self.fieldID) != nil }
            #expect(again.element(Self.fieldID)?.value == "Priya, until", "\(dump(again))")
        }
    }

    @Test func anAnswerToAQuestionThatIsGoneSaysSoInTheWindow() async throws {
        // The engine's exit 2: the re-read after it no longer lists the question, so its bar closes.
        var doc = try #require(try JSONSerialization.jsonObject(with: QuestionsTestData.fixtureData()) as? [String: Any])
        doc["questions"] = (doc["questions"] as? [[String: Any]])?.filter { $0["id"] as? String != Self.open }
        let without = try JSONSerialization.data(withJSONObject: doc)
        // The stub answers the first read with the fixture and every read after it with `without`.
        let service = QuestionsService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                                       runner: QuestionsStubRunner([QuestionsTestData.ok(try QuestionsTestData.fixtureData()),
                                                                    QuestionsTestData.ok(without)]),
                                       vault: Self.vault, fileEvents: NoopFS())
        await service.refresh()
        let writes = Writes()
        let gone = WriteProblem(kind: .notFound, title: "Couldn't answer question",
                                message: "That question is no longer there.", retryable: false)
        writes.answer = .failure(gone)
        let undo = VaultUndoController()
        let (window, host) = host(service, writes, undo: undo, answering: Self.open, draft: "Sam")
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(Self.sendID) != nil }
        writes.rereads = service
        try #require(await AccessibilityTree.press(Self.sendID, in: host))
        for _ in 0..<40 where undo.problem == nil { try await Task.sleep(for: .milliseconds(50)) }
        #expect(writes.ops == [.answer(id: Self.open, text: "Sam")])
        #expect(undo.problem?.kind == .notFound)
        #expect(undo.problem?.message == gone.message)
        let after = await nodes(host) { $0.element(Self.fieldID) == nil }
        #expect(after.element(Self.fieldID) == nil, "\(dump(after))")
    }

    @Test func aFailedAnswerShowsUnderTheFieldWhichKeepsItsTextAndTheKeys() async throws {
        try await KeyWindowGate.run {
            let writes = Writes()
            writes.answer = .failure(WriteProblem(kind: .failed, title: "Couldn't answer question",
                                                  message: "That question is no longer there.", retryable: true))
            let undo = VaultUndoController()
            let (window, host) = host(try await fixtureService(), writes, undo: undo, answering: Self.open, draft: "Sam")
            defer { window.close() }
            window.makeKeyAndOrderFront(nil)
            for _ in 0..<40 where !(window.firstResponder is NSTextView) { try await Task.sleep(for: .milliseconds(100)) }
            let shut = await nodes(host) { $0.element(Self.sendID) != nil }
            WindowEvents.press(Self.returnKey, in: window)
            let line = "Couldn't answer question. That question is no longer there."
            let after = await nodes(host) { $0.shows(line) }
            #expect(writes.ops == [.answer(id: Self.open, text: "Sam")])
            #expect(after.shows(line), "\(dump(after))")
            // Said once, in the bar: not in the window's toast as well.
            #expect(undo.problem == nil)
            #expect(after.element(Self.fieldID)?.value == "Sam")
            #expect(after.element(Self.sendID)?.isEnabled == true)
            // The line grows the bar, never the list.
            for row in shut.filter({ $0.identifier.hasPrefix("question-card-") }) {
                #expect(after.element(row.identifier)?.frame == row.frame, "\(row.identifier) moved")
            }
            // The field has the keys again: Return sends the same answer once more.
            for _ in 0..<20 where !(window.firstResponder is NSTextView) { try await Task.sleep(for: .milliseconds(100)) }
            #expect((window.firstResponder as? NSTextView)?.string == "Sam")
            writes.answer = .success(QuestionWrite(change: nil, commitFailed: nil))
            WindowEvents.press(Self.returnKey, in: window)
            for _ in 0..<40 where writes.ops.count < 2 { try await Task.sleep(for: .milliseconds(50)) }
            #expect(writes.ops == [.answer(id: Self.open, text: "Sam"), .answer(id: Self.open, text: "Sam")])
            let sent = await nodes(host) { $0.element(Self.fieldID) == nil }
            #expect(sent.element(Self.fieldID) == nil)
        }
    }

    @Test func aReReadWithoutTheQuestionClosesItsBarAndDropsTheDraft() async throws {
        // The second read no longer lists the question being answered: a run settled it.
        var json = try #require(JSONSerialization.jsonObject(with: QuestionsTestData.fixtureData()) as? [String: Any])
        let questions = try #require(json["questions"] as? [[String: Any]])
        json["questions"] = questions.filter { ($0["id"] as? String) != Self.open }
        let without = try JSONSerialization.data(withJSONObject: json)
        let service = QuestionsService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                                       runner: QuestionsStubRunner([QuestionsTestData.ok(try QuestionsTestData.fixtureData()),
                                                                    QuestionsTestData.ok(without),
                                                                    QuestionsTestData.ok(try QuestionsTestData.fixtureData())]),
                                       vault: Self.vault, fileEvents: NoopFS())
        await service.refresh()
        let writes = Writes()
        let (window, host) = host(service, writes, answering: Self.open, draft: "Priya")
        defer { window.contentView = nil }
        let before = await nodes(host) { $0.element(Self.fieldID) != nil }
        try #require(before.element(Self.fieldID)?.value == "Priya")
        await service.refresh()
        let after = await nodes(host) { $0.element(Self.fieldID) == nil }
        #expect(after.element(Self.fieldID) == nil, "\(dump(after))")
        #expect(after.element(QuestionsListModel.cardID(Self.open)) == nil)
        // When the question comes back (a run wrote the marker again), its bar stays shut and the old
        // draft is gone.
        await service.refresh()
        let back = await nodes(host) { $0.element(QuestionsListModel.answerID(Self.open)) != nil }
        #expect(back.element(QuestionsListModel.answerID(Self.open)) != nil)
        #expect(back.element(Self.fieldID) == nil)
        try #require(await AccessibilityTree.press(QuestionsListModel.answerID(Self.open), in: host))
        let reopened = await nodes(host) { $0.element(Self.fieldID) != nil }
        #expect(reopened.element(Self.fieldID) != nil)
        #expect(!reopened.contains { $0.value == "Priya" })
        #expect(writes.ops.isEmpty)
    }

    @Test func theRowsTextIsAButtonNamedByItsQuestion() async throws {
        let (window, host) = host(try await fixtureService(), Writes())
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.contains { $0.label == "Does the renewal for Priya still need a quote?" } }
        let body = read.first { $0.label == "Does the renewal for Priya still need a quote?" }
        #expect(body?.role == "AXButton", "\(read.map(\.description).joined(separator: "\n"))")
        #expect(body?.value.contains("Quote requested for Priya.") == true)
        #expect(body?.value.contains("about #RENEW") == true)
    }

    /// The body is a real button: its press (VoiceOver's, no pointer event) opens the question and writes
    /// nothing.
    @Test func pressingTheRowsTextOpensTheQuestion() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        let before = await nodes(host) { $0.element(QuestionsListModel.openID(Self.open)) != nil }
        let body = before.element(QuestionsListModel.openID(Self.open))
        #expect(body?.role == "AXButton")
        #expect(body?.isEnabled == true)
        #expect(body?.label == "Who owns the renewal thread now: Priya or Sam?")
        // The press opens the question, which takes this row off screen before the app answers the press: the
        // client is told it failed (kAXErrorFailure, seen on CI) though the action ran. What counts is the page.
        _ = await AccessibilityTree.press(QuestionsListModel.openID(Self.open), in: host)
        let read = await nodes(host) { $0.element(QuestionPage.snoozeID) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        for id in [QuestionPage.snoozeID, QuestionPage.decideID, QuestionPage.dismissID] {
            #expect(read.element(id) != nil, "no \(id):\n\(dump)")
        }
        #expect(writes.ops.isEmpty)
    }

    @Test func aMarkerScoutCouldNotReadIsCounted() async throws {
        // The fixture holds one malformed marker.
        let (window, host) = host(try await fixtureService(), Writes())
        defer { window.contentView = nil }
        let line = "1 question Scout wrote could not be read; the next run fixes it."
        let read = await nodes(host) { $0.shows(line) }
        #expect(read.shows(line), "\(read.map(\.description).joined(separator: "\n"))")
        // Never the marker's own text or its file: the line only says something is pending.
        #expect(!read.shows("[needs:unsure: who knows]"))
    }

    @Test func noLineWhenEveryMarkerReads() async throws {
        let (window, host) = host(await service(QuestionsTestData.ok(QuestionsTestData.empty)), Writes())
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.shows(QuestionsListModel.emptyOpen) }
        #expect(!read.contains { $0.label.contains("could not be read") || $0.value.contains("could not be read") })
    }

    @Test func undoOnAWaitingRowReopensIt() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionsListModel.undoID(Self.answered)) != nil }
        try #require(await AccessibilityTree.press(QuestionsListModel.undoID(Self.answered), in: host))
        for _ in 0..<40 where writes.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        #expect(writes.ops == [.reopen(id: Self.answered)])
    }

    @Test func askNowOnASnoozedRowReopensIt() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionsListModel.askNowID(Self.snoozed)) != nil }
        try #require(await AccessibilityTree.press(QuestionsListModel.askNowID(Self.snoozed), in: host))
        for _ in 0..<40 where writes.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        #expect(writes.ops == [.reopen(id: Self.snoozed)])
    }

    @Test func anOldEngineSaysANewerOneIsNeeded() async throws {
        let service = await service(QuestionsTestData.failed(2, "Usage: scoutctl [OPTIONS] COMMAND\nError: No such command 'questions'."))
        #expect(service.availability == .engineTooOld)
        let (window, host) = host(service, Writes())
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.shows(QuestionsListModel.engineTooOld) }
        #expect(read.shows(QuestionsListModel.engineTooOld), "\(read.map(\.description).joined(separator: "\n"))")
        #expect(!read.shows("OPEN"))
    }

    @Test func aFailedFirstReadSaysWhy() async throws {
        let service = await service(QuestionsTestData.failed(1, "Error: questions lock busy\n"))
        let (window, host) = host(service, Writes())
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.shows("Couldn't read the questions") }
        #expect(read.shows("Couldn't read the questions: questions lock busy"),
                "\(read.map(\.description).joined(separator: "\n"))")
    }

    @Test func nothingOpenSaysSo() async throws {
        let (window, host) = host(await service(QuestionsTestData.ok(QuestionsTestData.empty)), Writes())
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.shows(QuestionsListModel.emptyOpen) }
        #expect(read.shows(QuestionsListModel.emptyOpen))
    }

    // MARK: - The question's page

    @Test func aRowsTextOpensTheQuestionsPageUnderQuestions() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionsListModel.openID(Self.open)) != nil }
        // The press opens the question, which takes this row off screen before the app answers the press: the
        // client is told it failed (kAXErrorFailure, seen on CI) though the action ran. What counts is the page.
        _ = await AccessibilityTree.press(QuestionsListModel.openID(Self.open), in: host)
        let read = await nodes(host) { $0.element(QuestionPage.sendID) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        #expect(read.element(QuestionPage.sendID) != nil, "\(dump)")
        // The crumbs: Questions, a link back to the list, then the question.
        #expect(read.contains { $0.role == "AXButton" && $0.label == "Questions" }, "\(dump)")
        #expect(read.shows("Who owns the renewal thread now: Priya or Sam?"))
        // The list under the page is out of reach.
        #expect(read.element(QuestionsListModel.answerID(Self.open)) == nil)
        #expect(writes.ops.isEmpty)
    }

    @Test func anAnswerSentFromThePageGoesBackToTheList() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes, startingRoute: .question(Self.open))
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionPage.decideID) != nil }
        try #require(await AccessibilityTree.press(QuestionPage.decideID, in: host))
        for _ in 0..<40 where writes.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        #expect(writes.ops == [.decide(id: Self.open)])
        let after = await nodes(host) { $0.element(QuestionsListModel.answerID(Self.open)) != nil }
        #expect(after.element(QuestionPage.decideID) == nil)
        #expect(after.element(QuestionsListModel.answerID(Self.open)) != nil)
    }
}
