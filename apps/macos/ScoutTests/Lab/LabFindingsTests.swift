import Foundation
import SwiftUI
import Testing
@testable import Scout

private func labFixture(_ name: String) throws -> Data {
    let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: name, withExtension: "json"))
    return try Data(contentsOf: url)
}

/// The findings the Lab shows while no thread is chosen: which ones, in what order, the
/// newest one's whole text, and the single read that fetches it.
@MainActor
@Suite("Lab findings", .serialized)
struct LabFindingsTests {

    /// A thread for `list(_:)`: its slug, status, and newest result's date and headline (a nil
    /// date with a nil headline is a thread with no result).
    private struct Spec {
        var slug: String
        var status = "active"
        var date: String?
        var headline: String?
    }

    /// A list of copies of the fixture's thread, one per spec.
    private static func list(_ specs: [Spec]) throws -> LabListDocument {
        var doc = try LabDecode.list(labFixture("lab-list"))
        let base = doc.threads[0]
        doc.threads = specs.map { spec in
            var thread = base
            thread.slug = spec.slug
            thread.title = "Thread \(spec.slug)"
            thread.status = spec.status
            thread.experiments.planned = []
            thread.latest = spec.headline.map {
                LabLatest(kind: "run", id: spec.date ?? "", headline: $0, verdict: nil, date: spec.date)
            }
            return thread
        }
        return doc
    }

    // MARK: - Picking

    @Test func picksTheNewestAndTheNextThreeAcrossThreads() throws {
        let doc = try Self.list([
            Spec(slug: "a", date: "2026-11-10", headline: "the cache held"),
            Spec(slug: "b", date: "2026-11-21T01:11", headline: "the hash caught every rewrite"),
            Spec(slug: "c", status: "proposed"),
            Spec(slug: "d", date: "2026-11-20", headline: "the length rule missed a third"),
            Spec(slug: "e", status: "paused", date: "2026-11-15T09:00", headline: "refreshes cost less than expected"),
            Spec(slug: "f", status: "closed", date: "2026-11-18", headline: "the survey found two page types"),
            Spec(slug: "g", date: "2026-11-01", headline: "the oldest one"),
        ])
        guard case .findings(let newest, let more) = LabFindings.front(doc) else {
            Issue.record("expected findings")
            return
        }
        #expect(newest.slug == "b")
        #expect(newest.threadTitle == "Thread b")
        #expect(newest.latest.headline == "the hash caught every rewrite")
        // The next three, newest first, whatever group their thread is in; the rest are left out.
        #expect(more.map(\.slug) == ["d", "f", "e"])
        #expect(LabFindings.moreShown == 3)
        #expect(LabFindings.newestFirst(doc).map(\.slug) == ["b", "d", "f", "e", "a", "g"])
    }

