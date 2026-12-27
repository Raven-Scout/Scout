import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Scout

/// The page of one question, hosted and read through its accessibility tree: what it shows of the fixture's
/// questions, which verb each button sends, and where its links go.
@MainActor
@Suite("Question page", .serialized)
struct QuestionPageTests {
    /// What the page asked of its host, in order.
    @MainActor
    final class Log {
        var ops: [QuestionOp] = []
        var answer: Result<QuestionWrite, WriteProblem> = .success(QuestionWrite(change: nil, commitFailed: nil))
        var pushed: [BriefingRoute] = []
        var closed = 0
        var backs = 0

        var write: QuestionsView.Write {
            { [self] op, _ in
                ops.append(op)
                return answer
            }
        }
    }

    private static let vault = URL(fileURLWithPath: "/tmp/question-page-vault")
    /// Tuesday 15 December 2026, noon in Prague, as the Questions page's tests.
    private static let today = Date(timeIntervalSince1970: 1_797_332_400)

    private static let open = "q-8a9c4992a411"
    /// Open, in the context note of #RENEW.
    private static let about = "q-bcc10157958b"
    private static let digest = "q-905a114107a0"
    private static let snoozed = "q-03a5c0c22d59"
    private static let answered = "q-4d7303e57005"
    private static let deciding = "q-b9bdfa54d7e2"

    private static let notePath = "knowledge-base/work/projects/client-renewals.md"

    private func fixtureService() async throws -> QuestionsService {
        let service = QuestionsService(
            scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
            runner: QuestionsStubRunner([QuestionsTestData.ok(try QuestionsTestData.fixtureData())]),
            vault: Self.vault, fileEvents: NoopFS())
        await service.refresh()
        return service
    }

    private func sections(_ text: String) throws -> [ActionSection] {
        try ActionItemsParser.parse(text: text, sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-15.md"),
                                    sourceBytes: text.utf8.count).sections
    }

    /// The page in an off-screen window; the caller closes it.
    private func host(_ id: String, _ service: QuestionsService, _ log: Log, sections: [ActionSection] = [],
                      draft: String = "", undo: VaultUndoController? = nil) -> (NSWindow, NSView) {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "Europe/Prague")!
        var text = draft
        let crumbs = BriefingBreadcrumb.crumbs([.question(id)], root: .questions) { _ in nil }
        let page = QuestionPage(
            id: id, service: service, crumbs: crumbs, sections: sections, write: log.write,
            onBack: { log.backs += 1 }, onCrumb: { _ in }, onPush: { log.pushed.append($0) },
            onDone: { log.closed += 1 },
            draft: Binding(get: { text }, set: { text = $0 }), now: { Self.today })
            .environmentObject(undo ?? VaultUndoController())
            .environment(\.calendar, calendar)
            .environment(\.locale, Locale(identifier: "en_US"))
        let host = NSHostingView(rootView: page)
        host.frame = CGRect(x: 0, y: 0, width: 1100, height: 800)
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

    private func settled(_ log: Log) async throws {
        for _ in 0..<40 where log.ops.isEmpty { try await Task.sleep(for: .milliseconds(50)) }
        // The write's answer is handled a turn after the op is noted.
        try await Task.sleep(for: .milliseconds(100))
    }

    // MARK: - What it shows

