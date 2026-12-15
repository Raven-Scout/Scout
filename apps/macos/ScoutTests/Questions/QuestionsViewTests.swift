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

        var write: QuestionsView.Write {
            { [self] op, _ in
                ops.append(op)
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
    private func host(_ service: QuestionsService, _ writes: Writes, answering: String? = nil,
                      draft: String = "", startingRoute: BriefingRoute? = nil) -> (NSWindow, NSView) {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Europe/Prague")!
        let page = QuestionsView(scoutDirectory: Self.vault, write: writes.write, startingRoute: startingRoute,
                                 now: { Self.today }, answering: answering, draft: draft)
            .environmentObject(service)
            .environmentObject(VaultUndoController())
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

    @Test func writeAnAnswerOpensTheBox() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionsListModel.answerID(Self.open)) != nil }
        try #require(await AccessibilityTree.press(QuestionsListModel.answerID(Self.open), in: host))
        let read = await nodes(host) { $0.element(AnswerBox.fieldID) != nil }
        #expect(read.element(AnswerBox.fieldID) != nil, "\(read.map(\.description).joined(separator: "\n"))")
        // The button gives way to the box, and nothing is in it yet to send.
        #expect(read.element(QuestionsListModel.answerID(Self.open)) == nil)
        #expect(read.element(AnswerBox.sendID)?.isEnabled == false)
        #expect(writes.ops.isEmpty)
    }

    @Test func sendAnswersWithTheTrimmedText() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes, answering: Self.open,
                                  draft: "  Priya took it over.  \n")
        defer { window.contentView = nil }
        let before = await nodes(host) { $0.element(AnswerBox.sendID) != nil }
        #expect(before.element(AnswerBox.sendID)?.isEnabled == true)
        try #require(await AccessibilityTree.press(AnswerBox.sendID, in: host))
        for _ in 0..<40 where writes.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        #expect(writes.ops == [.answer(id: Self.open, text: "Priya took it over.")])
        // A landed answer closes the box.
        let after = await nodes(host) { $0.element(AnswerBox.fieldID) == nil }
        #expect(after.element(AnswerBox.fieldID) == nil)
    }

    @Test func aFailedAnswerKeepsTheBoxAndShowsTheProblem() async throws {
        let writes = Writes()
        writes.answer = .failure(WriteProblem(kind: .notFound, title: "Couldn't answer question",
                                              message: "That question is no longer there.", retryable: false))
        let undo = VaultUndoController()
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Europe/Prague")!
        let page = QuestionsView(scoutDirectory: Self.vault, write: writes.write, now: { Self.today }, answering: Self.open, draft: "Sam")
            .environmentObject(try await fixtureService())
            .environmentObject(undo)
            .environment(\.calendar, calendar)
        let host = NSHostingView(rootView: page)
        host.frame = CGRect(x: 0, y: 0, width: 1100, height: 1600)
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(AnswerBox.sendID) != nil }
        try #require(await AccessibilityTree.press(AnswerBox.sendID, in: host))
        for _ in 0..<40 where undo.problem == nil { try await Task.sleep(for: .milliseconds(50)) }
        #expect(writes.ops == [.answer(id: Self.open, text: "Sam")])
        #expect(undo.problem?.title == "Couldn't answer question")
        let after = await nodes(host) { $0.element(AnswerBox.fieldID) != nil }
        #expect(after.element(AnswerBox.fieldID) != nil)
    }

    @Test func aReReadWithoutTheQuestionClosesItsBox() async throws {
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
        let before = await nodes(host) { $0.element(AnswerBox.fieldID) != nil }
        try #require(before.element(AnswerBox.fieldID) != nil)
        await service.refresh()
        let after = await nodes(host) { $0.element(AnswerBox.fieldID) == nil }
        #expect(after.element(AnswerBox.fieldID) == nil, "\(after.map(\.description).joined(separator: "\n"))")
        #expect(after.element(QuestionsListModel.cardID(Self.open)) == nil)
        // When the question comes back (a run wrote the marker again), its box stays shut and the old
        // draft is gone.
        await service.refresh()
        let back = await nodes(host) { $0.element(QuestionsListModel.answerID(Self.open)) != nil }
        #expect(back.element(QuestionsListModel.answerID(Self.open)) != nil)
        #expect(back.element(AnswerBox.fieldID) == nil)
        #expect(!back.contains { $0.value == "Priya" })
        #expect(writes.ops.isEmpty)
    }

    @Test func theCardBodyIsAButtonNamedByItsQuestion() async throws {
        let (window, host) = host(try await fixtureService(), Writes())
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.contains { $0.label == "Does the renewal for Priya still need a quote?" } }
        let body = read.first { $0.label == "Does the renewal for Priya still need a quote?" }
        #expect(body?.role == "AXButton", "\(read.map(\.description).joined(separator: "\n"))")
        #expect(body?.value.contains("Quote requested for Priya.") == true)
        #expect(body?.value.contains("about #RENEW") == true)
    }

    /// The body is a real button: its press (VoiceOver's, no pointer event) opens the question and writes
    /// nothing. The list offers only "Write an answer…"; every other choice is on the question's page.
    @Test func pressingTheCardBodyOpensTheQuestion() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        let before = await nodes(host) { $0.element(QuestionsListModel.openID(Self.open)) != nil }
        let body = before.element(QuestionsListModel.openID(Self.open))
        #expect(body?.role == "AXButton")
        #expect(body?.isEnabled == true)
        #expect(body?.label == "Who owns the renewal thread now: Priya or Sam?")
        try #require(await AccessibilityTree.press(QuestionsListModel.openID(Self.open), in: host))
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

    @Test func undoOnAWaitingCardReopensIt() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionsListModel.undoID(Self.answered)) != nil }
        try #require(await AccessibilityTree.press(QuestionsListModel.undoID(Self.answered), in: host))
        for _ in 0..<40 where writes.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        #expect(writes.ops == [.reopen(id: Self.answered)])
    }

    @Test func askNowOnASnoozedCardReopensIt() async throws {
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

    @Test func aCardsBodyOpensTheQuestionsPageUnderQuestions() async throws {
        let writes = Writes()
        let (window, host) = host(try await fixtureService(), writes)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionsListModel.openID(Self.open)) != nil }
        try #require(await AccessibilityTree.press(QuestionsListModel.openID(Self.open), in: host))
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