    @Test func fewerThanFourFindingsShowWhatThereIs() throws {
        let two = try Self.list([
            Spec(slug: "a", date: "2026-11-10", headline: "the cache held"),
            Spec(slug: "b", date: "2026-11-21", headline: "the hash caught every rewrite"),
        ])
        guard case .findings(let newest, let more) = LabFindings.front(two) else {
            Issue.record("expected findings")
            return
        }
        #expect(newest.slug == "b")
        #expect(more.map(\.slug) == ["a"])

        let one = try Self.list([Spec(slug: "a", date: "2026-11-10", headline: "the cache held"), Spec(slug: "b")])
        let only = LabFinding(slug: "a", threadTitle: "Thread a",
                              question: one.threads[0].question.trimmingCharacters(in: .whitespacesAndNewlines),
                              latest: try #require(one.threads[0].latest))
        #expect(LabFindings.front(one) == .findings(newest: only, more: []))

        // A finding carries its thread's question, so a short answer is read with what it answers.
        var asked = one
        asked.threads[0].question = "  Does the cache survive a restart?\n"
        #expect(LabFindings.newestFirst(asked).first?.question == "Does the cache survive a restart?")
        asked.threads[0].question = "   "
        #expect(LabFindings.newestFirst(asked).first?.question == "")
    }

    /// A result with no headline has nothing to read, and an undated one goes last.
    @Test func aResultWithNoHeadlineIsNotAFindingAndAnUndatedOneGoesLast() throws {
        let doc = try Self.list([
            Spec(slug: "blank", date: "2026-11-21", headline: "  "),
            Spec(slug: "undated", date: nil, headline: "found without a date"),
            Spec(slug: "dated", date: "2026-11-02", headline: "found on a day"),
        ])
        #expect(LabFindings.newestFirst(doc).map(\.slug) == ["dated", "undated"])
    }

    // MARK: - Nothing to show

    /// Before the first read the pane claims nothing.
    @Test func frontWaitsUntilTheListIsRead() {
        #expect(LabFindings.front(nil) == .waiting)
    }

    /// No findings anywhere: one plain sentence, never the walkthrough.
    @Test func noFindingsIsOnePlainSentence() throws {
        let noResults = try Self.list([Spec(slug: "a"), Spec(slug: "b", status: "paused")])
        #expect(LabFindings.front(noResults) == .empty(LabFindings.noneYet))

        // Proposals are all that waits: the sentence says what would start the research.
        let proposalsOnly = try Self.list([Spec(slug: "p", status: "proposed"), Spec(slug: "r", status: "rejected")])
        #expect(LabFindings.front(proposalsOnly) == .empty(LabFindings.noneUntilApproved))
        let proposalBesideResearch = try Self.list([Spec(slug: "p", status: "proposed"), Spec(slug: "a")])
        #expect(LabFindings.front(proposalBesideResearch) == .empty(LabFindings.noneYet))

        let noThreads = try Self.list([])
        #expect(noThreads.threads.isEmpty)
        #expect(LabFindings.front(noThreads) == .empty(LabFindings.noneYet))

        for sentence in [LabFindings.noneYet, LabFindings.noneUntilApproved] {
            #expect(sentence.hasPrefix("No findings yet"))
            #expect(sentence.filter { $0 == "." }.count == 1 && sentence.hasSuffix("."))
            #expect(!sentence.contains(LabListCopy.howItWorks))
        }
    }

    // MARK: - Words

    @Test func sortKeyReadsBothStampForms() {
        #expect(LabFindings.sortKey("2026-11-21T01:11") == "2026-11-21 01:11")
        #expect(LabFindings.sortKey("2026-11-21 01:11") == "2026-11-21 01:11")
        #expect(LabFindings.sortKey("2026-11-21") == "2026-11-21")
        #expect(LabFindings.sortKey(nil) == nil)
        #expect(LabFindings.sortKey("soon") == nil)
        #expect(LabFindings.sortKey("2026-13-45") == nil)
    }

    @Test func dayTextStartsWithACapital() throws {
        var utc = Calendar(identifier: .gregorian)
        utc.timeZone = try #require(TimeZone(secondsFromGMT: 0))
        let now = try #require(utc.date(from: DateComponents(year: 2026, month: 11, day: 21, hour: 15)))
        func text(_ date: String?) -> String {
            let finding = LabFinding(slug: "a", threadTitle: "A", latest: LabLatest(
                kind: "run", id: "x", headline: "it held", verdict: nil, date: date))
            return LabFindings.dayText(finding, now: now, calendar: utc)
        }
        #expect(text("2026-11-21T01:11") == "Today")
        #expect(text("2026-11-20") == "Yesterday")
        #expect(text("2026-11-18") == "3 days ago")
        #expect(text("2026-10-31") == "Oct 31")
        #expect(text(nil) == "Undated")
    }

    /// The key a finding's whole text is kept under moves when the thread has a newer result.
    @Test func keyMovesWithTheThreadsNewestResult() {
        func finding(_ id: String, _ headline: String) -> LabFinding {
            LabFinding(slug: "a", threadTitle: "A",
                       latest: LabLatest(kind: "run", id: id, headline: headline, verdict: nil, date: id))
        }
        #expect(finding("2026-11-21T01:11", "it held").key == finding("2026-11-21T01:11", "it held").key)
        #expect(finding("2026-11-21T01:11", "it held").key != finding("2026-11-22T01:11", "it held").key)
        #expect(finding("2026-11-21T01:11", "it held").key != finding("2026-11-21T01:11", "it broke").key)
    }

    // MARK: - The whole finding

    @Test func aRunsWholeFindingIsItsFoundLine() throws {
        let list = try LabDecode.list(labFixture("lab-list"))
        let doc = try LabDecode.thread(labFixture("lab-thread"))
        let latest = try #require(list.threads[0].latest)
        #expect(latest.kind == "run")
        let detail = try #require(LabFindings.detail(for: latest, in: doc))
        #expect(detail.text == "the length rule disagrees with a manual check on most rewrites; "
                + "the section-hash check is untested.")
        #expect(detail.changed == "opened Q5 · answered Q1 · Q3 still open (E2 planned)")
    }

