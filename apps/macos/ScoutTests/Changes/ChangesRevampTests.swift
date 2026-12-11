import Foundation
import SwiftUI
import Testing
@testable import Scout

/// Round three of the Changes page: the two engagement sentences, the history as weeks, "Did it help?", and one
/// "Needs you" whose row count is the sidebar badge.
@MainActor
@Suite("Changes page revamp", .serialized)
struct ChangesRevampTests {

    private static var utc: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }

    private static func date(_ iso: String) -> Date {
        ISO8601DateFormatter().date(from: iso)!
    }

    private static func row(_ n: Int, at ts: String, kind: String = "phase", lane: String = "dreaming",
                            test: [String: Any] = ["state": "not-tested"]) throws -> ChangeRow {
        let object: [String: Any] = [
            "id": String(format: "chg-%012d", n), "kind": kind, "summary": "Change \(n)", "commit": "abc1234",
            "ts": ts, "author_lane": lane, "test": test,
        ]
        return try JSONDecoder().decode(ChangeRow.self, from: JSONSerialization.data(withJSONObject: object))
    }

    private static func text(_ view: some View, height: CGFloat = 1600) async -> String {
        let nodes = await AccessibilityTree.nodes(of: view.frame(width: 900, height: height), size: CGSize(width: 900, height: height))
        return nodes.flatMap { [$0.label, $0.value] }.filter { !$0.isEmpty }.joined(separator: "\n")
    }

    // MARK: - You and Scout this week

    @Test("a typical week reads as two plain sentences, each part named")
    func typicalEngagement() {
        let week = WeekEngagement(responses: 9, responsesBy: ["app": 6, "slack-dm": 2, "telegram": 1],
                                  sessions: 20, sessionDays: 7, lastSessions: 12,
                                  unanswered: 5, lastUnanswered: 7, unansweredBy: ["slack-dm": 3, "action-items": 2])
        #expect(EngagementWords.sentences(week) == [
            "You responded to Scout 9 times this week (6 edits in this app and 3 replies to its messages), and your Claude sessions drew on it every day, more than last week.",
            "3 of its messages went two days with no reply and 2 urgent items sat untouched for three days or more. Last week 7 things Scout raised went unanswered.",
        ])
        var some = week
        some.sessionDays = 3
        some.lastSessions = 30
        #expect(EngagementWords.sessionsClause(some) == "and your Claude sessions drew on it on 3 of the 7 days, less than last week")
    }

    @Test("an all-zero week says so plainly, and never says noise")
    func allZeroEngagement() {
        let week = WeekEngagement(responsesBy: [:], sessionDays: 0, lastSessions: 0, unansweredBy: [:])
        let sentences = EngagementWords.sentences(week)
        #expect(sentences == [
            "You didn't respond to Scout this week, and none of your Claude sessions drew on it.",
            "Nothing Scout raised went unanswered this week or last.",
        ])
        for sentence in sentences { #expect(!sentence.lowercased().contains("noise")) }
    }

    @Test("before the numbers are read, nothing is said about them")
    func engagementBeforeLoad() async throws {
        #expect(EngagementWords.sentences(nil as ChangesSnapshot?).isEmpty)
        #expect(DidItHelp.paragraph(nil as ChangesSnapshot?) == nil)
        #expect(NeedsYou.status(snapshot: nil, consent: .yes, anchor: Date(), calendar: Self.utc) == nil)

        // A page whose read failed (and one still reading) claims nothing either.
        let failed = ChangesService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, runner: RuleBasedRunner(),
                                    logsDirectory: URL(fileURLWithPath: "/tmp/none-\(UUID().uuidString)"),
                                    pendingDirectory: URL(fileURLWithPath: "/tmp/none-\(UUID().uuidString)"),
                                    fileEvents: NoopFS())
        for _ in 0..<2 {
            let shown = await Self.text(ChangesView().environmentObject(failed).environmentObject(LoadedChangesService.decisions()))
            for claim in ["went unanswered", "Nothing Scout raised", "Did it help", "trial", "Nothing needs you", "This week"] {
                #expect(!shown.contains(claim), "\(claim) said before the data was read:\n\(shown)")
            }
            #expect(shown.contains(ChangesView.defaultSubtitle), "\(shown)")
            await failed.refresh()
        }
    }

    @Test("the fixture's week reads from the engine's split, and a split that doesn't add up is left out")
    func fixtureEngagement() async throws {
        let service = try await LoadedChangesService.make()
        let snapshot = try #require(service.snapshot)
        let week = WeekEngagement(digest: snapshot.digest, engagement: snapshot.engagement)
        #expect(week.responses == 5)
        #expect(week.responsesBy == ["slack-dm": 3, "action-items": 1, "app": 1])
        #expect(week.sessionDays == 2 && week.lastSessions == 0)
        #expect(week.unansweredBy == ["slack-dm": 1, "action-items": 1])
        #expect(week.waitingMessages == 1)
        let sentences = EngagementWords.sentences(snapshot)
        #expect(sentences.count == 2)
        #expect(sentences[0].hasPrefix("You responded to Scout 5 times this week (1 edit in this app, 3 replies to its messages and 1 in your action items)"),
                "\(sentences[0])")
        #expect(sentences[0].hasSuffix("on 2 of the 7 days, more than last week."), "\(sentences[0])")
        #expect(sentences[1].contains("1 urgent item sat untouched for three days or more"), "\(sentences[1])")
        #expect(sentences[1].contains("under two days old"), "\(sentences[1])")

        // Days missing from the engagement document: the totals stand, the split and the days are not guessed.
        let bare = try JSONDecoder().decode(EngagementDocument.self, from: Data(#"{"days": []}"#.utf8))
        let partial = WeekEngagement(digest: snapshot.digest, engagement: bare)
        #expect(partial.responses == 5 && partial.responsesBy == nil && partial.sessionDays == nil)
        #expect(EngagementWords.responsesSentence(partial)
                == "You responded to Scout 5 times this week, and your Claude sessions drew on it.")
    }

    @Test("last week is the seven days before the first day of this one, across a month end")
    func weekBefore() {
        #expect(WeekEngagement.weekBefore(["2026-03-03", "2026-03-04"])
                == ["2026-02-24", "2026-02-25", "2026-02-26", "2026-02-27", "2026-02-28", "2026-03-01", "2026-03-02"])
        #expect(WeekEngagement.weekBefore([]).isEmpty)
        #expect(WeekEngagement.weekBefore(["not-a-day"]).isEmpty)
    }

    // MARK: - The history as weeks

    @Test("weeks are seven local days back from the anchor, and cross a year end without losing a day")
    func weeksAcrossAYearEnd() throws {
        let anchor = Self.utc.startOfDay(for: Self.date("2027-01-02T09:00:00Z"))
        let rows = [
            try Self.row(1, at: "2027-01-01T10:00:00Z"),
            try Self.row(2, at: "2026-12-27T08:00:00Z"),   // six days back: this week
            try Self.row(3, at: "2026-12-26T23:00:00Z"),   // seven days back: last week
            try Self.row(4, at: "2026-12-20T01:00:00Z"),
            try Self.row(5, at: "2026-12-19T12:00:00Z"),   // fourteen days back: the week before
            try Self.row(6, at: "2027-01-03T10:00:00Z"),   // after the anchor day: this week, never a negative week
        ]
        let weeks = ChangeWeeks.weeks(rows.shuffled(), anchor: anchor, calendar: Self.utc)
        #expect(weeks.map(\.index) == [0, 1, 2])
        #expect(weeks[0].rows.map(\.id) == [rows[5].id, rows[0].id, rows[1].id])   // newest first
        #expect(weeks[1].rows.map(\.id) == [rows[2].id, rows[3].id])
        #expect(weeks[2].rows.map(\.id) == [rows[4].id])
        #expect(weeks[0].first == Self.utc.startOfDay(for: Self.date("2026-12-27T12:00:00Z")))
        #expect(weeks[0].last == anchor)
        // The week that starts in one year and ends in the next names the older year on its first day.
        let span = ChangeWeeks.span(first: weeks[0].first, last: weeks[0].last, anchor: anchor, calendar: Self.utc)
        #expect(span.contains("2026") && !span.contains("2027"), "\(span)")
        let older = ChangeWeeks.span(first: weeks[1].first, last: weeks[1].last, anchor: anchor, calendar: Self.utc)
        #expect(older.contains("2026"), "\(older)")
    }

    @Test("a week with one kind of change is counted as that kind, and its groups hold only that")
    func weekWithOneKind() throws {
        let anchor = Self.utc.startOfDay(for: Self.date("2026-05-20T09:00:00Z"))
        let rows = [try Self.row(1, at: "2026-05-19T10:00:00Z", kind: "driver"),
                    try Self.row(2, at: "2026-05-18T10:00:00Z", kind: "driver")]
        let week = ChangeWeeks.thisWeek(rows, anchor: anchor, calendar: Self.utc)
        #expect(week.groups.map(\.group) == [.scripts])
        #expect(ChangeWeeks.countLine(week) == "2 changes · 2 fixes to its own scripts and checks")
        // Who made it wins over what it touched.
        #expect(ChangeGroup.of(try Self.row(3, at: "2026-05-19T10:00:00Z", kind: "driver", lane: "interactive")) == .yours)
        #expect(ChangeGroup.of(try Self.row(4, at: "2026-05-19T10:00:00Z", kind: "brain-edit", lane: "update")) == .updates)
        #expect(ChangeGroup.of(try Self.row(5, at: "2026-05-19T10:00:00Z", kind: "kb-structure")) == .notes)
        // A change to how Scout works leads the count line whenever there is one.
        let mixed = ChangeWeeks.thisWeek(rows + [try Self.row(6, at: "2026-05-17T10:00:00Z", kind: "brain-edit")],
                                         anchor: anchor, calendar: Self.utc)
        #expect(ChangeWeeks.countLine(mixed) == "3 changes · 1 to how Scout works for you")
        // An empty week has no groups and no rows.
        let empty = ChangeWeeks.thisWeek([], anchor: anchor, calendar: Self.utc)
        #expect(empty.rows.isEmpty && empty.groups.isEmpty)
    }

    @Test("the history starts last week, and a run of weeks with nothing is one quiet line")
    func historyFoldsQuietWeeks() throws {
        let anchor = Self.utc.startOfDay(for: Self.date("2026-05-20T09:00:00Z"))
        let rows = [
            try Self.row(1, at: "2026-05-19T10:00:00Z"),   // week 0: not in the history
            try Self.row(2, at: "2026-05-12T10:00:00Z"),   // week 1
            try Self.row(3, at: "2026-04-22T10:00:00Z"),   // week 4
        ]
        let lines = ChangeWeeks.history(rows, anchor: anchor, calendar: Self.utc)
        #expect(lines.count == 3)
        guard case .week(let last) = lines[0], case .quiet(let newest, let oldest, let first, let end) = lines[1],
              case .week(let old) = lines[2] else {
            Issue.record("unexpected lines: \(lines)")
            return
        }
        #expect(last.index == 1 && old.index == 4)
        #expect(newest == 2 && oldest == 3)
        #expect(first == ChangeWeeks.bounds(3, anchor: anchor, calendar: Self.utc).first)
        #expect(end == ChangeWeeks.bounds(2, anchor: anchor, calendar: Self.utc).last)
        #expect(ChangeWeeks.quietLine(first: first, last: end, anchor: anchor, calendar: Self.utc).hasSuffix(": no changes"))
        // Nothing before this week: no history lines at all.
        #expect(ChangeWeeks.history([rows[0]], anchor: anchor, calendar: Self.utc).isEmpty)
        // A quiet stretch right after this week is said too.
        let gap = ChangeWeeks.history([rows[2]], anchor: anchor, calendar: Self.utc)
        #expect(gap.count == 2)
        if case .quiet(let n, let o, _, _) = gap.first { #expect(n == 1 && o == 3) } else { Issue.record("\(gap)") }
    }

    @Test("the arrow keys stop on each week, and on each change of an open week")
    func navigableIDs() throws {
        let anchor = Self.utc.startOfDay(for: Self.date("2026-05-20T09:00:00Z"))
        let rows = [try Self.row(2, at: "2026-05-12T10:00:00Z"), try Self.row(3, at: "2026-04-22T10:00:00Z")]
        let lines = ChangeWeeks.history(rows, anchor: anchor, calendar: Self.utc)
        #expect(ChangesView.navigableIDs(lines, expanded: []) == ["week-1", "week-4"])
        let first = ChangeWeeks.bounds(1, anchor: anchor, calendar: Self.utc).first
        #expect(ChangesView.navigableIDs(lines, expanded: [first]) == ["week-1", rows[0].id, "week-4"])
        #expect(ChangesView.week("week-4", in: lines)?.rows.map(\.id) == [rows[1].id])
        #expect(ChangesView.week(rows[0].id, in: lines) == nil)
        let spoken = ChangesView.spokenLabel("week-1", lines: lines, anchor: anchor, calendar: Self.utc)
        #expect(spoken?.hasSuffix(": 1 change · 1 to how Scout works for you") == true, "\(spoken ?? "nil")")
    }

    // MARK: - Did it help?

    @Test("Did it help? with nothing finished")
    func didItHelpZero() {
        #expect(DidItHelp.paragraph(TrialCounts()) == "No change has been through a trial yet, so there is nothing to tell.")
        #expect(DidItHelp.paragraph(TrialCounts(onTrial: 1)) == "No trial has finished yet; 1 change is on trial now.")
        #expect(DidItHelp.paragraph(TrialCounts(onTrial: 4, typicalShared: 4))
                == "Scout can't tell yet, change by change: about 4 changes land in each two-week trial, so they share one result. No trial has finished yet; 4 changes are on trial now.")
    }

    @Test("Did it help? with one finished trial")
    func didItHelpOne() {
        #expect(DidItHelp.paragraph(TrialCounts(finished: 1, noClearDifference: 1))
                == "One trial has finished so far: it shows no clear difference.")
        #expect(DidItHelp.paragraph(TrialCounts(finished: 1, helped: 1, aimed: 1, seenBefore: 1))
                == "One trial has finished so far: it looks like it helped. The mistake the one finished change was aimed at hasn't been recorded again since.")
        #expect(DidItHelp.outcome(TrialCounts(finished: 1, harmful: 1)) == "One trial has finished so far: it looks like it made things worse.")
    }

    @Test("Did it help? with many finished trials leads with the shared-trial caveat")
    func didItHelpMany() {
        let counts = TrialCounts(finished: 12, helped: 2, harmful: 1, noClearDifference: 9, onTrial: 5, typicalShared: 6,
                                 aimed: 4, cameBack: 0, seenBefore: 0)
        #expect(DidItHelp.paragraph(counts) == """
            Scout can't tell yet, change by change: about 6 changes land in each two-week trial, so they share one result. \
            Of the 12 trials finished so far, 9 show no clear difference, 2 look like they helped and 1 looks like it made things worse. \
            None of the 4 mistakes these changes were aimed at has been recorded again, but none was recorded in the two weeks before either.
            """)
        var back = counts
        back.cameBack = 1
        #expect(DidItHelp.mistakes(back) == "1 of the 4 mistakes these changes were aimed at has been recorded again.")
        back.cameBack = 3
        #expect(DidItHelp.mistakes(back) == "3 of the 4 mistakes these changes were aimed at have been recorded again.")
        #expect(DidItHelp.mistakes(TrialCounts(finished: 3)) == nil)
    }

    @Test("the trial counts come from the rows the snapshot already holds")
    func trialCountsFromTheFixture() async throws {
        let service = try await LoadedChangesService.make()
        let rows = try #require(service.snapshot).changes.changes
        let counts = TrialCounts(rows)
        #expect(counts.onTrial == 3)
        #expect(counts.finished == 1 && counts.harmful == 1)
        #expect(counts.typicalShared == 3)
        #expect(counts.aimed == 1 && counts.cameBack == 1)
        let paragraph = try #require(DidItHelp.paragraph(service.snapshot))
        #expect(paragraph.hasPrefix("Scout can't tell yet, change by change: about 3 changes"), "\(paragraph)")
        #expect(paragraph.contains("it looks like it made things worse"), "\(paragraph)")
        // A taken-back change keeps what its trial found.
        let undoneHelped = try Self.row(9, at: "2026-05-01T10:00:00Z",
                                        test: ["state": "done", "verdict": "helped", "rolled_back_by": "chg-000000000001"])
        #expect(TrialCounts([undoneHelped]).helped == 1)
    }

    // MARK: - Needs you

    /// The fixture with `waiting` changes awaiting the owner's OK (and its own approved one).
    private static func serviceWaiting(_ waiting: Int) async throws -> ChangesService {
        let raw = try ChangesContractTests.data("changes")
        var object = try #require(try JSONSerialization.jsonObject(with: raw) as? [String: Any])
        var items = try #require(object["needs_ok"] as? [[String: Any]])
        let template = try #require(items.first { ($0["state"] as? String) == "awaiting-ok" })
        items.removeAll { ($0["state"] as? String) == "awaiting-ok" }
        for n in 0..<waiting {
            var item = template
            item["id"] = "gov-waiting-\(n)"
            item["summary"] = "Waiting change \(n)"
            items.append(item)
        }
        object["needs_ok"] = items
        let json = String(decoding: try JSONSerialization.data(withJSONObject: object), as: UTF8.self)
        return try await LoadedChangesService.make(changesJSON: json)
    }

    @Test("Needs you shows at most five rows, waiting changes first, and the badge counts every one waiting")
    func needsYouCapAndBadge() async throws {
        let service = try await Self.serviceWaiting(6)
        let snapshot = try #require(service.snapshot)
        let items = NeedsYou.items(snapshot: snapshot, consent: .notAsked)
        #expect(items.count == 8)   // six waiting, one harmful, the question
        #expect(items.prefix(6).allSatisfy { item in
            if case .waiting = item { return true }
            return false
        })
        if case .harmful = items[6] {} else { Issue.record("the harmful change is not after the waiting ones") }
        #expect(items[7] == .consent)
        let shown = NeedsYou.shown(items)
        #expect(shown.count == NeedsYou.cap && NeedsYou.cap == 5)
        #expect(NeedsYou.folded(items) == 3)
        #expect(ChangesView.needsYouCount(service.state, consent: .notAsked) == items.count)
        #expect(NeedsYou.status(snapshot: snapshot, consent: .notAsked, anchor: Date(), calendar: Self.utc)?
                    .hasPrefix("8 things need you.") == true)

        // What the section draws: five rows and the way to the other three.
        let section = NeedsYouSection(items: items, vaultDirectory: nil, decisions: LoadedChangesService.decisions(),
                                      service: service, onOpen: { _ in })
        let text = await Self.text(section, height: 1200)
        let drawn = text.components(separatedBy: "Review: ").count - 1
        #expect(drawn == shown.count, "\(text)")
        #expect(text.contains("Show 3 more"), "\(text)")
        #expect(!text.contains("Waiting change 5"), "a row past the cap drawn:\n\(text)")
    }

    @Test("with few things waiting, every one is a row and the badge counts each kind once")
    func needsYouFewRowsEqualBadge() async throws {
        let service = try await LoadedChangesService.make()
        let snapshot = try #require(service.snapshot)
        for consent in [ConsentAnswer.notAsked, .yes, .unknown] {
            let items = NeedsYou.items(snapshot: snapshot, consent: consent)
            #expect(NeedsYou.folded(items) == 0)
            let badge = ChangesView.needsYouCount(service.state, consent: consent)
            #expect(badge == items.count)
            let section = NeedsYouSection(items: items, vaultDirectory: nil, decisions: LoadedChangesService.decisions(),
                                          service: service, onOpen: { _ in })
            let text = await Self.text(section, height: 900)
            let rows = (text.components(separatedBy: "Review: ").count - 1)
                + (text.components(separatedBy: "See it: ").count - 1)
                + (text.contains(ConsentCard.title) ? 1 : 0)
            #expect(rows == badge, "\(consent): \(text)")
        }
        // Nothing waiting at all: no section, no badge.
        #expect(NeedsYou.items(snapshot: nil, consent: .no).isEmpty)
    }

    @Test("the page's status line counts the Needs you rows and this week's changes to how Scout works")
    func statusLine() async throws {
        let service = try await LoadedChangesService.make()
        let snapshot = try #require(service.snapshot)
        let anchor = ChangesView.anchor(snapshot, now: Date(), calendar: Self.utc)
        #expect(NeedsYou.status(snapshot: snapshot, consent: .yes, anchor: anchor, calendar: Self.utc)
                == "2 things need you. Scout changed 3 things about how it works for you this week.")
        let later = Self.utc.date(byAdding: .day, value: 60, to: anchor)!
        #expect(NeedsYou.status(snapshot: snapshot, consent: .yes, anchor: later, calendar: Self.utc)
                == "2 things need you. Scout changed nothing about how it works this week.")
        // A change to Scout's own code waiting on Health is named, so the line never says nothing needs him.
        #expect(NeedsYou.status(snapshot: snapshot, consent: .yes, anchor: anchor, calendar: Self.utc,
                                ownCodeWaiting: true)
                == "2 things here need you. A change to Scout's own code is waiting for you on the Health page. "
                   + "Scout changed 3 things about how it works for you this week.")
    }

    @Test("only Health cards about Scout's own code count as a change to its own code waiting")
    func ownCodeWaitingKinds() {
        #expect(TodayNeedsYou.ownCodeWaiting(["engine.review_pending:abc"]))
        #expect(TodayNeedsYou.ownCodeWaiting(["engine.push_refused"]))
        #expect(!TodayNeedsYou.ownCodeWaiting(["auth.expired", ""]))
    }

    @Test("a week with one unanswered thing last week says what it counts")
    func lastWeekUnansweredSaysWhat() {
        let week = WeekEngagement(responses: 0, responsesBy: [:], sessions: 0, sessionDays: nil, lastSessions: nil,
                                  unanswered: 2, lastUnanswered: 1, unansweredBy: ["slack-dm": 2])
        #expect(EngagementWords.unansweredSentence(week).hasSuffix("Last week 1 thing Scout raised went unanswered."))
        var quiet = week
        quiet.lastUnanswered = 0
        #expect(EngagementWords.unansweredSentence(quiet).hasSuffix("Last week nothing went unanswered."))
    }
}
