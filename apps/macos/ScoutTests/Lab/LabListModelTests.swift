import Testing
import Foundation
@testable import Scout

@Suite("Lab list model")
struct LabListModelTests {
    private static func baseList() throws -> LabListDocument {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "lab-list", withExtension: "json"))
        return try LabDecode.list(Data(contentsOf: url))
    }

    /// A list built from the fixture's one thread, with `edit` applied to that thread.
    private static func list(_ edit: (inout LabThreadSummary) -> Void) throws -> LabListDocument {
        var doc = try baseList()
        edit(&doc.threads[0])
        return doc
    }

    private static func freshStore() -> (LabSeenStore, () -> Void) {
        let name = "lab-seen-\(UUID().uuidString)"
        let defaults = UserDefaults(suiteName: name)!
        return (LabSeenStore(defaults: defaults), { defaults.removePersistentDomain(forName: name) })
    }

    @Test func proposedThreadIsNeedsYou() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { $0.status = "proposed" }
        let groups = LabListModel.groups(doc, seen: seen)
        #expect(groups.map(\.0) == [.needsYou])
        #expect(groups[0].1.first?.needsYouReason == "Proposed")
    }

    @Test func closeProposalIsNeedsYou() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { $0.proposesClose = true }
        let groups = LabListModel.groups(doc, seen: seen)
        #expect(groups.map(\.0) == [.needsYou])
        #expect(groups[0].1.first?.needsYouReason == "Scout proposes closing it")
    }

    @Test func plannedNotDueIsNeedsYou() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        var doc = try Self.list { $0.experiments.planned = ["E2"]; $0.experiments.due = [] }
        var groups = LabListModel.groups(doc, seen: seen)
        #expect(groups.map(\.0) == [.needsYou])
        #expect(groups[0].1.first?.needsYouReason == "Experiment planned")

        doc.threads[0].experiments.due = ["E2"]
        groups = LabListModel.groups(doc, seen: seen)
        #expect(groups.map(\.0) == [.active])
        #expect(groups[0].1.first?.needsYouReason == nil)
    }

    @Test func closedAndRejectedShareAGroup() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        var doc = try Self.list { $0.experiments.planned = [] }
        var second = doc.threads[0]
        second.slug = "other"
        doc.threads.append(second)
        doc.threads[0].status = "closed"
        doc.threads[1].status = "rejected"
        let groups = LabListModel.groups(doc, seen: seen)
        #expect(groups.map(\.0) == [.closedAndRejected])
        #expect(groups[0].1.map(\.id) == ["summary-drift", "other"])
    }

    @Test func pausedGetsItsOwnGroupAndEmptyGroupsAreOmitted() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { $0.status = "paused"; $0.experiments.planned = [] }
        #expect(LabListModel.groups(doc, seen: seen).map(\.0) == [.paused])
        #expect(LabGroup.allCases.map(\.title) == ["Needs you", "Active", "Paused", "Closed and rejected"])
    }

    @Test func eachThreadAppearsOnce() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { $0.status = "proposed"; $0.proposesClose = true }
        let groups = LabListModel.groups(doc, seen: seen)
        #expect(groups.count == 1)
        #expect(groups[0].1.count == 1)
        #expect(groups[0].1[0].needsYouReason == "Proposed")
    }

    /// Threads whose newest results tie (here, the same one) keep the engine's order.
    @Test func rowsKeepEngineOrder() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        var doc = try Self.list { $0.experiments.planned = [] }
        for slug in ["zeta", "alpha"] {
            var t = doc.threads[0]
            t.slug = slug
            doc.threads.append(t)
        }
        let groups = LabListModel.groups(doc, seen: seen)
        #expect(groups[0].1.map(\.id) == ["summary-drift", "zeta", "alpha"])
    }

    @Test func rowCarriesDisplayFields() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { _ in }
        let row = try #require(LabListModel.groups(doc, seen: seen).first?.1.first)
        #expect(row.id == "summary-drift")
        #expect(row.title == "Keeping cached summaries honest")
        #expect(row.progress == "2 of 4 open · 2 raised this week")
        #expect(row.lastRun == "2026-11-21T01:11")
        #expect(row.hasExperiment)
        #expect(row.unseenReplies == 2)
        #expect(row.isBroken == false)
        #expect(row.isPrivate == false)
    }

    @Test func privateThreadRowIsMarked() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { $0.visibility = "private" }
        let row = try #require(LabListModel.groups(doc, seen: seen).first?.1.first)
        #expect(row.isPrivate)
    }

    @Test func progressText() {
        #expect(LabListModel.progress(LabCounts(open: 3, answered: 3, dropped: 1, raised7d: 1))
                == "3 of 7 open · 1 raised this week")
        #expect(LabListModel.progress(LabCounts(open: 2, answered: 0, dropped: 0, raised7d: 0)) == "2 of 2 open")
        #expect(LabListModel.progress(LabCounts(open: 0, answered: 0, dropped: 0, raised7d: 0)) == "No questions yet")
    }

    @Test func unseenCountsRepliesNewerThanSeen() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list {
            $0.scoutReplies = [LabReplyRef(target: "Q3", stamp: "2026-11-21 01:11"),
                               LabReplyRef(target: "Q1", stamp: "2026-11-20 09:00")]
        }
        let row = doc.threads[0]
        #expect(LabListModel.unseen(row, seen: seen) == 2)
        seen.markSeen(row.slug, newest: "2026-11-20 09:00")
        #expect(LabListModel.unseen(row, seen: seen) == 1)
        seen.markSeen(row.slug, newest: "2026-11-21 01:11")
        #expect(LabListModel.unseen(row, seen: seen) == 0)
    }

    /// An unstamped Scout reply is seen once any value is stored for the thread (opening a
    /// thread whose replies are all unstamped stores ""); stamped replies still compare by stamp.
    @Test func unstampedRepliesClearOnceAnythingIsStored() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list {
            $0.scoutReplies = [LabReplyRef(target: "thread", stamp: "")]
        }
        let row = doc.threads[0]
        #expect(LabListModel.unseen(row, seen: seen) == 1)
        seen.markSeen(row.slug, newest: "")
        #expect(seen.newestSeen(row.slug) == "")
        #expect(LabListModel.unseen(row, seen: seen) == 0)

        // A stamped reply arriving later is new against "".
        let later = try Self.list {
            $0.scoutReplies = [LabReplyRef(target: "Q3", stamp: "2026-11-22 09:30"),
                               LabReplyRef(target: "thread", stamp: "")]
        }.threads[0]
        #expect(LabListModel.unseen(later, seen: seen) == 1)
        seen.markSeen(row.slug, newest: "2026-11-22 09:30")
        #expect(LabListModel.unseen(later, seen: seen) == 0)
    }

    @Test func markSeenWithNilIsANoOp() {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        seen.markSeen("a", newest: nil)
        #expect(seen.newestSeen("a") == nil)
        seen.markSeen("a", newest: "2026-11-21 01:11")
        seen.markSeen("a", newest: nil)
        #expect(seen.newestSeen("a") == "2026-11-21 01:11")
        #expect(LabSeenStore.key == "labSeenReplies")
    }

    @Test func badgeSumsProposalsCloseProposalsAndUnseen() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        var doc = try Self.list {
            $0.proposesClose = true
            $0.scoutReplies = [LabReplyRef(target: "Q3", stamp: "2026-11-21 01:11"),
                               LabReplyRef(target: "Q1", stamp: "2026-11-20 09:00")]
        }
        doc.needsYou = LabNeedsYou(proposals: 1, closeProposals: 1)
        #expect(LabListModel.badge(doc, seen: seen) == 4)
        #expect(LabListModel.badge(nil, seen: seen) == 0)
    }

    @Test func pausedCloseProposalIsNeedsYouAndCounted() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        var doc = try Self.list { $0.status = "paused"; $0.proposesClose = true; $0.scoutReplies = [] }
        let groups = LabListModel.groups(doc, seen: seen)
        #expect(groups.map(\.0) == [.needsYou])
        #expect(groups[0].1.first?.needsYouReason == "Scout proposes closing it")
        // The engine counts a paused thread's close proposal.
        doc.needsYou = LabNeedsYou(proposals: 0, closeProposals: 1)
        #expect(LabListModel.badge(doc, seen: seen) == 1)
    }

    /// The badge takes the engine's close-proposal count as given: the engine leaves out
    /// closed and rejected threads, and the app no longer recounts the rows.
    @Test func badgeUsesTheEnginesCloseProposalCount() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        var doc = try Self.list {
            $0.status = "closed"; $0.proposesClose = true; $0.experiments.planned = []; $0.scoutReplies = []
        }
        #expect(LabListModel.groups(doc, seen: seen).map(\.0) == [.closedAndRejected])
        doc.needsYou = LabNeedsYou(proposals: 0, closeProposals: 0)
        #expect(LabListModel.badge(doc, seen: seen) == 0)
        doc.needsYou = LabNeedsYou(proposals: 2, closeProposals: 3)
        #expect(LabListModel.badge(doc, seen: seen) == 5)
    }

    @Test func pausedPlannedNotDueIsNeedsYou() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { $0.status = "paused"; $0.experiments.planned = ["E2"]; $0.experiments.due = [] }
        let groups = LabListModel.groups(doc, seen: seen)
        #expect(groups.map(\.0) == [.needsYou])
        #expect(groups[0].1.first?.needsYouReason == "Experiment planned")
    }

    @Test func brokenRowIsKept() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { $0.error = "frontmatter is not valid YAML"; $0.lastRun = nil; $0.experiments.planned = [] }
        let groups = LabListModel.groups(doc, seen: seen)
        #expect(groups.map(\.0) == [.active])
        #expect(groups[0].1[0].isBroken)

        let withProblems = try Self.list { $0.problems = 2; $0.experiments.planned = [] }
        #expect(try #require(LabListModel.groups(withProblems, seen: seen).first?.1.first).isBroken)
    }

    // MARK: - Relative day

    private static var utc: Calendar {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(secondsFromGMT: 0)!
        return c
    }

    /// 2026-11-21 15:30 UTC.
    private static var now: Date {
        utc.date(from: DateComponents(year: 2026, month: 11, day: 21, hour: 15, minute: 30))!
    }

    @Test func relativeDayBoundaries() {
        func day(_ iso: String?) -> String? { LabListModel.relativeDay(iso, now: Self.now, calendar: Self.utc) }
        #expect(day("2026-11-21") == "today")
        #expect(day("2026-11-20") == "yesterday")
        #expect(day("2026-11-19") == "2 days ago")
        #expect(day("2026-11-08") == "13 days ago")
        #expect(day("2026-11-07") == "Nov 7")
        #expect(day("2026-10-31") == "Oct 31")
    }

    @Test func relativeDayReadsTheFirstTenCharacters() {
        func day(_ iso: String?) -> String? { LabListModel.relativeDay(iso, now: Self.now, calendar: Self.utc) }
        #expect(day("2026-11-21T01:11") == "today")
        #expect(day("2026-11-20T23:59") == "yesterday")
        // A future day is not "N days ago".
        #expect(day("2026-11-22") == "Nov 22")
    }

    // MARK: - Latest line

    /// The row's line is the day, then the finding: no "Latest: research run — " in front of it.
    @Test func latestTextPutsTheDayFirstAndDropsThePrefix() throws {
        // `latestText` reads days in the machine's zone, so build `now` there.
        let now = try #require(Calendar.current.date(from: DateComponents(year: 2026, month: 11, day: 21, hour: 12)))
        func text(_ kind: String, _ id: String, _ headline: String = "the check held",
                  _ date: String? = "2026-11-19") -> String? {
            LabListModel.latestText(LabLatest(kind: kind, id: id, headline: headline, verdict: nil, date: date), now: now)
        }
        // Whatever the kind, the line is the day and the headline as the engine gives it.
        for (kind, id) in [("study", "T3b"), ("experiment", "E2"), ("prereg", "T5"), ("question", "Q1")] {
            #expect(text(kind, id) == "2 days ago · the check held", "\(kind)")
        }
        let run = try #require(text("run", "2026-11-21T01:11", "it read three papers", "2026-11-21T01:11"))
        #expect(run == "Today · it read three papers")
        #expect(!run.contains("Latest"))
        #expect(!run.contains("research run"))
        #expect(text("study", "T3b", "the check held", "2026-11-20") == "Yesterday · the check held")
        #expect(text("study", "T3b", "the check held", "2026-10-31") == "Oct 31 · the check held")
        // A result with no headline is named by its kind, so the line is never just a day.
        #expect(text("run", "2026-11-21T01:11", "  ", "2026-11-21T01:11") == "Today · Research run")
        #expect(text("question", "Q1", "") == "2 days ago · Q1 answered")
        #expect(text("study", "T3b", "") == "2 days ago · T3b")
        // No readable date: the finding alone.
        #expect(text("study", "T3b", "the check held", nil) == "the check held")
        #expect(text("question", "Q1", "the check held", "TBD") == "the check held")
        #expect(text("run", "x", " ", nil) == "Research run")
        #expect(LabListModel.latestText(nil, now: now) == nil)
    }

    @Test func rowBuiltFromTheFixtureShowsItsLatest() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { _ in }
        let latest = try #require(doc.threads[0].latest)
        // The list fixture is a partial reader's: its newest item is the research run.
        #expect(latest.kind == "run")
        // Noon on the fixture's day in the machine's own zone, which `groups` reads it in.
        let noon = try #require(Calendar.current.date(from: DateComponents(year: 2026, month: 11, day: 21, hour: 12)))
        let row = try #require(LabListModel.groups(doc, seen: seen, now: noon).first?.1.first)
        #expect(row.latestLine == "Today · \(latest.headline)")
        // An active thread has no proposal line.
        #expect(row.proposalLine == nil)
    }

    // MARK: - Newest result first

    /// A list of copies of the fixture's thread, one per `(slug, latest date)`; a nil date is
    /// a thread with no result at all.
    private static func list(dated: [(String, String?)], status: String = "active") throws -> LabListDocument {
        var doc = try baseList()
        let base = doc.threads[0]
        doc.threads = dated.map { slug, date in
            var thread = base
            thread.slug = slug
            thread.title = "Thread \(slug)"
            thread.status = status
            thread.experiments.planned = []
            thread.latest = date.map {
                LabLatest(kind: "run", id: $0, headline: "finding in \(slug)", verdict: nil, date: $0)
            }
            return thread
        }
        return doc
    }

    @Test func threadsSortByNewestResultWithNoResultLast() throws {
        let doc = try Self.list(dated: [
            ("none", nil),
            ("older", "2026-11-18T09:00"),
            ("newest", "2026-11-21T01:11"),
            ("day-only", "2026-11-21"),
            ("space-form", "2026-11-20 23:00"),
            ("unreadable", "soon"),
        ])
        #expect(LabListModel.newestResultFirst(doc.threads).map(\.slug)
                == ["newest", "day-only", "space-form", "older", "none", "unreadable"])
    }

    @Test func activeGroupListsTheNewestResultFirst() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list(dated: [("a", "2026-11-10"), ("b", nil), ("c", "2026-11-20"), ("d", "2026-11-15")])
        let groups = LabListModel.groups(doc, seen: seen)
        #expect(groups.map(\.0) == [.active])
        #expect(groups[0].1.map(\.id) == ["c", "d", "a", "b"])
    }

    /// The same result date in two threads: the engine's order decides.
    @Test func tiedResultsKeepTheEnginesOrder() throws {
        let doc = try Self.list(dated: [("z", "2026-11-20"), ("a", "2026-11-20"), ("m", "2026-11-21")])
        #expect(LabListModel.newestResultFirst(doc.threads).map(\.slug) == ["m", "z", "a"])
    }

    // MARK: - Proposal line

    @Test func proposalLineSaysWhenAndHowManyQuestions() {
        let four = LabCounts(open: 4, answered: 0, dropped: 0, raised7d: 4)
        #expect(LabListModel.proposalLine(four, proposedDay: "2026-11-20 13:05") == "Proposed Nov 20 · starts with 4 questions")
        #expect(LabListModel.proposalLine(four, proposedDay: "2026-11-20") == "Proposed Nov 20 · starts with 4 questions")
        let one = LabCounts(open: 1, answered: 0, dropped: 0, raised7d: 1)
        #expect(LabListModel.proposalLine(one, proposedDay: "2026-11-20") == "Proposed Nov 20 · starts with 1 question")
        // The day isn't known until the proposal's page has been read, and may never be.
        #expect(LabListModel.proposalLine(four, proposedDay: nil) == "Proposed · starts with 4 questions")
        #expect(LabListModel.proposalLine(four, proposedDay: "") == "Proposed · starts with 4 questions")
        #expect(LabListModel.proposalLine(four, proposedDay: "soon") == "Proposed · starts with 4 questions")
        let none = LabCounts(open: 0, answered: 0, dropped: 0, raised7d: 0)
        #expect(LabListModel.proposalLine(none, proposedDay: "2026-11-20") == "Proposed Nov 20")
        #expect(LabListModel.proposalLine(none, proposedDay: nil) == "Proposed")
    }

    @Test func proposedRowCarriesItsProposalLine() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { $0.status = "proposed"; $0.latest = nil; $0.lastRun = nil }
        let undated = try #require(LabListModel.groups(doc, seen: seen).first?.1.first)
        #expect(undated.proposalLine == "Proposed · starts with 2 questions")
        let dated = try #require(
            LabListModel.groups(doc, seen: seen, proposedDays: ["summary-drift": "2026-11-20 13:05"]).first?.1.first)
        #expect(dated.proposalLine == "Proposed Nov 20 · starts with 2 questions")
        // A day recorded for some other thread changes nothing.
        let other = try #require(LabListModel.groups(doc, seen: seen, proposedDays: ["other": "2026-11-20"]).first?.1.first)
        #expect(other.proposalLine == "Proposed · starts with 2 questions")
    }

    @Test func proposedDayComesFromTheTimeline() throws {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "lab-thread", withExtension: "json"))
        var doc = try LabDecode.thread(Data(contentsOf: url))
        // The fixture thread's timeline has no proposal entry.
        #expect(LabListModel.proposedDay(doc) == nil)
        doc.timeline.append(LabTimelineEntry(stamp: "2026-11-19 08:30", tag: "proposal", bullets: ["**Proposed:** a question"]))
        #expect(LabListModel.proposedDay(doc) == "2026-11-19 08:30")
        // Proposed twice: the first time counts, wherever it sits in the timeline.
        doc.timeline.insert(LabTimelineEntry(stamp: "2026-11-25 10:00", tag: "proposal", bullets: []), at: 0)
        #expect(LabListModel.proposedDay(doc) == "2026-11-19 08:30")
    }

    @Test func proposalSlugsAreTheProposedThreads() throws {
        var doc = try Self.list(dated: [("a", nil), ("b", nil), ("c", "2026-11-20")])
        doc.threads[0].status = "proposed"
        doc.threads[1].status = "proposed"
        #expect(LabListModel.proposalSlugs(doc) == ["a", "b"])
        doc.threads[0].status = "rejected"
        #expect(LabListModel.proposalSlugs(doc) == ["b"])
    }

    @Test func monthDayTextReadsAnEngineDate() {
        #expect(LabListModel.monthDayText("2026-11-07", calendar: Self.utc) == "Nov 7")
        #expect(LabListModel.monthDayText("2026-11-07T23:59", calendar: Self.utc) == "Nov 7")
        #expect(LabListModel.monthDayText(nil, calendar: Self.utc) == nil)
        #expect(LabListModel.monthDayText("2026-13-45", calendar: Self.utc) == nil)
    }

    @Test func rowWithoutLatestHasNoLatestLine() throws {
        let (seen, cleanup) = Self.freshStore(); defer { cleanup() }
        let doc = try Self.list { $0.latest = nil }
        let row = try #require(LabListModel.groups(doc, seen: seen).first?.1.first)
        #expect(row.latestLine == nil)
    }

    // MARK: - Walkthrough

    @Test func walkthroughHasFiveStepsInTheSpecsOrder() {
        for on in [true, false, nil] as [Bool?] {
            let steps = LabWalkthrough.steps(experimentsOn: on)
            #expect(steps.map(\.title) == [
                "What the Lab is",
                "Scout proposes, you approve",
                "Read a thread in a minute",
                "Steer with comments",
                "Experiments",
            ])
            #expect(steps.map(\.part) == [.thread, .proposals, .page, .comments, .experiments])
            #expect(steps.allSatisfy { !$0.body.isEmpty })
        }
    }

    /// Step 5 is worded from `switches.experiments`; an engine that doesn't report
    /// switches reads as experiments off.
    @Test func experimentsStepFollowsTheSwitch() throws {
        let on = try #require(LabWalkthrough.steps(experimentsOn: true).last)
        let off = try #require(LabWalkthrough.steps(experimentsOn: false).last)
        let unknown = try #require(LabWalkthrough.steps(experimentsOn: nil).last)
        #expect(on.body != off.body)
        #expect(unknown == off)
        // Marks are words, and the off step names no engine setting.
        #expect(on.body.contains("*Experiment*"))
        #expect(off.body.contains("off"))
        #expect(!off.body.contains("run-broker"))
        for step in LabWalkthrough.steps(experimentsOn: true) + LabWalkthrough.steps(experimentsOn: false) {
            #expect(!step.body.contains("⚗") && !step.body.contains("💬"), "\(step.title)")
        }
        // The first four steps don't depend on the switch.
        #expect(Array(LabWalkthrough.steps(experimentsOn: true).prefix(4))
                == Array(LabWalkthrough.steps(experimentsOn: false).prefix(4)))
    }

    /// The walkthrough sits behind "How the Lab works": it shows only once that was clicked,
    /// and only while no thread is chosen. It never shows on its own.
    @Test func walkthroughShowsOnlyWhenAskedFor() {
        #expect(!LabWalkthrough.showsPanel(selection: nil, requested: false))
        #expect(LabWalkthrough.showsPanel(selection: nil, requested: true))
        #expect(!LabWalkthrough.showsPanel(selection: "summary-drift", requested: true))
        #expect(!LabWalkthrough.showsPanel(selection: "summary-drift", requested: false))
    }

    /// VoiceOver reads "Step 2 of 5" and the step's title, once.
    @Test func walkthroughPanelLabelSaysTheStep() {
        #expect(LabWalkthrough.panelLabel(1, of: 5, title: "Scout proposes, you approve")
                == "Step 2 of 5 · Scout proposes, you approve")
    }

    @Test func walkthroughPositionCountsFromOne() {
        #expect(LabWalkthrough.position(0, of: 5) == "1 of 5")
        #expect(LabWalkthrough.position(1, of: 5) == "2 of 5")
        #expect(LabWalkthrough.position(4, of: 5) == "5 of 5")
    }

    @Test func relativeDayIsNilForNilOrUnreadable() {
        func day(_ iso: String?) -> String? { LabListModel.relativeDay(iso, now: Self.now, calendar: Self.utc) }
        #expect(day(nil) == nil)
        #expect(day("") == nil)
        #expect(day("soon") == nil)
        #expect(day("2026-13-45") == nil)
        #expect(day("2026-11") == nil)
    }
}
