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

    @Test func latestTextNamesTheItemByItsKind() throws {
        // `latestText` reads days in the machine's zone, so build `now` there.
        let now = try #require(Calendar.current.date(from: DateComponents(year: 2026, month: 11, day: 21, hour: 12)))
        func text(_ kind: String, _ id: String, _ headline: String = "the check held",
                  _ date: String? = "2026-11-19") -> String? {
            LabListModel.latestText(LabLatest(kind: kind, id: id, headline: headline, verdict: nil, date: date), now: now)
        }
        // A study, an experiment or a prereg: by its id.
        #expect(text("study", "T3b") == "Latest: T3b — the check held · 2 days ago")
        #expect(text("experiment", "E2") == "Latest: E2 — the check held · 2 days ago")
        #expect(text("prereg", "T5") == "Latest: T5 — the check held · 2 days ago")
        // A question: answered.
        #expect(text("question", "Q1") == "Latest: Q1 answered — the check held · 2 days ago")
        // A research run: never its raw stamp.
        #expect(text("run", "2026-11-21T01:11", "it read three papers", "2026-11-21T01:11")
                == "Latest: research run — it read three papers · today")
        // An empty headline drops " — <headline>".
        #expect(text("run", "2026-11-21T01:11", "  ", "2026-11-21T01:11") == "Latest: research run · today")
        #expect(text("study", "T3b", "") == "Latest: T3b · 2 days ago")
        // No readable date drops " · <day>".
        #expect(text("study", "T3b", "the check held", nil) == "Latest: T3b — the check held")
        #expect(text("question", "Q1", "the check held", "TBD") == "Latest: Q1 answered — the check held")
        #expect(text("run", "x", " ", nil) == "Latest: research run")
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
        #expect(row.latestLine == "Latest: research run — \(latest.headline) · today")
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
        #expect(on.body.contains("⚗"))
        #expect(off.body.contains("run-broker"))
        // The first four steps don't depend on the switch.
        #expect(Array(LabWalkthrough.steps(experimentsOn: true).prefix(4))
                == Array(LabWalkthrough.steps(experimentsOn: false).prefix(4)))
    }

    /// The full truth table: the panel shows with no thread chosen, unless it was dismissed
    /// and "How the Lab works" wasn't clicked. How many threads the Lab has doesn't matter, so
    /// "Done" in an empty Lab doesn't bring it straight back at step 1.
    @Test func walkthroughShowsWithNoThreadChosen() {
        for selection in [nil, "summary-drift"] as [String?] {
            for dismissed in [false, true] {
                for requested in [false, true] {
                    let expected = selection == nil && (requested || !dismissed)
                    #expect(LabWalkthrough.showsPanel(selection: selection, dismissed: dismissed,
                                                      requested: requested) == expected)
                }
            }
        }
        // The rows that matter, spelled out.
        #expect(LabWalkthrough.showsPanel(selection: nil, dismissed: false))
        #expect(!LabWalkthrough.showsPanel(selection: nil, dismissed: true))
        #expect(LabWalkthrough.showsPanel(selection: nil, dismissed: true, requested: true))
        #expect(!LabWalkthrough.showsPanel(selection: "summary-drift", dismissed: false, requested: true))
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
        #expect(LabWalkthrough.dismissedKey == "lab.walkthroughDismissed")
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
