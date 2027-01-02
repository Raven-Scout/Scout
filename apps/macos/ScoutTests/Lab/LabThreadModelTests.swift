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
        // The fixture's `last_run` is "2026-11-21T01:11": the day it was last worked on.
        #expect(LabThreadModel.header(doc, summary: try Self.summary()) == "Active · last worked on Nov 21")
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
        // A proposal has no Edit: it is changed by commenting on it.
        #expect(LabThreadModel.verbs(for: "proposed") == [.approve, .reject])
        #expect(LabThreadModel.verbs(for: "active") == [.pause, .close])
        #expect(LabThreadModel.verbs(for: "paused") == [.resume, .close])
        #expect(LabThreadModel.verbs(for: "closed") == [.reopen])
        #expect(LabThreadModel.verbs(for: "rejected") == [.reopen])
        // The titles are the owner's words, capitalized; the engine's reject reads Decline.
        #expect(LabVerb.approve.title == "Approve")
        #expect(LabVerb.reject.title == "Decline")
        #expect(LabVerb.veto.title == "Veto")
        #expect(LabVerb.comment.title == "Comment")
        #expect(!LabThreadModel.proposalHint.isEmpty)
    }

    /// A proposal's yes and no are buttons; the rare verbs sit in the ⋯ menu.
    @Test func headerButtonsAndMenu() {
        #expect(LabThreadModel.headerButtons(for: "proposed") == [.approve, .reject])
        #expect(LabThreadModel.menuVerbs(for: "proposed").isEmpty)
        for status in ["active", "paused", "closed", "rejected"] {
            #expect(LabThreadModel.headerButtons(for: status).isEmpty, "\(status)")
            #expect(LabThreadModel.menuVerbs(for: status) == LabThreadModel.verbs(for: status), "\(status)")
        }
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

    /// An experiment's line has no Comment: the thread's one composer can be pointed at it.
    @Test func experimentActions() throws {
        let planned = try Self.experiment("E2")
        #expect(LabThreadModel.experimentActions(planned, threadStatus: "active", detail: nil) == [.veto, .open])
        #expect(LabThreadModel.experimentActions(planned, threadStatus: "paused", detail: nil) == [.veto, .open])

        var running = planned
        running.status = "running"
        let detached = LabRunningDetail(eid: "E2", detached: true, elapsed: "2h10m", deadline: "12h00m", finished: false)
        #expect(LabThreadModel.experimentActions(running, threadStatus: "active", detail: detached)
                == [.veto, .stop, .open])

        var finished = detached
        finished.finished = true
        #expect(LabThreadModel.experimentActions(running, threadStatus: "active", detail: finished) == [.veto, .open])

        let attached = LabRunningDetail(eid: "E2", detached: false, elapsed: nil, deadline: nil, finished: nil)
        #expect(LabThreadModel.experimentActions(running, threadStatus: "active", detail: attached) == [.veto, .open])

        #expect(LabThreadModel.experimentActions(planned, threadStatus: "closed", detail: nil) == [.open])

        let done = try Self.experiment("E1")
        #expect(LabThreadModel.experimentActions(done, threadStatus: "active", detail: nil) == [.open])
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
        #expect(LabThreadModel.openQuestionsTitle(doc) == "Still open (2)")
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
        #expect(LabThreadModel.openQuestionsTitle(none) == "Still open (0)")
        // A zero part is left out of the closed questions' title.
        #expect(LabThreadModel.answeredTitle(none) == "Answered (1)")
        none.answered = [doc.answered[1]]
        #expect(LabThreadModel.answeredTitle(none) == "Dropped (1)")
    }

    /// The marks on a question row, in words.
    @Test func questionMarksAreWords() {
        #expect(LabQuestionRow.marks(experimentIDs: ["E2"], replies: 1) == "experiment E2 · 1 reply from Scout")
        #expect(LabQuestionRow.marks(experimentIDs: ["E2", "E3"], replies: 2) == "experiments E2, E3 · 2 replies from Scout")
        #expect(LabQuestionRow.marks(experimentIDs: [], replies: 0) == "")
        #expect(LabQuestionRow.marks(experimentIDs: [], replies: 3) == "3 replies from Scout")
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

    @Test func timelineEntriesReadAsWords() {
        let entry = LabTimelineEntry(stamp: "2026-11-21 01:11", tag: "research run",
                                     bullets: ["**Did:** drafted E2", "**Found:** the hash held"])
        #expect(LabThreadModel.entryText(entry) == "drafted E2")
        #expect(LabThreadModel.changeLine(entry)
                == LabChangeLine(date: "2026-11-21 01:11", label: "Research run: drafted E2",
                                 headline: "the hash held", verdict: nil, ref: nil))
        let bare = LabTimelineEntry(stamp: "2026-11-20 13:05", tag: "owner", bullets: [])
        #expect(LabThreadModel.entryText(bare) == nil)
        let other = LabTimelineEntry(stamp: "2026-11-22 08:00", tag: "scout", bullets: ["Suggested closing the thread."])
        #expect(LabThreadModel.changeLine(other).label == "Scout: Suggested closing the thread.")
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
        // One plain line; the engine's numbered list sits behind "Technical details".
        #expect(LabThreadModel.formatProblem == "Part of this thread could not be read.")
        #expect(!LabThreadModel.formatProblem.contains("lint"))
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

    @Test func changesSplitShowsTheNewestEight() {
        let lines = (1...11).map {
            LabChangeLine(date: nil, label: "Study T\($0)", headline: nil, verdict: nil, ref: nil)
        }
        let split = LabThreadModel.changesSplit(lines)
        #expect(LabThreadModel.latestShown == 8)
        #expect(split.shown == Array(lines.prefix(8)))
        #expect(split.older == Array(lines.suffix(3)))
        #expect(LabThreadModel.changesSplit(Array(lines.prefix(3))).older.isEmpty)
        #expect(LabThreadModel.changesSplit([]).shown.isEmpty)
    }

    /// Results are said in words, not internal labels.
    @Test func feedLabelByKind() {
        #expect(LabThreadModel.feedLabel(Self.item("study", "T3", title: "A study")) == "Study T3: A study")
        #expect(LabThreadModel.feedLabel(Self.item("experiment", "E2", title: "An experiment")) == "Experiment E2: An experiment")
        #expect(LabThreadModel.feedLabel(Self.item("question", "Q5", title: "Why?")) == "Answered Q5: Why?")
        #expect(LabThreadModel.feedLabel(Self.item("run", "2026-11-21T01:11", title: "Looked")) == "Research run: Looked")
        #expect(LabThreadModel.feedLabel(Self.item("run", "2026-11-21T01:11", title: " ")) == "Research run")
        let prereg = LabRunningItem(kind: "prereg", id: "T3", title: "A survey", since: nil, ref: nil)
        #expect(LabThreadModel.runningLabel(prereg) == "Planned study T3: A survey")
    }

    // MARK: - What changed

    /// Results and timeline as one list, newest first: the run already in the results isn't
    /// listed twice, and the owner's approval goes to the history line instead.
    @Test func whatChangedMergesNewestFirstWithNoDuplicates() throws {
        let doc = try Self.thread()
        let lines = LabThreadModel.whatChanged(doc)
        #expect(lines.map(\.label) == [
            "Study T4: Private follow-up on rewritten pages",
            "Research run: went through the rewritten-pages export; drafted E2.",
            "Study T1: Length rule on rewritten pages",
            "Experiment E1: Length rule on rewritten pages",
            "Answered Q1: Is changed length alone a usable staleness signal?",
        ])
        #expect(lines.first?.verdict == "PASS")
        #expect(lines.filter { $0.label.hasPrefix("Research run") }.count == 1)
        #expect(!lines.contains { $0.label.hasPrefix("Owner") })
    }

    @Test func whatChangedSortsTimelineEntriesAmongResults() throws {
        var doc = try Self.thread()
        doc.feed.reverse()
        // A result listed twice shows once.
        doc.feed.append(doc.feed[0])
        doc.timeline += [
            LabTimelineEntry(stamp: "2026-11-23 08:00", tag: "scout", bullets: ["Suggested closing the thread."]),
            LabTimelineEntry(stamp: "2026-11-19T10:00", tag: "research run",
                             bullets: ["**Did:** read two papers", "**Found:** neither tested real pages"]),
            LabTimelineEntry(stamp: "soon", tag: "scout", bullets: ["Undated note."]),
        ]
        let lines = LabThreadModel.whatChanged(doc)
        #expect(lines.map(\.date) == [
            "2026-11-23 08:00", "2026-11-22", "2026-11-21T01:11", "2026-11-21",
            "2026-11-20", "2026-11-20", "2026-11-19T10:00", "soon",
        ])
        #expect(lines.count == Set(lines.map { "\($0.date ?? "")|\($0.label)" }).count)
        #expect(lines[6] == LabChangeLine(date: "2026-11-19T10:00", label: "Research run: read two papers",
                                          headline: "neither tested real pages", verdict: nil, ref: nil))
    }

    /// A run's title and headline are cut by the engine; its timeline entry has the whole words.
    @Test func aCutRunOpensToItsWholeWords() throws {
        var doc = try Self.thread()
        let did = "Read **three** papers. Then compared them with [[cache-review-notes|the cache notes]]."
        let found = "The `hash` held on every page it was " + String(repeating: "tried on, ", count: 30) + "with no miss."
        doc.feed = [LabFeedItem(kind: "run", id: "2026-11-22T09:30", title: "Read three papers.",
                                headline: String(found.replacingOccurrences(of: "`", with: "").prefix(199)) + "…",
                                verdict: nil, date: "2026-11-22T09:30", ref: nil)]
        doc.timeline = [LabTimelineEntry(stamp: "2026-11-22 09:30", tag: "research run",
                                         bullets: ["**Did:** \(did)", "**Found:** \(found)"])]
        let lines = LabThreadModel.whatChanged(doc)
        #expect(lines.count == 1)
        #expect(lines[0].label == "Research run: Read three papers.")
        #expect(lines[0].headline?.hasSuffix("…") == true)
        #expect(lines[0].full == LabChangeFull(label: "Research run: \(did)", headline: found))

        // The timeline no longer holds that run: the short words are all there is.
        doc.timeline = []
        #expect(LabThreadModel.whatChanged(doc)[0].full == nil)
    }

    /// A question's answer and an experiment's note open whole, later sentences included.
    @Test func cutAnswersAndNotesOpenWhole() throws {
        var doc = try Self.thread()
        doc.timeline = []
        doc.feed = [Self.item("question", "Q1", title: "Why?"), Self.item("experiment", "E1")]
        doc.feed[0].headline = "No."
        doc.feed[1].headline = "It missed 7 rewrites."
        let question = try #require(doc.answered.firstIndex { $0.qid == "Q1" })
        doc.answered[question].note = "No. It missed rewrites that kept their size."
        let experiment = try #require(doc.experiments.firstIndex { $0.eid == "E1" })
        doc.experiments[experiment].note = "It missed 7 rewrites. All were short pages."
        #expect(LabThreadModel.whatChanged(doc).map(\.full) == [
            LabChangeFull(label: "Answered Q1: Why?", headline: "No. It missed rewrites that kept their size."),
            LabChangeFull(label: "Experiment E1: Title", headline: "It missed 7 rewrites. All were short pages."),
        ])
    }

    /// Nothing offers "Show more" when the short words are the whole of it.
    @Test func wholeEntriesHaveNothingMoreToShow() throws {
        #expect(LabThreadModel.whatChanged(try Self.thread()).allSatisfy { $0.full == nil })
        #expect(!LabThreadModel.saysMore("see [[a-note|the **note**]].", than: "see the note."))
        #expect(!LabThreadModel.saysMore("another result, and longer", than: "It held."))
        #expect(!LabThreadModel.saysMore("anything", than: ""))
        #expect(LabThreadModel.saysMore("It held. Twice.", than: "It held."))
        #expect(LabThreadModel.saysMore("It held on [page one](https://example.com/a) too", than: "It held on page o…"))
    }

    @Test func historyLineIsOldestFirst() throws {
        var doc = try Self.thread()
        #expect(LabThreadModel.historyLine(doc, calendar: Self.utc) == "History: approved the thread Nov 20")
        doc.timeline.append(LabTimelineEntry(stamp: "2026-11-19 09:00", tag: "proposal", bullets: ["Proposed: a question"]))
        #expect(LabThreadModel.historyLine(doc, calendar: Self.utc)
                == "History: proposed Nov 19 · approved the thread Nov 20")
        doc.timeline = doc.timeline.filter { !LabThreadModel.isHistory($0) }
        #expect(LabThreadModel.historyLine(doc, calendar: Self.utc) == nil)
    }

    // MARK: - What Scout believes now

    @Test func beliefIsDrawnAsParagraphsAndLists() {
        let text = """
        Probes are cheap.
        They break after a fine-tune.

        - first point
        - second point
          that wraps
        * third point
        1. step one
        2) step two

        Closing words.
        """
        #expect(LabThreadModel.blocks(text) == [
            .paragraph("Probes are cheap. They break after a fine-tune."),
            .bullet("first point"),
            .bullet("second point that wraps"),
            .bullet("third point"),
            .numbered("1.", "step one"),
            .numbered("2.", "step two"),
            .paragraph("Closing words."),
        ])
        #expect(LabThreadModel.blocks("") == [])
        // A hyphen inside a sentence, or a number without its dot and space, is not a list.
        #expect(LabThreadModel.blocks("well-known 2026 result") == [.paragraph("well-known 2026 result")])
        #expect(LabThreadModel.believesNow == "What Scout believes now")
    }

    // MARK: - Sources

    @Test func sourcesReadByName() {
        #expect(LabThreadModel.sourceName("summary-drift-notes") == "Summary drift notes")
        #expect(LabThreadModel.sourceName("2026-11-22-cache-review-notes") == "Cache review notes")
        #expect(LabThreadModel.sourceName("research/threads/regeneration_cost-notes.md") == "Regeneration cost notes")
        #expect(LabThreadModel.sourceName("summary-drift-notes|Why length fails") == "Why length fails")
        #expect(LabThreadModel.sourceName("") == "")
    }

    @Test func sourcesShowFiveAtATime() {
        #expect(LabThreadModel.sourcesPage == 5)
        #expect(LabThreadModel.sourcesShown(total: 12, pages: 1) == 5)
        #expect(LabThreadModel.moreSourcesLabel(total: 12, shown: 5) == "Show 5 more")
        #expect(LabThreadModel.sourcesShown(total: 12, pages: 2) == 10)
        #expect(LabThreadModel.moreSourcesLabel(total: 12, shown: 10) == "Show the last 2")
        #expect(LabThreadModel.sourcesShown(total: 12, pages: 3) == 12)
        #expect(LabThreadModel.moreSourcesLabel(total: 12, shown: 12) == nil)
        #expect(LabThreadModel.sourcesShown(total: 3, pages: 1) == 3)
        #expect(LabThreadModel.sourcesHeading(6) == "Sources (6)")
    }

    // MARK: - Reopening

    /// A thread read before shows at once; the read behind it replaces it, and a failed read
    /// keeps the copy on screen and says so.
    @Test func aKeptThreadShowsAtOnceAndARefreshReplacesIt() throws {
        let kept = try Self.thread()
        var newer = kept
        newer.understanding = "Something newer."
        #expect(LabThreadRefresh.openingPhase(cached: nil) == .loading)
        #expect(LabThreadRefresh.openingPhase(cached: kept) == .loaded(kept))

        let refreshed = LabThreadRefresh.settle(current: .loaded(kept), read: .loaded(newer))
        #expect(refreshed.phase == .loaded(newer))
        #expect(refreshed.staleNote == nil)

        let failed = LabThreadRefresh.settle(current: .loaded(kept), read: .failed("lab lock busy"))
        #expect(failed.phase == .loaded(kept))
        #expect(failed.staleNote == "lab lock busy")

        #expect(LabThreadRefresh.settle(current: .loading, read: .failed("x")).phase == .failed("x"))
        #expect(LabThreadRefresh.settle(current: .loaded(kept), read: .gone).phase == .gone)
    }

    /// Opening a thread re-reads the list only for a running experiment.
    @Test func onlyARunningExperimentReReadsTheListOnOpen() throws {
        var doc = try Self.thread()
        var summary = try Self.summary()
        #expect(!LabThreadRefresh.needsListRefresh(.loaded(doc), summary: summary))
        #expect(!LabThreadRefresh.needsListRefresh(.gone, summary: summary))
        summary.experiments.running = ["E2"]
        #expect(LabThreadRefresh.needsListRefresh(.loaded(doc), summary: summary))
        doc.experiments[0].status = "running"
        #expect(LabThreadRefresh.needsListRefresh(.loaded(doc), summary: nil))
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

    @Test func sectionCopy() {
        #expect(LabThreadModel.believesNow == "What Scout believes now")
        #expect(LabThreadModel.whatChangedTitle == "What changed")
        #expect(LabThreadCopy.talk == "Talk to Scout")
        #expect(LabThreadCopy.running == "running")
        #expect(LabThreadCopy.undated == "undated")
        #expect(!LabThreadCopy.failedTitle.contains("engine"))
    }
}