    /// The page's line isn't cut the way the list's headline is.
    @Test func aRunsWholeFindingKeepsEverySentence() throws {
        var doc = try LabDecode.thread(labFixture("lab-thread"))
        let whole = "The hash caught every rewrite. It also raised two false alarms on pages that only moved a heading."
        doc.timeline = [
            LabTimelineEntry(stamp: "2026-11-22 09:30", tag: "research run",
                             bullets: ["**Did:** ran the hash on the sample.", "**Found:** \(whole)"]),
            LabTimelineEntry(stamp: "2026-11-21 01:11", tag: "research run", bullets: ["**Found:** an older one."]),
        ]
        let latest = LabLatest(kind: "run", id: "2026-11-22T09:30", headline: "The hash caught every rewrite.",
                               verdict: nil, date: "2026-11-22T09:30")
        let detail = try #require(LabFindings.detail(for: latest, in: doc))
        #expect(detail.text == whole)
        // This run wrote no Questions line: nothing is claimed about what it changed.
        #expect(detail.changed == nil)
    }

    @Test func otherKindsReadTheirOwnPlaceOnThePage() throws {
        let doc = try LabDecode.thread(labFixture("lab-thread"))
        func latest(_ kind: String, _ id: String) -> LabLatest {
            LabLatest(kind: kind, id: id, headline: "the list's sentence", verdict: nil, date: "2026-11-20")
        }
        // An answered question: its answer, and which question it settles.
        let question = try #require(LabFindings.detail(for: latest("question", "Q1"), in: doc))
        #expect(question.text == "no: it missed rewrites that kept a page the same size; see [[summary-drift-notes]].")
        #expect(question.changed == "Q1 is answered: Is changed length alone a usable staleness signal?")
        // An experiment: its note.
        let experiment = try #require(LabFindings.detail(for: latest("experiment", "E1"), in: doc))
        #expect(experiment == LabFindingDetail(text: "length rule missed 7 rewrites", changed: nil))
        // A study's result is in its own note, and E2 has no note yet: the list's sentence stays.
        #expect(LabFindings.detail(for: latest("study", "T4"), in: doc) == nil)
        #expect(LabFindings.detail(for: latest("experiment", "E2"), in: doc) == nil)
        #expect(LabFindings.detail(for: latest("question", "Q9"), in: doc) == nil)
        // A run the page's timeline doesn't have, or one that found nothing.
        #expect(LabFindings.detail(for: latest("run", "2026-10-01T08:00"), in: doc) == nil)
        #expect(LabFindings.detail(for: latest("run", "2026-11-20T13:05"), in: doc) == nil)
    }

    @Test func bulletReadsALabelledLine() {
        let entry = LabTimelineEntry(stamp: "2026-11-21 01:11", tag: "research run",
                                     bullets: ["**Did:** read two papers.", "**Found:**   ", "Evidence: a note"])
        #expect(LabFindings.bullet(entry, "Did") == "read two papers.")
        #expect(LabFindings.bullet(entry, "Found") == nil)
        #expect(LabFindings.bullet(entry, "Questions") == nil)
    }

    // MARK: - Reading the newest finding's page once

