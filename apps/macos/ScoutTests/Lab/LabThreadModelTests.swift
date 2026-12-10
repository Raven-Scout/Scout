import Testing
import Foundation
@testable import Scout

@Suite("Lab thread model")
struct LabThreadModelTests {
    private static func fixture(_ name: String) throws -> Data {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: name, withExtension: "json"))
        return try Data(contentsOf: url)
    }

    private static func thread() throws -> LabThreadDocument {
        try LabDecode.thread(fixture("lab-thread"))
    }

    private static func summary() throws -> LabThreadSummary {
        try #require(LabDecode.list(fixture("lab-list")).threads.first)
    }

    private static func experiment(_ eid: String) throws -> LabExperiment {
        try #require(thread().experiments.first { $0.eid == eid })
    }

    // MARK: - Header and verbs

    @Test func headerText() throws {
        let doc = try Self.thread()
        // The fixture's `last_run` is "2026-11-21T01:11".
        #expect(LabThreadModel.header(doc, summary: try Self.summary()) == "Active · last Nov 21 01:11")
        #expect(LabThreadModel.header(doc, summary: nil) == "Active")

        var noRun = try Self.summary()
        noRun.lastRun = nil
        #expect(LabThreadModel.header(doc, summary: noRun) == "Active")

        // Both stamp forms read the same, and one the app can't read is shown as written.
        #expect(LabThreadModel.stampText("2026-11-21 13:00") == "Nov 21 13:00")
        #expect(LabThreadModel.stampText("2026-11-21T13:00") == "Nov 21 13:00")
        #expect(LabThreadModel.stampText("soon") == "soon")
    }

    @Test func verbsByStatus() {
        #expect(LabThreadModel.verbs(for: "proposed") == [.approve, .edit, .reject])
        #expect(LabThreadModel.verbs(for: "active") == [.pause, .close])
        #expect(LabThreadModel.verbs(for: "paused") == [.resume, .close])
        #expect(LabThreadModel.verbs(for: "closed") == [.reopen])
        #expect(LabThreadModel.verbs(for: "rejected") == [.reopen])
        // The titles are the owner's words, capitalized.
        #expect(LabVerb.approve.title == "Approve")
        #expect(LabVerb.veto.title == "Veto")
        #expect(LabVerb.comment.title == "Comment")
    }

    // MARK: - Experiments

    @Test func experimentLines() throws {
        let e2 = try Self.experiment("E2")
        #expect(LabThreadModel.experimentLine(e2, detail: nil) == "planned, runs after Nov 21 13:00")

        var running = e2
        running.status = "running"
        running.when = "started 2026-11-21 13:05"
        let detached = LabRunningDetail(eid: "E2", detached: true, elapsed: "2h10m", deadline: "12h00m", finished: false)
        #expect(LabThreadModel.experimentLine(running, detail: detached) == "running, 2h10m of 12h00m")

        var finished = detached
        finished.finished = true
        #expect(LabThreadModel.experimentLine(running, detail: finished) == "finished, waiting for the next research run")

        let attached = LabRunningDetail(eid: "E2", detached: false, elapsed: nil, deadline: nil, finished: nil)
        // The start stamp reads like the planned line's; one the app can't read stays as written.
        #expect(LabThreadModel.experimentLine(running, detail: attached) == "running, started Nov 21 13:05")
        running.when = "started 2026-11-21T13:05"
        #expect(LabThreadModel.experimentLine(running, detail: nil) == "running, started Nov 21 13:05")
        running.when = "started soon"
        #expect(LabThreadModel.experimentLine(running, detail: attached) == "running, started soon")

        let e1 = try Self.experiment("E1")
        #expect(LabThreadModel.experimentLine(e1, detail: nil) == "done 2026-11-20 — length rule missed 7 rewrites")
        var noNote = e1
        noNote.note = nil
        #expect(LabThreadModel.experimentLine(noNote, detail: nil) == "done 2026-11-20")
    }

    /// Spec section 8: "cap $1.00 · targets Q3" under a planned or running experiment.
    @Test func experimentTermsLine() throws {
        let e2 = try Self.experiment("E2")  // planned, cost_cap_usd 1.0, questions [Q3]
        #expect(LabThreadModel.experimentTerms(e2) == "cap $1.00 · targets Q3")

        var running = e2
        running.status = "running"
        running.frontmatter?.costCapUsd = 0.5
        running.frontmatter?.questions = ["Q3", "Q5"]
        #expect(LabThreadModel.experimentTerms(running) == "cap $0.50 · targets Q3, Q5")

        var capOnly = e2
        capOnly.frontmatter?.questions = []
        #expect(LabThreadModel.experimentTerms(capOnly) == "cap $1.00")
        var targetsOnly = e2
        targetsOnly.frontmatter?.costCapUsd = nil
        #expect(LabThreadModel.experimentTerms(targetsOnly) == "targets Q3")
        var bare = e2
        bare.frontmatter = nil
        #expect(LabThreadModel.experimentTerms(bare) == nil)

        // A finished experiment's line says what happened; its budget is history.
        #expect(LabThreadModel.experimentTerms(try Self.experiment("E1")) == nil)
    }

    @Test func privateThreadsReadLikeKBNotes() {
        let path = "knowledge-base/lab/t/t.md"
        #expect(LabThreadModel.isPrivate(visibility: "private", path: path))
        #expect(!LabThreadModel.isPrivate(visibility: "normal", path: path))
        // An odd value reads as private, as the engine and the KB tree read it.
        #expect(LabThreadModel.isPrivate(visibility: "Secret", path: path))
        #expect(LabThreadModel.privatePill == "Private")
    }

    @Test func experimentActions() throws {
        let planned = try Self.experiment("E2")
        #expect(LabThreadModel.experimentActions(planned, threadStatus: "active", detail: nil) == [.veto, .open, .comment])
        #expect(LabThreadModel.experimentActions(planned, threadStatus: "paused", detail: nil) == [.veto, .open, .comment])

        var running = planned
        running.status = "running"
        let detached = LabRunningDetail(eid: "E2", detached: true, elapsed: "2h10m", deadline: "12h00m", finished: false)
        #expect(LabThreadModel.experimentActions(running, threadStatus: "active", detail: detached)
                == [.veto, .stop, .open, .comment])

        var finished = detached
        finished.finished = true
        #expect(LabThreadModel.experimentActions(running, threadStatus: "active", detail: finished)
                == [.veto, .open, .comment])

        let attached = LabRunningDetail(eid: "E2", detached: false, elapsed: nil, deadline: nil, finished: nil)
        #expect(LabThreadModel.experimentActions(running, threadStatus: "active", detail: attached) == [.veto, .open, .comment])

        #expect(LabThreadModel.experimentActions(planned, threadStatus: "closed", detail: nil) == [.open, .comment])

        let done = try Self.experiment("E1")
        #expect(LabThreadModel.experimentActions(done, threadStatus: "active", detail: nil) == [.open, .comment])

        // The engine refuses every comment on a rejected thread (ruling R5).
        #expect(LabThreadModel.experimentActions(planned, threadStatus: "rejected", detail: nil) == [.open])
        #expect(LabThreadModel.experimentActions(done, threadStatus: "rejected", detail: nil) == [.open])
    }

    /// The engine refuses comments on a rejected thread until it is reopened (ruling R5).
    @Test func canCommentUnlessRejected() {
        #expect(LabThreadModel.canComment(status: "proposed"))
        #expect(LabThreadModel.canComment(status: "active"))
        #expect(LabThreadModel.canComment(status: "paused"))
        #expect(LabThreadModel.canComment(status: "closed"))
        #expect(!LabThreadModel.canComment(status: "rejected"))
    }

    @Test func runningDetailIsFoundByEID() throws {
        var summary = try Self.summary()
        let detail = LabRunningDetail(eid: "E2", detached: true, elapsed: "1h", deadline: "2h", finished: false)
        summary.experiments.runningDetail = [detail]
        #expect(LabThreadModel.detail(for: "E2", in: summary) == detail)
        #expect(LabThreadModel.detail(for: "E1", in: summary) == nil)
        #expect(LabThreadModel.detail(for: "E2", in: nil) == nil)
    }

    @Test func privateExperimentsLine() {
        #expect(LabThreadModel.privateExperimentsLine(1) == "1 private experiment not shown")
        #expect(LabThreadModel.privateExperimentsLine(3) == "3 private experiments not shown")
    }

    // MARK: - Questions

    @Test func questionHeadings() throws {
        let doc = try Self.thread()
        // Q3 and Q5 open; Q1 answered, Q2 dropped.
        #expect(LabThreadModel.openQuestionsTitle(doc) == "Open questions (2 of 4 open)")
        #expect(LabThreadModel.answeredTitle(doc) == "Answered (1) · Dropped (1)")
        // E2 targets Q3; nothing targets Q5.
        #expect(LabThreadModel.experimentIDs(targeting: "Q3", in: doc) == ["E2"])
        #expect(LabThreadModel.experimentIDs(targeting: "Q5", in: doc).isEmpty)
        // Q3 has one Scout reply, Q5 none.
        #expect(LabThreadModel.replyCount(doc.open[0].comments) == 1)
        #expect(LabThreadModel.replyCount(doc.open[1].comments) == 0)

        // A thread with no questions at all has no section to head.
        var none = doc
        none.open = []
        none.answered = []
        #expect(LabThreadModel.openQuestionsTitle(none) == nil)
        none.answered = [doc.answered[0]]
        #expect(LabThreadModel.openQuestionsTitle(none) == "Open questions (0 of 1 open)")
    }

    @Test func closedQuestionLine() throws {
        let doc = try Self.thread()
        #expect(LabThreadModel.closedQuestionLine(doc.answered[1]) == "dropped 2026-11-21 — owner: not relevant")
        var bare = doc.answered[0]
        bare.when = ""
        bare.note = nil
        // No trailing space when the engine gives no date.
        #expect(LabThreadModel.closedQuestionLine(bare) == "answered")
        bare.note = "no"
        #expect(LabThreadModel.closedQuestionLine(bare) == "answered — no")
    }

    // MARK: - Timeline

    @Test func timelineLineStripsLabels() {
        let entry = LabTimelineEntry(stamp: "2026-11-21 01:11", tag: "research run",
                                     bullets: ["**Did:** drafted E2", "**Found:** …"])
        #expect(LabThreadModel.timelineLine(entry) == "research run — drafted E2")
        let bare = LabTimelineEntry(stamp: "2026-11-20 13:05", tag: "owner", bullets: [])
        #expect(LabThreadModel.timelineLine(bare) == "owner")
    }

    @Test func timelineIsNewestFirst() throws {
        var doc = try Self.thread()
        doc.timeline.reverse()
        #expect(LabThreadModel.timelineNewestFirst(doc).map(\.stamp) == ["2026-11-21 01:11", "2026-11-20 13:05"])

        // Both stamp forms on one date sort by time: as raw strings "T" sorts after " ".
        doc.timeline = [
            LabTimelineEntry(stamp: "2026-11-21T09:00", tag: "owner", bullets: []),
            LabTimelineEntry(stamp: "2026-11-21 13:00", tag: "research run", bullets: []),
            LabTimelineEntry(stamp: "2026-11-21T14:30", tag: "owner", bullets: []),
        ]
        #expect(LabThreadModel.timelineNewestFirst(doc).map(\.stamp)
                == ["2026-11-21T14:30", "2026-11-21 13:00", "2026-11-21T09:00"])
    }

    // MARK: - Replies and seen

    @Test func newestReplyFindsNestedReplies() throws {
        var doc = try Self.thread()
        // Every Scout reply in the fixture is stamped "2026-11-21 01:11".
        #expect(LabThreadModel.newestReply(doc) == "2026-11-21 01:11")

        // A later one two levels down, under an experiment's comment, wins.
        let nested = LabComment(author: "scout", text: "Ran it.", stamp: "2026-11-22 09:30", line: 50, replies: [])
        let owner = LabComment(author: "alex", text: "and the rest?", stamp: nil, line: 49, replies: [nested])
        let top = LabComment(author: "alex", text: "how did it go?", stamp: nil, line: 48,
                             replies: [LabComment(author: "scout", text: "Started.", stamp: "2026-11-22 08:00",
                                                  line: 48, replies: [owner])])
        doc.experiments[0].comments = [top]
        #expect(LabThreadModel.newestReply(doc) == "2026-11-22 09:30")

        doc.comments = []
        doc.open = []
        doc.answered = []
        doc.experiments = []
        #expect(LabThreadModel.newestReply(doc) == nil)
    }

    /// Scout replies with no stamp still count as replies: the page records "" as seen,
    /// so they clear. A stamped reply anywhere wins over them.
    @Test func unstampedRepliesHaveAnEmptyNewest() throws {
        var doc = try Self.thread()
        doc.open = []
        doc.answered = []
        doc.experiments = []
        let unstamped = LabComment(author: "scout", text: "Noted.", stamp: nil, line: 3, replies: [])
        doc.comments = [LabComment(author: "alex", text: "and?", stamp: nil, line: 2, replies: [unstamped])]
        #expect(LabThreadModel.newestReply(doc) == "")

        let stamped = LabComment(author: "scout", text: "Ran it.", stamp: "2026-11-22 09:30", line: 5, replies: [])
        doc.comments.append(LabComment(author: "alex", text: "now?", stamp: nil, line: 4, replies: [stamped]))
        #expect(LabThreadModel.newestReply(doc) == "2026-11-22 09:30")
    }

    @Test func unansweredCommentIsWaiting() throws {
        let doc = try Self.thread()
        // The thread-level `alex` comment has Scout's reply.
        #expect(LabThreadModel.isWaiting(doc.comments[0]) == false)
        // Q3's second `alex` comment has none.
        #expect(doc.open[0].comments[1].author == "alex")
        #expect(LabThreadModel.isWaiting(doc.open[0].comments[1]) == true)
        // Scout's own reply never waits.
        #expect(LabThreadModel.isWaiting(doc.comments[0].replies[0]) == false)
        let lone = LabComment(author: "alex", text: "anything?", stamp: nil, line: 1, replies: [])
        #expect(LabThreadModel.isWaiting(lone) == true)
    }

    /// Research runs answer comments only in active and paused threads (ruling R6).
    @Test func waitingLineFollowsTheThreadStatus() {
        #expect(LabThreadModel.waitingLine(status: "active") == "Waiting for the next research run")
        #expect(LabThreadModel.waitingLine(status: "paused") == "Waiting for the next research run")
        #expect(LabThreadModel.waitingLine(status: "proposed") == "Scout answers once you approve this thread")
        #expect(LabThreadModel.waitingLine(status: "closed") == "Scout answers if you reopen this thread")
        #expect(LabThreadModel.waitingLine(status: "rejected") == nil)
    }

    /// What a comment row shows under a comment: a rejected thread's old unanswered
    /// comment shows no waiting line, and an answered one never does.
    @Test func waitingNoteUnderAComment() throws {
        let doc = try Self.thread()
        let unanswered = doc.open[0].comments[1]
        let answered = doc.comments[0]
        #expect(LabThreadModel.waitingNote(unanswered, status: "active") == LabThreadModel.waiting)
        #expect(LabThreadModel.waitingNote(unanswered, status: "closed") == "Scout answers if you reopen this thread")
        #expect(LabThreadModel.waitingNote(unanswered, status: "rejected") == nil)
        #expect(LabThreadModel.waitingNote(answered, status: "active") == nil)
    }

    // MARK: - Copy and problems

    @Test func goneAndProblemCopy() {
        // The owner reads private threads too: a thread can't vanish by being made private.
        #expect(LabThreadModel.goneMessage == "This thread is gone. It may have been renamed or removed.")
        #expect(!LabThreadModel.goneMessage.contains("private"))
        #expect(LabThreadModel.formatProblem
                == "This thread doesn't match the lab format. Scout's lint names each line below.")
        #expect(LabThreadModel.waiting == "Waiting for the next research run")
        #expect(LabThreadModel.problemLine(LabProblem(line: 12, message: "missing status")) == "line 12: missing status")
    }

    /// The banner's lines: each lint problem, then the list row's `error` for a thread the
    /// engine couldn't summarize. No lines means no banner.
    @Test func problemLinesIncludeTheRowError() throws {
        var doc = try Self.thread()
        var summary = try Self.summary()
        #expect(LabThreadModel.problemLines(doc, summary: summary).isEmpty)
        #expect(LabThreadModel.problemLines(doc, summary: nil).isEmpty)

        summary.error = "cannot summarize this thread: ValueError: bad date"
        #expect(LabThreadModel.problemLines(doc, summary: summary) == ["cannot summarize this thread: ValueError: bad date"])

        doc.problems = [LabProblem(line: 12, message: "missing status")]
        #expect(LabThreadModel.problemLines(doc, summary: summary)
                == ["line 12: missing status", "cannot summarize this thread: ValueError: bad date"])
        summary.error = nil
        #expect(LabThreadModel.problemLines(doc, summary: summary) == ["line 12: missing status"])
    }

    @Test func aProblemThreadKeepsItsVerbs() throws {
        var doc = try Self.thread()
        doc.problems = [LabProblem(line: 12, message: "missing status")]
        #expect(LabThreadModel.verbs(for: doc.status) == [.pause, .close])
        #expect(LabThreadModel.verbs(for: "active") == [.pause, .close])
    }

    // MARK: - Where it stands and the latest results

    private static var utc: Calendar {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(secondsFromGMT: 0)!
        return c
    }

    /// 2026-11-21 15:30 UTC.
    private static var now: Date {
        utc.date(from: DateComponents(year: 2026, month: 11, day: 21, hour: 15, minute: 30))!
    }

    private static func item(_ kind: String, _ id: String, title: String = "Title") -> LabFeedItem {
        LabFeedItem(kind: kind, id: id, title: title, headline: "h", verdict: nil, date: nil, ref: nil)
    }

    @Test func standingLineCountsResultsSince() {
        func line(_ asOf: String?, _ n: Int) -> String {
            LabThreadModel.standingLine(LabStanding(text: "t", asOf: asOf, resultsSince: n),
                                        now: Self.now, calendar: Self.utc)
        }
        #expect(line("2026-11-18", 0) == "written 3 days ago · no results since")
        #expect(line("2026-11-18", 1) == "written 3 days ago · 1 result since")
        #expect(line("2026-11-18", 2) == "written 3 days ago · 2 results since")
        #expect(line("2026-11-21", 2) == "written today · 2 results since")
        #expect(line("2026-11-18T09:00", 2) == "written 3 days ago · 2 results since")
    }

    @Test func standingLineWithoutADateIsUndated() {
        func line(_ asOf: String?, _ n: Int) -> String {
            LabThreadModel.standingLine(LabStanding(text: "t", asOf: asOf, resultsSince: n),
                                        now: Self.now, calendar: Self.utc)
        }
        #expect(line(nil, 2) == "undated · 2 results since")
        #expect(line(nil, 1) == "undated · 1 result since")
        #expect(line(nil, 0) == "undated · no results since")
        // An unreadable date reads the same way.
        #expect(line("soon", 2) == "undated · 2 results since")
    }

    @Test func feedSplitShowsTheNewestEight() {
        let items = (1...11).map { Self.item("study", "T\($0)") }
        var doc = (try? Self.thread())!
        doc.feed = items
        let split = LabThreadModel.feedSplit(doc)
        #expect(LabThreadModel.latestShown == 8)
        #expect(split.shown == Array(items.prefix(8)))
        #expect(split.older == Array(items.suffix(3)))

        doc.feed = Array(items.prefix(3))
        #expect(LabThreadModel.feedSplit(doc).shown.count == 3)
        #expect(LabThreadModel.feedSplit(doc).older.isEmpty)
        doc.feed = []
        #expect(LabThreadModel.feedSplit(doc).shown.isEmpty)
    }

    @Test func feedLabelByKind() {
        #expect(LabThreadModel.feedLabel(Self.item("study", "T3", title: "A study")) == "T3 · A study")
        #expect(LabThreadModel.feedLabel(Self.item("experiment", "E2", title: "An experiment")) == "E2 · An experiment")
        #expect(LabThreadModel.feedLabel(Self.item("question", "Q5", title: "Why?")) == "Q5 answered · Why?")
        #expect(LabThreadModel.feedLabel(Self.item("run", "2026-11-21T01:11", title: "Looked")) == "Run · Looked")
    }

    @Test func noteNameDropsTheExtension() {
        #expect(LabThreadModel.noteName("research/threads/a-thread/t3-study.md") == "t3-study")
        #expect(LabThreadModel.noteName("t3-study.md") == "t3-study")
        #expect(LabThreadModel.noteName("t3-study") == "t3-study")
        #expect(LabThreadModel.noteName("dir/archive.md.md") == "archive.md")
    }

    @Test func startedLineReadsTheDay() {
        #expect(LabThreadModel.startedLine("2026-11-21") == "started Nov 21")
        #expect(LabThreadModel.startedLine("2026-11-21T13:05") == "started Nov 21")
        #expect(LabThreadModel.startedLine(nil) == "started")
        #expect(LabThreadModel.startedLine("soon") == "started")
    }

    @Test func latestCopy() {
        #expect(LabThreadCopy.standing == "Where it stands")
        #expect(LabThreadCopy.latest == "Latest results")
        #expect(LabThreadCopy.running == "running")
        #expect(LabThreadCopy.undated == "undated")
    }
}
