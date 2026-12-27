import Foundation
import Testing
@testable import Scout

/// What the Questions page lists, worked out without drawing it: the sections and their groups, the
/// filters, and the words on a card.
@Suite("Questions list model")
struct QuestionsListModelTests {
    /// Prague, as the fixture's `asked_at` offsets.
    private static let calendar: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "Europe/Prague")!
        return c
    }()
    private static let locale = Locale(identifier: "en_US")

    /// Wednesday 16 December 2026, noon in Prague.
    private static let today = ActionItemsDay.date(fromStem: "2026-12-16", timeZone: calendar.timeZone)!
        .addingTimeInterval(12 * 3600)

    private func fixture() throws -> QuestionsDocument { try QuestionsContractTests.fixture() }

    private func question(id: String = "q-000000000001", kind: String = "gap", reason: String = "head-only",
                          source: String = "marker", space: String? = "work", about: String? = nil,
                          due: String? = nil, askedAt: String? = "2026-12-13T11:00:00+01:00",
                          askedBy: String? = "consolidation", stale: Bool = false,
                          state: QuestionState = .open, snoozedUntil: String? = nil,
                          answer: Question.Answer? = nil) -> Question {
        Question(id: id, source: source, kind: kind, reason: reason, question: "Which vendor did Sam pick?",
                 file: "knowledge-base/work/projects/client-renewals.md", line: 3, heading: "People",
                 passage: "Sam chose a vendor.", space: space, about: about, due: due, askedAt: askedAt,
                 askedBy: askedBy, stale: stale, state: state, snoozedUntil: snoozedUntil, answer: answer)
    }

    // MARK: - Sections

    @Test func openIsGroupedByKindThenSnoozedThenWaiting() throws {
        let sections = QuestionsListModel.sections(document: try fixture(), kind: nil, space: nil)
        #expect(sections.map(\.title) == ["Open", "Snoozed", "Answered, waiting for the next run"])
        #expect(sections.map(\.count) == [5, 1, 3])
        let open = sections[0]
        #expect(open.groups.map(\.title) == ["Knowledge gap", "Your decision", "From the digest"])
        #expect(open.groups[0].questions.map(\.id) == ["q-8a9c4992a411", "q-bcc10157958b"])
        // The engine's order inside a group: the due question first.
        #expect(open.groups[1].questions.map(\.id) == ["q-6ca748e18769", "q-eb0173b57335"])
        #expect(open.groups[2].questions.map(\.id) == ["q-905a114107a0"])
        #expect(sections[1].groups.flatMap(\.questions).map(\.id) == ["q-03a5c0c22d59"])
        #expect(sections[2].groups.flatMap(\.questions).map(\.id) == ["q-fa89c7af0d6f", "q-4d7303e57005", "q-b9bdfa54d7e2"])
        // Snoozed and waiting are one list each, with no kind headings.
        #expect(sections[1].groups.map(\.title) == [nil])
        #expect(sections[2].groups.map(\.title) == [nil])
        #expect(sections.map(\.emptyLine) == [nil, nil, nil])
    }

    @Test func theKindFilterKeepsOneKindInEverySection() throws {
        let gaps = QuestionsListModel.sections(document: try fixture(), kind: "gap", space: nil)
        #expect(gaps.map(\.title) == ["Open", "Snoozed", "Answered, waiting for the next run"])
        #expect(gaps[0].groups.map(\.title) == ["Knowledge gap"])
        #expect(gaps.map(\.count) == [2, 1, 2])
        let decisions = QuestionsListModel.sections(document: try fixture(), kind: "decision", space: nil)
        // Nothing snoozed is a decision: the section goes.
        #expect(decisions.map(\.title) == ["Open", "Answered, waiting for the next run"])
        #expect(decisions[0].groups.map(\.title) == ["Your decision"])
        #expect(decisions[1].groups.flatMap(\.questions).map(\.id) == ["q-b9bdfa54d7e2"])
    }

    @Test func theSpaceFilterKeepsOneSpace() throws {
        let personal = QuestionsListModel.sections(document: try fixture(), kind: nil, space: "personal")
        #expect(personal.map(\.title) == ["Open", "Answered, waiting for the next run"])
        #expect(personal[0].groups.flatMap(\.questions).map(\.id) == ["q-eb0173b57335"])
        #expect(personal[1].groups.flatMap(\.questions).map(\.id) == ["q-fa89c7af0d6f"])
        // A digest question has no space: a space filter hides it, as the briefing's does an item without one.
        let work = QuestionsListModel.sections(document: try fixture(), kind: nil, space: "work")
        #expect(!work[0].groups.map(\.title).contains("From the digest"))
    }

    @Test func theSpacesOfferedAreTheQuestionsOwn() throws {
        #expect(QuestionsListModel.spaces(in: try fixture()) == ["work", "personal"])
    }

    @Test func nothingOpenSaysSo() throws {
        // The only personal gap is dismissed: waiting, not open.
        let sections = QuestionsListModel.sections(document: try fixture(), kind: "gap", space: "personal")
        #expect(sections.map(\.title) == ["Open", "Answered, waiting for the next run"])
        #expect(sections[0].title == "Open")
        #expect(sections[0].count == 0)
        #expect(sections[0].groups.isEmpty)
        #expect(sections[0].emptyLine == "Nothing open. Scout will ask here when it needs you.")
        #expect(QuestionsListModel.emptyOpen == "Nothing open. Scout will ask here when it needs you.")
    }

    @Test func aDigestQuestionSitsUnderFromTheDigest() {
        let doc = QuestionsDocument(
            schemaVersion: 1, kinds: [], counts: .init(open: 1, snoozed: 0, waiting: 0),
            questions: [question(kind: "unsorted", reason: "digest", source: "digest", space: nil)],
            malformed: [], reasked: [])
        let sections = QuestionsListModel.sections(document: doc, kind: nil, space: nil)
        #expect(sections.map(\.title) == ["Open"])
        #expect(sections[0].groups.map(\.title) == ["From the digest"])
    }

    @Test func aKindTheTableDoesNotKnowStillShows() {
        let doc = QuestionsDocument(
            schemaVersion: 1, kinds: [], counts: .init(open: 1, snoozed: 0, waiting: 0),
            questions: [question(kind: "hunch", reason: "gut-feel")], malformed: [], reasked: [])
        let open = QuestionsListModel.sections(document: doc, kind: nil, space: nil)[0]
        #expect(open.groups.map(\.title) == ["Hunch"])
        #expect(QuestionsListModel.reasonLabel(for: doc.questions[0], in: doc) == "Gut feel")
    }

    // MARK: - Card words

    @Test func reasonLabelsComeFromTheEnginesTable() throws {
        let doc = try fixture()
        let byId = Dictionary(uniqueKeysWithValues: doc.questions.map { ($0.id, $0) })
        #expect(QuestionsListModel.reasonLabel(for: byId["q-8a9c4992a411"]!, in: doc) == "Records disagree")
        #expect(QuestionsListModel.reasonLabel(for: byId["q-6ca748e18769"]!, in: doc) == "Needs your go-ahead")
        #expect(QuestionsListModel.reasonLabel(for: byId["q-905a114107a0"]!, in: doc) == "From the digest")
    }

    @Test func linksAndTagsReadAsText() {
        #expect(QuestionsListModel.displayText("Does the renewal for [[Priya]] still need a quote?")
                == "Does the renewal for Priya still need a quote?")
        #expect(QuestionsListModel.displayText("Ask [[people/sam|Sam]] about [[work/projects/client-renewals.md]]")
                == "Ask Sam about client-renewals")
        #expect(QuestionsListModel.displayText("Renewal letter for [#RENEW]") == "Renewal letter for #RENEW")
        #expect(QuestionsListModel.displayText("Did you pay [#TAXDUE] for [[Alex]]?") == "Did you pay #TAXDUE for Alex?")
        // Not a tag: lowercase, or a footnote-like bracket, stays as written.
        #expect(QuestionsListModel.displayText("Is [#x] or [1] a tag?") == "Is [#x] or [1] a tag?")
        #expect(QuestionsListModel.displayText("Plain question?") == "Plain question?")
    }

    @Test func aCardsQuestionAndPassageAreCleaned() {
        let q = Question(id: "q-1", source: "marker", kind: "gap", reason: "head-only",
                         question: "Does the renewal for [[Priya]] still need a quote?", file: "f.md", line: 1,
                         heading: nil, passage: "Renewal letter for [#RENEW]", space: "work", about: "RENEW",
                         due: nil, askedAt: nil, askedBy: nil, stale: false, state: .open, snoozedUntil: nil,
                         answer: nil)
        #expect(QuestionsListModel.questionText(q) == "Does the renewal for Priya still need a quote?")
        #expect(QuestionsListModel.passageText(q) == "Renewal letter for #RENEW")
        let bare = question()
        #expect(QuestionsListModel.passageText(bare) == "Sam chose a vendor.")
    }

    @Test func theMetaTagsLeaveTheReasonOffADigestCard() throws {
        let doc = try fixture()
        let byId = Dictionary(uniqueKeysWithValues: doc.questions.map { ($0.id, $0) })
        let tags = { (id: String) in
            QuestionsListModel.metaTags(for: byId[id]!, in: doc, today: Self.today, calendar: Self.calendar)
        }
        #expect(tags("q-bcc10157958b") == ["Outside Scout's reach", "about #RENEW",
                                           "asked by the 11:00 consolidation, 3 days ago"])
        // The group heading already says "From the digest".
        #expect(tags("q-905a114107a0") == ["about #RENEW"])
    }

    @Test func onlyAnOpenQuestionIsOpen() throws {
        let doc = try fixture()
        #expect(QuestionsListModel.isOpen("q-8a9c4992a411", in: doc))
        #expect(!QuestionsListModel.isOpen("q-03a5c0c22d59", in: doc))   // snoozed
        #expect(!QuestionsListModel.isOpen("q-4d7303e57005", in: doc))   // answered
        #expect(!QuestionsListModel.isOpen("q-gone", in: doc))
        #expect(!QuestionsListModel.isOpen("q-8a9c4992a411", in: nil))
    }

    @Test func stamps() {
        #expect(QuestionsListModel.stamp(for: question(state: .answered)) == "ANSWERED")
        #expect(QuestionsListModel.stamp(for: question(state: .deciding)) == "SCOUT DECIDES")
        #expect(QuestionsListModel.stamp(for: question(state: .dismissed)) == "DISMISSED")
        #expect(QuestionsListModel.stamp(for: question(state: .open)) == "")
    }

    @Test func aboutNamesTheActionItem() {
        #expect(QuestionsListModel.aboutLine(for: question(about: "RENEW")) == "about #RENEW")
        #expect(QuestionsListModel.aboutLine(for: question(about: nil)) == nil)
    }

    @Test func theAskedLineNamesTheRunAndHowLongAgo() {
        let asked = { (q: Question) in
            QuestionsListModel.askedLine(for: q, today: Self.today, calendar: Self.calendar)
        }
        #expect(asked(question()) == "asked by the 11:00 consolidation, 3 days ago")
        // A schedule's run reads as its kind, at the hour the run started.
        #expect(asked(question(askedAt: "2026-12-13T11:08:33+01:00", askedBy: "morning-consolidation"))
                == "asked by the 11:00 consolidation, 3 days ago")
        #expect(asked(question(askedAt: "2026-12-15T08:24:00+01:00", askedBy: "weekend-briefing"))
                == "asked by the 08:00 briefing, yesterday")
        #expect(asked(question(askedAt: "2026-12-16T19:20:00+01:00", askedBy: "dreaming-nightly"))
                == "asked by the 19:00 dreaming, today")
        // A slot key that names no run kind reads as written.
        #expect(asked(question(askedAt: "2026-12-13T14:06:00+01:00", askedBy: "weekly-review"))
                == "asked by the 14:00 weekly review, 3 days ago")
        // The owner's own commit.
        #expect(asked(question(askedBy: nil)) == "asked 3 days ago")
        #expect(asked(question(askedAt: "2026-12-16T09:00:00+01:00", askedBy: nil)) == "asked today")
        // No git, or not committed yet.
        #expect(asked(question(askedAt: nil, askedBy: nil)) == nil)
        #expect(asked(question(askedAt: nil, askedBy: "consolidation")) == nil)
    }

    @Test func aDueQuestionShowsByWhen() {
        let due = { (d: String?) in
            QuestionsListModel.dueLabel(for: question(due: d), today: Self.today, calendar: Self.calendar,
                                        locale: Self.locale)
        }
        #expect(due("2026-12-18") == DueDate.Label(text: "by Fri", urgency: .later))
        #expect(due("2026-12-16") == DueDate.Label(text: "by today", urgency: .today))
        #expect(due("2026-12-17") == DueDate.Label(text: "by tomorrow", urgency: .later))
        #expect(due("2026-12-30") == DueDate.Label(text: "by Wed 30 Dec", urgency: .later))
        #expect(due("2026-12-14") == DueDate.Label(text: "2 days late", urgency: .late))
        #expect(due(nil) == nil)
        #expect(due("soon") == nil)
    }

    @Test func aStaleQuestionSaysItHasBeenOpenAWeek() {
        #expect(QuestionsListModel.staleLine(for: question(stale: true)) == "open for a week")
        #expect(QuestionsListModel.staleLine(for: question(stale: false)) == nil)
    }

    @Test func aSnoozedQuestionSaysUntilWhen() {
        let until = { (d: String?) in
            QuestionsListModel.snoozedLine(for: question(state: .snoozed, snoozedUntil: d), today: Self.today,
                                           calendar: Self.calendar, locale: Self.locale)
        }
        #expect(until("2026-12-17") == "until tomorrow")
        #expect(until("2026-12-19") == "until Sat")
        #expect(until("2026-12-30") == "until Wed 30 Dec")
        #expect(until(nil) == "snoozed")
    }

    @Test func theKindFilterOptions() {
        #expect(QuestionsListModel.kindOptions.map(\.label) == ["All", "Knowledge gaps", "Decisions"])
        #expect(QuestionsListModel.kindOptions.map(\.value) == [nil, "gap", "decision"])
    }

    @Test func pageCopy() {
        #expect(QuestionsListModel.subtitle == "What Scout could not decide without you. Answer here; the next run reads it.")
        #expect(QuestionsListModel.engineTooOld == "Questions need a newer Scout engine. Update Scout to see what Scout is asking.")
        #expect(QuestionsListModel.failed("Error: lock busy") == "Couldn't read the questions: lock busy")
    }

    @Test func theMalformedLineCountsWhatCouldNotBeRead() {
        #expect(QuestionsListModel.malformedLine(0) == nil)
        #expect(QuestionsListModel.malformedLine(1) == "1 question Scout wrote could not be read; the next run fixes it.")
        #expect(QuestionsListModel.malformedLine(2) == "2 questions Scout wrote could not be read; the next run fixes them.")
    }
}