    private static func service(_ runner: RuleBasedRunner) -> LabService {
        LabService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [], runner: runner,
                   vault: URL(fileURLWithPath: "/tmp/lab-findings-vault"), fileEvents: NoopFS())
    }

    private static func showCalls(_ runner: RuleBasedRunner, _ slug: String) -> Int {
        runner.calls(to: "scoutctl").filter { $0 == LabService.showArguments(slug) }.count
    }

    @Test func theNewestFindingsPageIsReadOnce() async throws {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["lab", "list", "--json"],
                  stdout: String(decoding: try labFixture("lab-list"), as: UTF8.self))
        runner.on(tool: "scoutctl", prefix: ["lab", "show", "summary-drift", "--json"],
                  stdout: String(decoding: try labFixture("lab-thread"), as: UTF8.self))
        let lab = Self.service(runner)
        await lab.refresh()
        let newest = try #require(LabListView.newestFinding(LabFindings.front(lab.list)))
        #expect(newest.slug == "summary-drift")
        // Nothing is shown as the whole finding before the page is read.
        #expect(lab.detail(for: newest) == nil)

        await lab.loadFindingDetail(newest)
        await lab.loadFindingDetail(newest)
        #expect(Self.showCalls(runner, "summary-drift") == 1)
        #expect(lab.detail(for: newest)?.text
                == "the length rule disagrees with a manual check on most rewrites; the section-hash check is untested.")

        // A newer result in the thread is a new finding: its page is read, once.
        var later = newest.latest
        later.id = "2026-11-22T09:30"
        later.date = "2026-11-22T09:30"
        let next = LabFinding(slug: newest.slug, threadTitle: newest.threadTitle, latest: later)
        #expect(lab.detail(for: next) == nil)
        await lab.loadFindingDetail(next)
        await lab.loadFindingDetail(next)
        #expect(Self.showCalls(runner, "summary-drift") == 2)
        // The page has no run at that minute, so the list's sentence stays; the old text isn't shown for it.
        #expect(lab.detail(for: next) == nil)
        #expect(lab.detail(for: newest) == nil)
    }

    /// Reading the page for the findings pane isn't opening the thread: Scout's replies stay unseen.
    @Test func readingAFindingDoesNotMarkTheThreadSeen() async throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("lab-findings-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let runner = RuleBasedRunner()
        runner.on(tool: "false", prefix: ["lab", "list", "--json"],
                  stdout: String(decoding: try labFixture("lab-list"), as: UTF8.self))
        runner.on(tool: "false", prefix: ["lab", "show", "summary-drift", "--json"],
                  stdout: String(decoding: try labFixture("lab-thread"), as: UTF8.self))
        let suite = "scout.tests.lab-findings.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let state = AppState(configuration: .testing(scoutDirectory: root, runner: runner, defaults: defaults))
        await state.labService.refresh()
        let newest = try #require(LabListView.newestFinding(LabFindings.front(state.labService.list)))
        await state.labService.loadFindingDetail(newest)
        #expect(state.labService.detail(for: newest) != nil)
        #expect(state.labSeen.newestSeen("summary-drift") == nil)
    }

    @Test func aFailedFindingReadIsTriedAgain() async throws {
        let runner = RuleBasedRunner()
        let thread = try labFixture("lab-thread")
        let attempts = Counter()
        let show = LabService.showArguments("summary-drift")
        runner.on({ _, args in args == show }) { _, _, _ in
            attempts.increment() == 1
                ? ProcessResult(exitCode: 1, stdout: Data(), stderr: Data("Error: lab lock busy\n".utf8))
                : ProcessResult(exitCode: 0, stdout: thread, stderr: Data())
        }
        let lab = Self.service(runner)
        let list = try LabDecode.list(labFixture("lab-list"))
        let newest = try #require(LabListView.newestFinding(LabFindings.front(list)))
        await lab.loadFindingDetail(newest)
        #expect(lab.detail(for: newest) == nil)
        await lab.loadFindingDetail(newest)
        #expect(lab.detail(for: newest) != nil)
        #expect(attempts.value == 2)
    }

    // MARK: - Reading each proposal's day once

    @Test func eachProposalsDayIsReadOnce() async throws {
        var page = try #require(JSONSerialization.jsonObject(with: labFixture("lab-thread")) as? [String: Any])
        var timeline = try #require(page["timeline"] as? [[String: Any]])
        timeline.append(["stamp": "2026-11-19 08:30", "tag": "proposal", "bullets": ["**Proposed:** a question"]])
        page["timeline"] = timeline
        let proposed = String(decoding: try JSONSerialization.data(withJSONObject: page), as: UTF8.self)

        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["lab", "show", "dated", "--json"], stdout: proposed)
        // A page whose timeline doesn't say when: read once too, and shown with no day.
        runner.on(tool: "scoutctl", prefix: ["lab", "show", "undated", "--json"],
                  stdout: String(decoding: try labFixture("lab-thread"), as: UTF8.self))
        runner.on(tool: "scoutctl", prefix: ["lab", "show", "busy", "--json"], stderr: "Error: lab lock busy\n", exit: 1)
        let lab = Self.service(runner)
        #expect(lab.proposedDays.isEmpty)

        await lab.loadProposedDays(["dated", "undated", "busy"])
        await lab.loadProposedDays(["dated", "undated", "busy"])
        #expect(lab.proposedDays == ["dated": "2026-11-19 08:30", "undated": ""])
        #expect(Self.showCalls(runner, "dated") == 1)
        #expect(Self.showCalls(runner, "undated") == 1)
        // A page that couldn't be read is tried again on the next call.
        #expect(Self.showCalls(runner, "busy") == 2)

        let counts = LabCounts(open: 4, answered: 0, dropped: 0, raised7d: 4)
        #expect(LabListModel.proposalLine(counts, proposedDay: lab.proposedDays["dated"])
                == "Proposed Nov 19 · starts with 4 questions")
        #expect(LabListModel.proposalLine(counts, proposedDay: lab.proposedDays["undated"])
                == "Proposed · starts with 4 questions")
    }

    // MARK: - The pane

    @Test func newestFindingIsThePanesFirst() throws {
        let doc = try Self.list([Spec(slug: "a", date: "2026-11-10", headline: "the cache held")])
        #expect(LabListView.newestFinding(LabFindings.front(doc))?.slug == "a")
        #expect(LabListView.newestFinding(.waiting) == nil)
        #expect(LabListView.newestFinding(.empty(LabFindings.noneYet)) == nil)
    }

    /// The pane draws in every state: waiting, the sentence, and findings with and without
    /// the newest one's whole text, a verdict and more findings under it.
    @Test func rendersThePaneInEveryState() throws {
        let doc = try Self.list([
            Spec(slug: "a", date: "2026-11-10", headline: "the cache held"),
            Spec(slug: "b", date: "2026-11-21T01:11", headline: "the hash caught every rewrite"),
            Spec(slug: "c", date: nil, headline: "found without a date"),
        ])
        var withVerdict = doc
        withVerdict.threads[1].latest?.verdict = "PASS"
        let detail = LabFindingDetail(text: "The hash caught every rewrite; see [[summary-drift-notes]].",
                                      changed: "opened Q5 · answered Q1")
        let fronts: [LabFindingsFront] = [
            .waiting,
            .empty(LabFindings.noneYet),
            .empty(LabFindings.noneUntilApproved),
            LabFindings.front(doc),
            LabFindings.front(withVerdict),
            LabFindings.front(try Self.list([Spec(slug: "a", date: "2026-11-10", headline: "the cache held")])),
        ]
        for front in fronts {
            for shown in [nil, detail, LabFindingDetail(text: "Only the finding.", changed: nil)] as [LabFindingDetail?] {
                ViewHost.render(LabFindingsPane(front: front, newestDetail: shown, open: { _ in }))
            }
        }
    }

    /// The page with no thread chosen: findings from the list, an empty Lab, and a Lab of proposals.
    @Test func rendersTheLabWithNoThreadChosen() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        var proposals = try #require(JSONSerialization.jsonObject(with: labFixture("lab-list")) as? [String: Any])
        var threads = try #require(proposals["threads"] as? [[String: Any]])
        threads[0]["status"] = "proposed"
        threads[0]["latest"] = NSNull()
        proposals["threads"] = threads
        let emptyList = Data(#"{"schema_version":1,"threads":[],"needs_you":{"proposals":0,"close_proposals":0}}"#.utf8)
        let lists = [try labFixture("lab-list"), emptyList, try JSONSerialization.data(withJSONObject: proposals)]
        for data in lists {
            let lab = LabService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                                 runner: StubRunner(result: ProcessResult(exitCode: 0, stdout: data, stderr: Data())),
                                 vault: vault.root, fileEvents: NoopFS())
            await lab.refresh()
            #expect(lab.availability == .ready)
            ViewHost.render(LabListView().environmentObject(lab).environmentObject(vault.state)
                .environmentObject(vault.state.vaultUndo)
                .environmentObject(vault.state.knowledgeBaseService)
                .environmentObject(vault.state.knowledgeBaseWriterBox))
        }
    }

    /// The verdict pill's tones, shared by the thread page's results and the findings pane.
    @Test func verdictTones() {
        // `DS.PillTone` has a case with a payload, so it is matched, not compared.
        func name(_ verdict: String?) -> String {
            switch LabChangeRow.tone(for: verdict) {
            case .ok: return "ok"
            case .err: return "err"
            case .warn: return "warn"
            case .neutral: return "neutral"
            default: return "other"
            }
        }
        #expect(name("PASS") == "ok")
        #expect(name("FAIL") == "err")
        #expect(name("KILL") == "err")
        #expect(name("MIXED") == "warn")
        #expect(name("INCONCLUSIVE") == "neutral")
        #expect(name(nil) == "neutral")
    }
}

/// A thread-safe call counter for a runner's responder.
private final class Counter: @unchecked Sendable {
    private let lock = NSLock()
    private var count = 0

    /// Adds one and returns the new count.
    @discardableResult
    func increment() -> Int {
        lock.withLock { count += 1; return count }
    }

    var value: Int { lock.withLock { count } }
}