    @Test func anOpenQuestionShowsItsNoteAndTheFourActions() async throws {
        let log = Log()
        let (window, host) = host(Self.open, try await fixtureService(), log)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionPage.sendID) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        #expect(read.shows("Who owns the renewal thread now: Priya or Sam?"), "\(dump)")
        // The header: the space, the "Question" chip, the reason, who asked and that it is stale.
        #expect(read.shows("Space Work") || read.shows("Work"))
        #expect(read.shows("Question"))
        #expect(read.shows("Records disagree"))
        #expect(read.shows("asked by the 08:00 consolidation, 14 days ago"), "\(dump)")
        #expect(read.shows("open for a week"))
        // The note box.
        #expect(read.shows(Self.notePath))
        #expect(read.shows("Slack says Priya took the thread over on 1 Dec; the issue is still assigned to Sam."))
        #expect(read.shows(QuestionPage.leftLine))
        #expect(read.element(QuestionPage.openNoteID) != nil)
        // No action item behind this one.
        #expect(read.element(QuestionPage.aboutID) == nil)
        #expect(read.element(QuestionPage.fieldID) != nil, "\(dump)")
        #expect(read.shows(QuestionPage.readsLine))
        // Nothing to send yet; the other three are ready.
        #expect(read.element(QuestionPage.sendID)?.isEnabled == false)
        for id in [QuestionPage.snoozeID, QuestionPage.decideID, QuestionPage.dismissID] {
            #expect(read.element(id)?.isEnabled == true, "no \(id):\n\(dump)")
        }
        #expect(read.element(QuestionPage.undoID) == nil)
        #expect(read.element(QuestionPage.askNowID) == nil)
        #expect(log.ops.isEmpty)
    }

    @Test func theDueLabelShowsOnAQuestionWithADay() async throws {
        let log = Log()
        let (window, host) = host("q-6ca748e18769", try await fixtureService(), log)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionPage.sendID) != nil }
        #expect(read.shows("by Fri"), "\(read.map(\.description).joined(separator: "\n"))")
        #expect(read.shows("Needs your go-ahead"))
    }

    @Test func aWaitingQuestionShowsItsAnswerAndOnlyUndo() async throws {
        let log = Log()
        let (window, host) = host(Self.answered, try await fixtureService(), log)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionPage.undoID) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        #expect(read.shows("ANSWERED"), "\(dump)")
        #expect(read.shows("Priya, until the end of January."))
        #expect(read.contains { $0.label == QuestionPage.answerLabel })
        #expect(read.element(QuestionPage.undoID)?.isEnabled == true)
        for id in [QuestionPage.fieldID, QuestionPage.sendID, QuestionPage.snoozeID, QuestionPage.decideID,
                   QuestionPage.dismissID, QuestionPage.askNowID] {
            #expect(read.element(id) == nil, "\(id) on a waiting question:\n\(dump)")
        }
        try #require(await AccessibilityTree.press(QuestionPage.undoID, in: host))
        try await settled(log)
        #expect(log.ops == [.reopen(id: Self.answered)])
        // Open again: the page stays, for the answer to be written anew.
        #expect(log.closed == 0)
    }

    @Test func aQuestionLeftToScoutSaysSo() async throws {
        let log = Log()
        let (window, host) = host(Self.deciding, try await fixtureService(), log)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionPage.undoID) != nil }
        #expect(read.shows("SCOUT DECIDES"))
        #expect(read.shows(QuestionPage.waitingLine(for: .deciding) ?? "no line"))
        // No answer of the owner's to head: the stamp stands alone.
        #expect(!read.contains { $0.label == QuestionPage.answerLabel })
        #expect(read.element(QuestionPage.fieldID) == nil)
    }

    @Test func aSnoozedQuestionSaysUntilWhenAndOffersAskNow() async throws {
        let log = Log()
        let (window, host) = host(Self.snoozed, try await fixtureService(), log)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionPage.askNowID) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        #expect(read.shows("Snoozed until tomorrow"), "\(dump)")
        // Next to the normal actions.
        for id in [QuestionPage.fieldID, QuestionPage.sendID, QuestionPage.snoozeID, QuestionPage.decideID,
                   QuestionPage.dismissID] {
            #expect(read.element(id) != nil, "no \(id):\n\(dump)")
        }
        try #require(await AccessibilityTree.press(QuestionPage.askNowID, in: host))
        try await settled(log)
        #expect(log.ops == [.reopen(id: Self.snoozed)])
        #expect(log.closed == 0)
    }

    @Test func aDigestQuestionHasNoNoteBox() async throws {
        let log = Log()
        let (window, host) = host(Self.digest, try await fixtureService(), log)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionPage.sendID) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        #expect(read.shows("Which template should the renewal letter use?"), "\(dump)")
        #expect(read.element(QuestionPage.openNoteID) == nil)
        #expect(!read.shows(QuestionPage.leftLine))
        #expect(!read.shows("action-items/action-items-2026-12-14.md"))
        // What the digest row said still reads, as text.
        #expect(read.shows("Renewal letter for #RENEW"))
        #expect(read.shows("From the digest"))
    }

    @Test func aQuestionThatIsGoneSaysSo() async throws {
        let log = Log()
        let (window, host) = host("q-000000000000", try await fixtureService(), log)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.shows(QuestionPage.goneLine) }
        let dump = read.map(\.description).joined(separator: "\n")
        #expect(read.shows(QuestionPage.goneLine), "\(dump)")
        // Back is the frame's, and nothing else can be pressed.
        #expect(read.contains { $0.role == "AXButton" && $0.label == "Back" }, "\(dump)")
        for id in [QuestionPage.fieldID, QuestionPage.sendID, QuestionPage.snoozeID, QuestionPage.undoID] {
            #expect(read.element(id) == nil)
        }
    }

    // MARK: - Writes

    @Test func sendAnswersWithTheTrimmedTextAndClosesThePage() async throws {
        let log = Log()
        let (window, host) = host(Self.open, try await fixtureService(), log, draft: "  Priya took it over.  \n")
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionPage.sendID) != nil }
        #expect(read.element(QuestionPage.sendID)?.isEnabled == true)
        try #require(await AccessibilityTree.press(QuestionPage.sendID, in: host))
        try await settled(log)
        #expect(log.ops == [.answer(id: Self.open, text: "Priya took it over.")])
        #expect(log.closed == 1)
    }

    /// The page in a key window, under the window's Ask bar as in the app; the caller closes it.
    private func keyWindow(_ log: Log, draft: String) async throws -> NSWindow {
        var text = draft
        let crumbs = BriefingBreadcrumb.crumbs([.question(Self.open)], root: .questions) { _ in nil }
        let page = QuestionPage(
            id: Self.open, service: try await fixtureService(), crumbs: crumbs, write: log.write,
            onBack: { log.backs += 1 }, onCrumb: { _ in }, onPush: { log.pushed.append($0) },
            onDone: { log.closed += 1 },
            draft: Binding(get: { text }, set: { text = $0 }), now: { Self.today })
            .modifier(AskBar(scoutDirectory: Self.vault))
            .environmentObject(VaultUndoController())
            .frame(width: 1100, height: 800)
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1100, height: 800), styleMask: [.titled],
                              backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = NSHostingView(rootView: page)
        window.makeKeyAndOrderFront(nil)
        // The page takes the keys a turn after it appears.
        try await Task.sleep(for: .milliseconds(500))
        return window
    }

    private func pressCommand(_ characters: String, keyCode: UInt16, in window: NSWindow) throws {
        let event = try #require(NSEvent.keyEvent(
            with: .keyDown, location: .zero, modifierFlags: .command,
            timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
            characters: characters, charactersIgnoringModifiers: characters, isARepeat: false, keyCode: keyCode))
        _ = window.performKeyEquivalent(with: event)
    }

    @Test func commandReturnSendsWhileThePageHoldsTheKeys() async throws {
        try await KeyWindowGate.run {
            let log = Log()
            let window = try await keyWindow(log, draft: "Sam, until March.")
            defer { window.close() }
            try pressCommand("\r", keyCode: 36, in: window)
            try await settled(log)
            #expect(log.ops == [.answer(id: Self.open, text: "Sam, until March.")])
            #expect(log.closed == 1)
        }
    }

    /// With an answer typed, ⌘↩ in the Ask bar is not the page's: nothing is written to the vault.
    @Test func commandReturnInTheAskFieldDoesNotSend() async throws {
        try await KeyWindowGate.run {
            let log = Log()
            let window = try await keyWindow(log, draft: "Sam, until March.")
            defer { window.close() }
            // ⌘K is the page's once it holds the keys: wait for that, not a fixed time (a loaded CI runner
            // outran 500 ms).
            for _ in 0..<50 where !(window.firstResponder is DSFocusSinkView) {
                try await Task.sleep(for: .milliseconds(100))
            }
            // ⌘K puts the keys in the Ask field.
            try pressCommand("k", keyCode: 40, in: window)
            for _ in 0..<50 where (window.firstResponder as? NSTextView)?.isFieldEditor != true {
                try await Task.sleep(for: .milliseconds(100))
            }
            let editor = try #require(window.firstResponder as? NSTextView,
                                      "the Ask field never took the keys: \(String(describing: window.firstResponder))")
            #expect(editor.isFieldEditor)
            try pressCommand("\r", keyCode: 36, in: window)
            try await Task.sleep(for: .milliseconds(500))
            #expect(log.ops.isEmpty)
            #expect(log.closed == 0)
        }
    }

    @Test(arguments: [0, 1, 2])
    func eachOtherActionCallsItsOpAndClosesThePage(_ which: Int) async throws {
        let cases: [(String, QuestionOp)] = [
            (QuestionPage.snoozeID, .snooze(id: Self.open)),
            (QuestionPage.decideID, .decide(id: Self.open)),
            (QuestionPage.dismissID, .dismiss(id: Self.open)),
        ]
        let (button, op) = cases[which]
        let log = Log()
        let (window, host) = host(Self.open, try await fixtureService(), log)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(button) != nil }
        try #require(await AccessibilityTree.press(button, in: host))
        try await settled(log)
        #expect(log.ops == [op])
        #expect(log.closed == 1)
    }

    @Test func aWriteThatFailsKeepsThePageAndShowsTheProblem() async throws {
        let log = Log()
        log.answer = .failure(WriteProblem(kind: .notFound, title: "Couldn't answer question",
                                           message: "That question is no longer there.", retryable: false))
        let undo = VaultUndoController()
        let (window, host) = host(Self.open, try await fixtureService(), log, draft: "Sam", undo: undo)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionPage.sendID) != nil }
        try #require(await AccessibilityTree.press(QuestionPage.sendID, in: host))
        try await settled(log)
        #expect(log.ops == [.answer(id: Self.open, text: "Sam")])
        #expect(log.closed == 0)
        #expect(undo.problem?.title == "Couldn't answer question")
        // The answer is still there to send again.
        let after = await nodes(host) { $0.element(QuestionPage.sendID)?.isEnabled == true }
        #expect(after.element(QuestionPage.sendID)?.isEnabled == true)
    }

    @Test func anAnswerSavedButNotCommittedStillClosesAndSaysSo() async throws {
        let log = Log()
        log.answer = .success(QuestionWrite(change: nil, commitFailed: "git is locked by a run"))
        let undo = VaultUndoController()
        let (window, host) = host(Self.open, try await fixtureService(), log, draft: "Sam", undo: undo)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionPage.sendID) != nil }
        try #require(await AccessibilityTree.press(QuestionPage.sendID, in: host))
        try await settled(log)
        #expect(log.closed == 1)
        #expect(undo.problem?.kind == .committedOnDiskOnly)
    }

    // MARK: - Links

    @Test func openTheNotePushesTheNoteOfTheQuestion() async throws {
        let log = Log()
        let (window, host) = host(Self.open, try await fixtureService(), log)
        defer { window.contentView = nil }
        _ = await nodes(host) { $0.element(QuestionPage.openNoteID) != nil }
        try #require(await AccessibilityTree.press(QuestionPage.openNoteID, in: host))
        #expect(log.pushed == [.note(Self.notePath)])
        #expect(log.ops.isEmpty)
    }

    @Test func theActionItemRowPushesItsPageWhenTheDayHasIt() async throws {
        let day = try sections("# Day\n\n## 🟡 To Do\n- [ ] [#RENEW] Send the renewal quote to Priya\n")
        let key = try #require(ActionItemKey.tagged("RENEW", in: day))
        let log = Log()
        let (window, host) = host(Self.about, try await fixtureService(), log, sections: day)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionPage.aboutID) != nil }
        let dump = read.map(\.description).joined(separator: "\n")
        // The row names the action item by its title.
        #expect(read.shows("About this action item"), "\(dump)")
        #expect(read.shows("Send the renewal quote to Priya"), "\(dump)")
        // Links read as text in the title.
        #expect(read.shows("Does the renewal for Priya still need a quote?"))
        try #require(await AccessibilityTree.press(QuestionPage.aboutID, in: host))
        #expect(log.pushed == [.item(key)])
    }

    @Test func theActionItemRowOpensTheContextNoteWhenTheDayHasNoSuchTag() async throws {
        let log = Log()
        let (window, host) = host(Self.about, try await fixtureService(), log)
        defer { window.contentView = nil }
        let read = await nodes(host) { $0.element(QuestionPage.aboutID) != nil }
        #expect(read.shows("#RENEW"), "\(read.map(\.description).joined(separator: "\n"))")
        try #require(await AccessibilityTree.press(QuestionPage.aboutID, in: host))
        #expect(log.pushed == [.note("action-items/context/RENEW.md")])
    }

    @Test func theAboutRouteIsTheActionItemOrItsContextNote() throws {
        let day = try sections("# Day\n\n## 🟡 To Do\n- [ ] [#RENEW] Send the renewal quote to Priya\n")
        let key = try #require(ActionItemKey.tagged("RENEW", in: day))
        #expect(QuestionPage.aboutRoute("RENEW", in: day) == .item(key))
        #expect(QuestionPage.aboutRoute("TAXDUE", in: day) == .note("action-items/context/TAXDUE.md"))
        #expect(QuestionPage.aboutRoute("RENEW", in: []) == .note("action-items/context/RENEW.md"))
    }

    // MARK: - The Ask bar

    @Test func theAskPromptNamesTheFileAndTheQuestionNeverThePassage() async throws {
        let question = try #require(try await fixtureService().question(Self.open))
        let context = QuestionPage.askContext(for: question)
        #expect(context == .question(file: Self.notePath, line: 5,
                                     question: "Who owns the renewal thread now: Priya or Sam?"))
        #expect(context.chip == "this question")
        #expect(context.placeholder == "Ask Claude about this question")
        #expect(context.session == nil)
        // Like a note: nothing to send without the owner's own words.
        #expect(context.prompt("  ") == nil)
        let prompt = try #require(context.prompt("What does Slack say?"))
        #expect(prompt.hasPrefix("What does Slack say?"))
        #expect(prompt.contains(Self.notePath))
        #expect(prompt.contains("line 5"))
        #expect(prompt.contains("Who owns the renewal thread now: Priya or Sam?"))
        let passage = try #require(question.passage)
        #expect(!prompt.contains(passage))
        #expect(!prompt.contains("Slack says"))
    }

    @Test func theAskPromptOfAQuestionWithoutALineNamesOnlyItsFile() {
        let context = AskContext.question(file: "knowledge-base/work/people/sam.md", line: nil,
                                          question: "Is Sam still on the audit?")
        let prompt = context.prompt("Check") ?? ""
        #expect(prompt.contains("knowledge-base/work/people/sam.md"))
        #expect(!prompt.contains("line"))
        #expect(prompt.contains("Is Sam still on the audit?"))
    }
}
