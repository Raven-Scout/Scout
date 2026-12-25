import AppKit
import Combine
import Foundation
import SwiftUI
import Testing
@testable import Scout

private func labFixture(_ name: String) throws -> Data {
    let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: name, withExtension: "json"))
    return try Data(contentsOf: url)
}

private let emptyLabList = Data(#"{"schema_version":1,"threads":[],"needs_you":{"proposals":0,"close_proposals":0}}"#.utf8)

@MainActor
@Suite("Lab list", .serialized)
struct LabListViewTests {

    @Test func copyIsPlain() {
        #expect(LabListCopy.subtitle == "Scout's research")
        #expect(LabListCopy.empty == "No research threads yet. Scout proposes some in its next research run.")
        #expect(LabListCopy.engineTooOld == "The Lab needs a newer version of Scout. Update Scout to see your research.")
        #expect(LabListCopy.engineUnavailable == "Scout is getting ready. The Lab will be here in a moment.")
        // A failed read says so in plain words; the engine's words wait behind "Technical details",
        // without its "Error: " prefix.
        #expect(LabListCopy.failedTitle == "Scout couldn't read the Lab just now.")
        #expect(LabListCopy.failedDetails("lab lock busy") == "lab lock busy")
        #expect(LabListCopy.failedDetails("Error: lab lock busy") == "lab lock busy")
        #expect(LabTechnicalDetails.title == "Technical details")
        // Marks are words.
        #expect(LabListCopy.broken == "May be incomplete")
        #expect(LabListCopy.experiment == "Experiment")
        #expect(LabListCopy.scoutReplied(1) == "Scout replied")
        #expect(LabListCopy.scoutReplied(3) == "Scout replied 3 times")
        for line in [LabListCopy.engineTooOld, LabListCopy.engineUnavailable, LabListCopy.failedTitle, LabListCopy.broken] {
            #expect(!line.contains("engine") && !line.contains("format"), "\(line)")
        }
    }

    @Test func walkthroughCopyIsPlain() {
        #expect(LabListCopy.howItWorks == "How the Lab works")
        #expect(LabListCopy.close == "Close")
        #expect(LabListCopy.back == "Back")
        #expect(LabListCopy.next == "Next")
        #expect(LabListCopy.done == "Done")
    }

    /// Every step of the walkthrough draws, with experiments on, off and unreported.
    @Test func rendersEachWalkthroughStep() {
        for on in [true, false, nil] as [Bool?] {
            let steps = LabWalkthrough.steps(experimentsOn: on)
            for index in steps.indices {
                ViewHost.render(LabWalkthroughPanel(steps: steps, index: .constant(index), onDismiss: {}))
            }
        }
    }

    /// What the engine answers `lab list` with, and the availability that leaves.
    enum Answer: String, CaseIterable, CustomTestStringConvertible {
        case fixture, empty, engineTooOld, failed

        var testDescription: String { rawValue }

        func result() throws -> ProcessResult {
            switch self {
            case .fixture:
                return ProcessResult(exitCode: 0, stdout: try labFixture("lab-list"), stderr: Data())
            case .empty:
                return ProcessResult(exitCode: 0, stdout: emptyLabList, stderr: Data())
            case .engineTooOld:
                return ProcessResult(exitCode: 2, stdout: Data(),
                                     stderr: Data("Usage: scoutctl [OPTIONS] COMMAND\nError: No such command 'lab'.".utf8))
            case .failed:
                return ProcessResult(exitCode: 1, stdout: Data(), stderr: Data("Error: lab lock busy\n".utf8))
            }
        }

        var availability: LabAvailability {
            switch self {
            case .fixture, .empty: return .ready
            case .engineTooOld: return .engineTooOld
            case .failed: return .failed("Error: lab lock busy")
            }
        }
    }

    @Test("renders each availability", arguments: Answer.allCases)
    func rendersEachAvailability(_ answer: Answer) async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let lab = LabService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                             runner: StubRunner(result: try answer.result()), vault: vault.root, fileEvents: NoopFS())
        await lab.refresh()
        #expect(lab.availability == answer.availability)
        for selection in [nil, "summary-drift"] as [String?] {
            ViewHost.render(
                LabListView(initialSelection: selection)
                    .environmentObject(lab)
                    .environmentObject(vault.state)
                    .environmentObject(vault.state.vaultUndo)
                    .environmentObject(vault.state.knowledgeBaseService)
                    .environmentObject(vault.state.knowledgeBaseWriterBox))
        }
    }

    @Test("renders while the engine is unavailable")
    func rendersUnavailable() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let lab = LabService(scoutctl: { nil }, argumentsPrefix: [],
                             runner: StubRunner(result: ProcessResult(exitCode: 0, stdout: emptyLabList, stderr: Data())),
                             vault: vault.root, fileEvents: NoopFS())
        await lab.refresh()
        #expect(lab.availability == .engineUnavailable)
        ViewHost.render(LabListView().environmentObject(lab).environmentObject(vault.state)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environmentObject(vault.state.knowledgeBaseWriterBox))
    }

    /// The thread page in each state: the fixture loaded (and with a problem), gone and failed.
    @Test func rendersTheThreadPage() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let lab = LabService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                             runner: StubRunner(result: try Answer.fixture.result()), vault: vault.root, fileEvents: NoopFS())
        await lab.refresh()
        var doc = try LabDecode.thread(labFixture("lab-thread"))
        var withProblem = doc
        withProblem.problems = [LabProblem(line: 12, message: "missing status")]
        withProblem.privateExperiments = 2
        // A proposal (Approve and Decline in the header), with a belief written as lists, no
        // standing, many sources and many changes.
        var proposal = doc
        proposal.status = "proposed"
        proposal.standing = nil
        proposal.understanding = "What holds so far:\n\n- the length rule fails\n- hashing is untested\n\n1. sample pages\n2. compare"
        proposal.evidence = Array(repeating: doc.evidence[0], count: 12)
        proposal.feed = Array(repeating: doc.feed[0], count: 3) + doc.feed
        var empty = doc
        empty.understanding = ""
        empty.standing = nil
        empty.feed = []
        empty.timeline = []
        empty.inProgress = []
        empty.evidence = []
        empty.experiments = []
        empty.comments = []
        empty.status = "rejected"
        doc.timeline = Array(repeating: doc.timeline[0], count: 7)
        let phases: [LabThreadPhase] = [.loading, .loaded(doc), .loaded(withProblem), .loaded(proposal), .loaded(empty),
                                        .gone, .failed("lab lock busy")]
        for phase in phases {
            for onVerb in [nil, { (_: LabVerb, _: String?) in }] as [((LabVerb, String?) -> Void)?] {
                ViewHost.render(
                    LabThreadView(slug: "summary-drift", initialPhase: phase, onVerb: onVerb)
                        .environmentObject(lab)
                        .environmentObject(vault.state))
            }
        }
    }

    @Test func aMissingThreadIsGone() {
        #expect(LabThreadView.phase(for: LabServiceError.noSuchThread("summary-drift")) == .gone)
        #expect(LabThreadView.phase(for: LabServiceError.failed("lab lock busy")) == .failed("lab lock busy"))
        #expect(LabThreadView.phase(for: LabServiceError.engineTooOld) == .failed(LabListCopy.engineTooOld))
        // The engine's own "Error: " prefix is dropped, so the banner doesn't say it twice.
        #expect(LabThreadView.phase(for: LabServiceError.failed("Error: lab lock busy")) == .failed("lab lock busy"))
        // The banner's line is plain; the engine's words sit behind "Technical details".
        #expect(LabThreadCopy.failedTitle == "Scout couldn't open this thread just now.")
    }

    /// A byline is a name, never a mark. "Scout" follows `LabComment.isScout`, the rule the
    /// ink, the waiting note and the reply count use, not Action Items' looser author match.
    @Test func scoutsNameIsExactlyScout() {
        let scout = LabComment(author: "scout", text: "ok", stamp: "2026-11-21 01:11", line: 1, replies: [])
        #expect(LabCommentList.authorName(for: scout) == "Scout")
        for author in ["scout-briefing", "dreaming", "Scout"] {
            let other = LabComment(author: author, text: "ok", stamp: nil, line: 2, replies: [])
            #expect(other.isScout == false)
            #expect(LabCommentList.authorName(for: other) == author, "\(author)")
        }
        #expect(LabCommentList.authorName(for: LabComment(author: "alex", text: "hi", stamp: nil, line: 3, replies: []))
                == "alex")
    }

    /// A page that loads marks its replies seen; a gone or failed one doesn't.
    @Test func onlyALoadedThreadIsMarkedSeen() async throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("lab-thread-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let runner = RuleBasedRunner()
        runner.on(tool: "false", prefix: ["lab", "list", "--json"],
                  stdout: String(decoding: try labFixture("lab-list"), as: UTF8.self))
        runner.on(tool: "false", prefix: ["lab", "show", "summary-drift", "--json"],
                  stdout: String(decoding: try labFixture("lab-thread"), as: UTF8.self))
        runner.on(tool: "false", prefix: ["lab", "show", "gone-thread"],
                  stderr: "Error: no lab thread 'gone-thread'\n", exit: 1)
        runner.on(tool: "false", prefix: ["lab", "show", "busy-thread"],
                  stderr: "Error: lab lock busy\n", exit: 1)
        let suite = "scout.tests.lab-thread.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let state = AppState(configuration: .testing(scoutDirectory: root, runner: runner, defaults: defaults))
        await state.labService.refresh()
        #expect(try await waitUntil { state.labBadge == 2 })

        let gone = await LabThreadView.read("gone-thread", lab: state.labService, appState: state)
        #expect(gone == .gone)
        let failed = await LabThreadView.read("busy-thread", lab: state.labService, appState: state)
        #expect(failed == .failed("lab lock busy"))
        #expect(state.labBadge == 2)
        #expect(state.labSeen.newestSeen("summary-drift") == nil)

        let loaded = await LabThreadView.read("summary-drift", lab: state.labService, appState: state)
        guard case .loaded(let doc) = loaded else {
            Issue.record("expected the fixture thread, got \(loaded)")
            return
        }
        #expect(doc.slug == "summary-drift")
        #expect(state.labSeen.newestSeen("summary-drift") == "2026-11-21 01:11")
        #expect(state.labBadge == 0)
    }

    /// `running_detail` lives outside the vault and fires no file event, so a page that opens
    /// on a running experiment re-reads the list once. Any other thread skips it, and only a
    /// new page does it: a reload the list's own change caused doesn't, so the two can't
    /// drive each other.
    @Test func openingAThreadReReadsTheListOnlyForARunningExperiment() async throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("lab-open-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let runner = RuleBasedRunner()
        runner.on(tool: "false", prefix: ["lab", "list", "--json"],
                  stdout: String(decoding: try labFixture("lab-list"), as: UTF8.self))
        runner.on(tool: "false", prefix: ["lab", "show", "summary-drift", "--json"],
                  stdout: String(decoding: try labFixture("lab-thread"), as: UTF8.self))
        let suite = "scout.tests.lab-open.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let state = AppState(configuration: .testing(scoutDirectory: root, runner: runner, defaults: defaults))
        await state.labService.refresh()
        let listReads = { runner.calls(to: "false").filter { $0.contains("lab") && $0.contains("list") }.count }
        let before = listReads()
        let revision = state.labService.revision

        // The fixture's experiment is only planned: opening it reads no list.
        let loaded = await LabThreadView.read("summary-drift", lab: state.labService, appState: state)
        await LabThreadView.afterLoad(loaded, isNewPage: true, lab: state.labService)
        #expect(listReads() == before)

        guard case .loaded(var running) = loaded else {
            Issue.record("expected the fixture thread, got \(loaded)")
            return
        }
        running.experiments[0].status = "running"
        await LabThreadView.afterLoad(.loaded(running), isNewPage: true, lab: state.labService)
        #expect(listReads() == before + 1)
        // The same list again: no new revision, so the page doesn't reload.
        #expect(state.labService.revision == revision)

        await LabThreadView.afterLoad(.loaded(running), isNewPage: false, lab: state.labService)
        await LabThreadView.afterLoad(.gone, isNewPage: true, lab: state.labService)
        await LabThreadView.afterLoad(.failed("lab lock busy"), isNewPage: true, lab: state.labService)
        #expect(listReads() == before + 1)

        #expect(LabThreadView.pageKey(slug: "a", attempt: 0) == LabThreadView.pageKey(slug: "a", attempt: 0))
        #expect(LabThreadView.pageKey(slug: "a", attempt: 0) != LabThreadView.pageKey(slug: "a", attempt: 1))
        #expect(LabThreadView.pageKey(slug: "a", attempt: 0) != LabThreadView.pageKey(slug: "b", attempt: 0))
    }

    /// A menu is as wide as its longest choice, and a question is long: one that couldn't
    /// shrink made the whole page wider than its pane, with Send off the edge. In a window,
    /// as the menu has no choices until it is in one.
    @Test func theAboutMenuShrinksToItsPane() async throws {
        let choices = [LabCommentChoice(target: .thread, label: "The whole thread"),
                       LabCommentChoice(target: .question("Q1"), label: String(repeating: "a long question ", count: 6))]
        func width(in pane: CGFloat) async throws -> CGFloat {
            let page = VStack(alignment: .leading) {
                LabCommentAboutPicker(choices: choices, aboutID: .constant(LabCommentTarget.thread.flag))
            }.frame(maxWidth: .infinity, alignment: .leading)
            let host = NSHostingView(rootView: page)
            host.sizingOptions = []
            let window = NSWindow(contentRect: CGRect(x: 0, y: 0, width: pane, height: 100),
                                  styleMask: [.titled], backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.contentView = host
            defer { window.contentView = nil; window.close() }
            func menu(in view: NSView) -> NSPopUpButton? {
                if let menu = view as? NSPopUpButton { return menu }
                for child in view.subviews { if let found = menu(in: child) { return found } }
                return nil
            }
            _ = try await WindowEvents.wait {
                host.layoutSubtreeIfNeeded()
                return (menu(in: host)?.numberOfItems ?? 0) == choices.count
            }
            try await Task.sleep(for: .milliseconds(200))
            host.layoutSubtreeIfNeeded()
            return try #require(menu(in: host)).frame.width
        }
        let roomy = try await width(in: 1200)
        #expect(roomy > 400 && roomy < 1000, "as wide as its choices, not as the pane")
        #expect(try await width(in: 300) < 300)
    }

    /// A comment's Send waits while another write is in flight, as the verb buttons do.
    @Test func commentSendWaitsForAWriteInFlight() {
        #expect(LabCommentComposer.canSend(canSubmit: true, writing: false))
        #expect(!LabCommentComposer.canSend(canSubmit: true, writing: true))
        #expect(!LabCommentComposer.canSend(canSubmit: false, writing: false))
        let doc = try? LabDecode.thread(labFixture("lab-thread"))
        let choices = doc.map(LabCommentComposer.choices(for:)) ?? []
        #expect(choices.count == 4)
        for writing in [false, true] {
            ViewHost.render(LabCommentComposer(choices: choices, writing: writing, onSubmit: { _, _ in true }))
        }
    }

    /// A proposal is drawn as a card with Approve, Decline and "Read first", and its foot in
    /// each state: waiting for a click, waiting for the engine, refused.
    @Test func rendersAProposalCard() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        var list = try #require(JSONSerialization.jsonObject(with: labFixture("lab-list")) as? [String: Any])
        var threads = try #require(list["threads"] as? [[String: Any]])
        threads[0]["status"] = "proposed"
        list["threads"] = threads
        let data = try JSONSerialization.data(withJSONObject: list)
        let lab = LabService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                             runner: StubRunner(result: ProcessResult(exitCode: 0, stdout: data, stderr: Data())),
                             vault: vault.root, fileEvents: NoopFS())
        await lab.refresh()
        #expect(LabProposalAnswers.cardSlugs(lab.list) == ["summary-drift"])
        ViewHost.render(LabListView().environmentObject(lab).environmentObject(vault.state)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environmentObject(vault.state.knowledgeBaseWriterBox))

        let states: [LabAnswerState?] = [nil, .sending(.approve), .sending(.decline),
                                         .refused(.approve, details: ["cannot approve an active thread"])]
        for state in states {
            ViewHost.render(LabProposalAnswerBar(title: "A proposal", state: state,
                                                 onAnswer: { _ in }, onRead: {}, onDismiss: {}))
        }
        #expect(LabListView.isProposalCard(Self.row("p", "P", proposalLine: "Proposed Nov 20")))
        #expect(!LabListView.isProposalCard(Self.row("a", "A")))
        ViewHost.render(LabTechnicalDetails(lines: ["exit 1", "cannot approve an active thread"]))
    }

    /// A rejected thread's old unanswered comment renders with no waiting line.
    @Test func rendersCommentsInEveryStatus() throws {
        let doc = try LabDecode.thread(labFixture("lab-thread"))
        for status in ["proposed", "active", "paused", "closed", "rejected"] {
            ViewHost.render(LabCommentList(comments: doc.open[0].comments, status: status))
        }
    }

    @Test func closedAndRejectedStartsCollapsed() {
        for group in LabGroup.allCases {
            #expect(LabListView.startsCollapsed(group) == (group == .closedAndRejected), "\(group)")
        }
    }

    @Test func lastRunReadsAsADate() {
        #expect(LabListView.lastRunText("2026-11-21T01:11") == "Last run Nov 21")
        #expect(LabListView.lastRunText("2026-11-21 01:11") == "Last run Nov 21")
        #expect(LabListView.lastRunText(nil) == "No runs yet")
        // Something the app can't read is shown as written, never dropped.
        #expect(LabListView.lastRunText("soon") == "Last run soon")
    }

    /// The sidebar badge follows the list, and opening a thread clears its replies.
    @Test func appStateBadgeFollowsTheListAndSeenReplies() async throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("lab-badge-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let runner = RuleBasedRunner()
        runner.on(tool: "false", prefix: ["lab", "list", "--json"],
                  stdout: String(decoding: try labFixture("lab-list"), as: UTF8.self))
        let suite = "scout.tests.lab-badge.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let state = AppState(configuration: .testing(scoutDirectory: root, runner: runner, defaults: defaults))
        #expect(state.labBadge == 0)

        await state.labService.refresh()
        #expect(state.labService.availability == .ready)
        // The fixture thread has two Scout replies the owner hasn't seen, and nothing else waiting.
        #expect(try await waitUntil { state.labBadge == 2 })

        state.markLabSeen("summary-drift", newest: "2026-11-21 01:11")
        #expect(state.labBadge == 0)
        #expect(state.labSeen.newestSeen("summary-drift") == "2026-11-21 01:11")
    }

    // MARK: - Keyboard, retry, privacy

    /// A finding's thread opens even when its row sits in a collapsed group: the pane looks
    /// the group up to open it.
    @Test func aFindingsThreadIsFoundInItsGroup() {
        let groups: [(LabGroup, [LabRow])] = [
            (.active, [Self.row("a1", "First active")]),
            (.closedAndRejected, [Self.row("c", "Closed thread")]),
        ]
        #expect(LabListView.group(of: "c", in: groups) == .closedAndRejected)
        #expect(LabListView.group(of: "a1", in: groups) == .active)
        #expect(LabListView.group(of: "gone", in: groups) == nil)
    }

    private static func row(_ id: String, _ title: String, latestLine: String? = nil,
                            proposalLine: String? = nil) -> LabRow {
        LabRow(id: id, title: title, question: "?", progress: "2 of 4 open", lastRun: nil, hasExperiment: false,
               unseenReplies: 0, needsYouReason: nil, isBroken: false, isPrivate: false, latestLine: latestLine,
               proposalLine: proposalLine)
    }

    /// The row's third line is its newest result; on a proposal, when it was proposed and
    /// what it starts with; else progress and last run. A finding wraps to three lines.
    @Test func thirdLineShowsLatestElseProposalElseProgress() {
        let withLatest = Self.row("a", "A", latestLine: "Today · it held")
        #expect(LabListView.thirdLine(withLatest) == "Today · it held")
        let proposal = Self.row("p", "P", proposalLine: "Proposed Nov 20 · starts with 4 questions")
        #expect(LabListView.thirdLine(proposal) == "Proposed Nov 20 · starts with 4 questions")
        #expect(LabListView.thirdLine(Self.row("b", "B")) == "2 of 4 open · No runs yet")
        #expect(LabListView.thirdLineLimit == 3)
    }

    /// ↑ ↓ Home End walk the rows as drawn: groups in order, a collapsed group's rows
    /// skipped. VoiceOver hears the row's title.
    @Test func arrowKeysWalkTheOpenGroups() {
        let groups: [(LabGroup, [LabRow])] = [
            (.needsYou, [Self.row("p", "Proposed thread")]),
            (.active, [Self.row("a1", "First active"), Self.row("a2", "Second active")]),
            (.closedAndRejected, [Self.row("c", "Closed thread")]),
        ]
        let collapsed: Set<LabGroup> = [.closedAndRejected]
        let order = LabListView.keyboardOrder(groups, collapsed: collapsed)
        #expect(order == ["p", "a1", "a2"])
        #expect(LabListView.keyboardOrder(groups, collapsed: []) == ["p", "a1", "a2", "c"])
        #expect(KeyboardListNavigation.target(from: "p", in: order, move: .next) == "a1")
        #expect(KeyboardListNavigation.target(from: nil, in: order, move: .next) == "p")
        #expect(KeyboardListNavigation.target(from: "a1", in: order, move: .last) == "a2")
        // An open thread in a collapsed group: the ring goes to the first row, where ↓ starts.
        #expect(KeyboardListNavigation.ringed("c", in: order) == "p")
        #expect(LabListView.rowTitle("a2", in: groups) == "Second active")
        #expect(LabListView.rowTitle("gone", in: groups) == nil)
    }

    /// The list's failure banners offer Try again, which reads the list once more.
    @Test func tryAgainRereadsTheList() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["lab", "list", "--json"], stderr: "Error: lab lock busy\n", exit: 1)
        let lab = LabService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                             runner: runner, vault: vault.root, fileEvents: NoopFS())
        await lab.refresh()
        #expect(lab.availability == .failed("Error: lab lock busy"))
        #expect(runner.calls(to: "scoutctl").count == 1)
        ViewHost.render(LabListView().environmentObject(lab).environmentObject(vault.state)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environmentObject(vault.state.knowledgeBaseWriterBox))

        let retry = LabListView.retry(lab)
        #expect(retry.title == "Try again")
        retry.perform()
        #expect(try await waitUntil { runner.calls(to: "scoutctl").count == 2 })
    }

    /// A private thread renders its pill in the list row and on its page.
    @Test func rendersAPrivateThread() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        var list = try #require(JSONSerialization.jsonObject(with: labFixture("lab-list")) as? [String: Any])
        var threads = try #require(list["threads"] as? [[String: Any]])
        threads[0]["visibility"] = "private"
        list["threads"] = threads
        let data = try JSONSerialization.data(withJSONObject: list)
        let lab = LabService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                             runner: StubRunner(result: ProcessResult(exitCode: 0, stdout: data, stderr: Data())),
                             vault: vault.root, fileEvents: NoopFS())
        await lab.refresh()
        #expect(lab.list?.threads.first?.visibility == "private")
        var doc = try LabDecode.thread(labFixture("lab-thread"))
        doc.visibility = "private"
        ViewHost.render(LabListView().environmentObject(lab).environmentObject(vault.state)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environmentObject(vault.state.knowledgeBaseWriterBox))
        ViewHost.render(LabThreadView(slug: "summary-drift", initialPhase: .loaded(doc))
            .environmentObject(lab).environmentObject(vault.state))
        ViewHost.render(LabPrivatePill())
    }

    /// The page reloads on the list's change, its own folder's edit, or Try again.
    @Test func loadKeyMovesWithEachReason() {
        let base = LabThreadView.loadKey(slug: "a", revision: 1, threadEdit: 0, attempt: 0)
        #expect(base != LabThreadView.loadKey(slug: "a", revision: 2, threadEdit: 0, attempt: 0))
        #expect(base != LabThreadView.loadKey(slug: "a", revision: 1, threadEdit: 1, attempt: 0))
        #expect(base != LabThreadView.loadKey(slug: "a", revision: 1, threadEdit: 0, attempt: 1))
        #expect(base == LabThreadView.loadKey(slug: "a", revision: 1, threadEdit: 0, attempt: 0))
    }

    // MARK: - A thread asked for from a note

    /// The fixture's one thread, closed, so its row sits in the group that starts collapsed.
    private func closedThreadVault() throws -> (state: AppState, tearDown: () -> Void) {
        var list = try #require(JSONSerialization.jsonObject(with: labFixture("lab-list")) as? [String: Any])
        var threads = try #require(list["threads"] as? [[String: Any]])
        threads[0]["status"] = "closed"
        list["threads"] = threads
        let data = try JSONSerialization.data(withJSONObject: list)
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("lab-request-\(UUID().uuidString)", isDirectory: true)
        let runner = RuleBasedRunner()
        runner.on(tool: "false", prefix: ["lab", "list", "--json"], stdout: String(decoding: data, as: UTF8.self))
        let state = AppState(configuration: .testing(scoutDirectory: root, runner: runner))
        return (state, { try? FileManager.default.removeItem(at: root) })
    }

    private func page(_ view: some View, _ state: AppState) -> some View {
        view.environmentObject(state)
            .environmentObject(state.labService)
            .environmentObject(state.vaultUndo)
            .environmentObject(state.knowledgeBaseService)
            .environmentObject(state.knowledgeBaseWriterBox)
    }

    private static func showsRow(_ nodes: [AccessibilityTree.Node]) -> Bool {
        nodes.contains { $0.identifier == "lab-row-summary-drift" }
    }

    /// Asked for before the Lab has read its list: the request waits, a later one replaces it,
    /// and the thread is then chosen, its group opened and the pages over the old one closed.
    @Test func aRequestedThreadIsChosenOnceTheListIsRead() async throws {
        let vault = try closedThreadVault(); defer { vault.tearDown() }
        let state = vault.state
        state.requestOpenLabThread("gone")
        state.requestOpenLabThread("summary-drift")
        #expect(state.requestedSidebar == .lab)

        let reader = LabReader()
        reader.openThread("another")
        #expect(reader.stack.pages == [.thread("another")])
        let live = await LiveAccessibilityTree(page(LabListView(reader: reader), state)); defer { live.close() }
        try await Task.sleep(for: .milliseconds(200))
        #expect(state.pendingLabThread == "summary-drift")
        #expect(reader.base == nil)

        await state.labService.refresh()
        #expect(try await WindowEvents.wait { reader.base == "summary-drift" })
        #expect(reader.stack.pages.isEmpty)
        #expect(state.pendingLabThread == nil)
        let nodes = await live.elements(until: Self.showsRow)
        #expect(Self.showsRow(nodes))
    }

    /// The click in the Knowledge Base: the list is already read, and the Lab appears after the request.
    @Test func aRequestMadeBeforeTheLabOpensChoosesItsThread() async throws {
        let vault = try closedThreadVault(); defer { vault.tearDown() }
        let state = vault.state
        await state.labService.refresh()
        state.requestOpenLabThread("summary-drift")
        let reader = LabReader()
        let live = await LiveAccessibilityTree(page(LabListView(reader: reader), state)); defer { live.close() }
        #expect(try await WindowEvents.wait { reader.base == "summary-drift" })
        #expect(state.pendingLabThread == nil)
        let nodes = await live.elements(until: Self.showsRow)
        #expect(Self.showsRow(nodes))
    }

    /// With the Lab already open: a thread the list doesn't have leaves the page as it was.
    @Test func aRequestForAThreadNotInTheListIsDropped() async throws {
        let vault = try closedThreadVault(); defer { vault.tearDown() }
        let state = vault.state
        await state.labService.refresh()
        let reader = LabReader()
        let live = await LiveAccessibilityTree(page(LabListView(reader: reader), state)); defer { live.close() }
        #expect(await live.elements(until: { $0.shows(LabListCopy.subtitle) }).shows(LabListCopy.subtitle))
        state.requestOpenLabThread("gone")
        #expect(try await WindowEvents.wait { state.pendingLabThread == nil })
        #expect(reader.base == nil)
        let nodes = await live.elements(until: { $0.shows(LabListCopy.subtitle) })
        #expect(!Self.showsRow(nodes))  // its group stays collapsed

        state.requestOpenLabThread("summary-drift")
        #expect(try await WindowEvents.wait { reader.base == "summary-drift" })
        #expect(state.pendingLabThread == nil)
    }

    private final class Visit: ObservableObject {
        @Published var isOnLab = true
    }

    private struct LabVisit: View {
        @ObservedObject var visit: Visit
        let reader: LabReader
        var body: some View {
            if visit.isOnLab { LabListView(reader: reader) } else { Text("Elsewhere") }
        }
    }

    /// Choosing by hand, or leaving the Lab, drops a request still waiting for the list.
    @Test func aWaitingRequestIsDropped() async throws {
        let vault = try closedThreadVault(); defer { vault.tearDown() }
        let state = vault.state
        let visit = Visit()
        let live = await LiveAccessibilityTree(page(LabVisit(visit: visit, reader: LabReader()), state))
        defer { live.close() }
        state.requestOpenLabThread("summary-drift")
        #expect(state.pendingLabThread == "summary-drift")
        #expect(await live.press(LabListCopy.howItWorks))
        #expect(try await WindowEvents.wait { state.pendingLabThread == nil })

        state.requestOpenLabThread("summary-drift")
        visit.isOnLab = false
        #expect(try await WindowEvents.wait { state.pendingLabThread == nil })
    }

    private func waitUntil(_ condition: () -> Bool) async throws -> Bool {
        for _ in 0..<400 {
            if condition() { return true }
            try await Task.sleep(for: .milliseconds(25))
        }
        return condition()
    }
}
