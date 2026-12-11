import Foundation
import Testing
@testable import Scout

/// Today's meetings and the Scout Digest leave the list for a rail: beside the list when both fit,
/// below its last section when they do not.
@Suite("Daily Briefing rail layout")
struct BriefingLayoutTests {

    private static func section(_ kind: ActionSection.Kind, title: String, bullets: [String] = [],
                                tables: [ActionSection.Table] = []) -> ActionSection {
        ActionSection(
            id: ActionItemsParser.stableID("rail|s|\(title)"), emoji: "", title: title, kind: kind,
            tasks: [], bullets: bullets, tables: tables, subheads: [], collapsed: [],
            // As the parser groups them: bullets under no `### ` heading.
            bulletGroups: bullets.isEmpty ? [] : [.init(subhead: nil, bullets: bullets)]
        )
    }

    private static let table = ActionSection.Table(
        headers: ["Time", "Meeting", "Prep", "Status"],
        rows: [["09:00", "Planning with Alex", "[[platform-standup/2026-12-09]]", "confirmed"]]
    )

    @Test func railSitsBesideAWideList() {
        #expect(BriefingLayout.railBeside(pageWidth: 900))
        #expect(BriefingLayout.railBeside(pageWidth: 1280))
    }

    @Test func railGoesBelowANarrowList() {
        #expect(!BriefingLayout.railBeside(pageWidth: 899))
        #expect(!BriefingLayout.railBeside(pageWidth: 0))
    }

    @Test func railTakesTheFirstMeetingsAndDigestSections() {
        let urgent = Self.section(.urgent, title: "Urgent")
        let meetings = Self.section(.meetings, title: "Meetings", tables: [Self.table])
        let digest = Self.section(.digest, title: "Scout Digest — Dec 9 (14:05)", bullets: ["Ran twice"])
        let laterMeetings = Self.section(.meetings, title: "More meetings", tables: [Self.table])
        let laterDigest = Self.section(.digest, title: "Older digest", bullets: ["Ran once"])
        let rail = BriefingLayout.railSections([urgent, meetings, digest, laterMeetings, laterDigest])
        #expect(rail.meetings == meetings)
        #expect(rail.digest == digest)
    }

    @Test func aDayWithoutMeetingsOrDigestHasNoRailSections() {
        let rail = BriefingLayout.railSections([
            Self.section(.urgent, title: "Urgent"), Self.section(.todo, title: "To Do"),
            Self.section(.neutral, title: "Vendor follow-ups", bullets: ["Ask Alex about the quote"]),
        ])
        #expect(rail.meetings == nil)
        #expect(rail.digest == nil)
    }

    /// "One list" merges sections into one by concatenating their tables and bullets. Meetings and the
    /// digest are not merged, so removing the rail sections by id leaves none of their content in the list.
    @Test func oneListGroupingKeepsMeetingsAndDigestOutOfTheMergedSection() {
        let urgent = Self.section(.urgent, title: "Urgent")
        let meetings = Self.section(.meetings, title: "Meetings", tables: [Self.table])
        let digest = Self.section(.digest, title: "Scout Digest — Dec 9 (14:05)", bullets: ["Ran twice"])
        let arranged = ActionItemsArrangement.arrange(
            [urgent, meetings, digest], parents: [:], sort: .fileOrder, grouping: .none)
        let rail = BriefingLayout.railSections([urgent, meetings, digest])
        let ids = Set([rail.meetings?.id, rail.digest?.id].compactMap { $0 })
        let left = arranged.sections.filter { !ids.contains($0.id) }
        #expect(!left.flatMap(\.tables).contains(Self.table))
        #expect(!left.flatMap(\.bullets).contains("Ran twice"))
        #expect(left.map(\.id) == [ActionItemsArrangement.mergedSectionID])
    }

    // MARK: - Card text

    @Test func theDigestTimeComesFromItsTitle() {
        #expect(BriefingRail.digestTime(title: "Scout Digest — Dec 9 (14:05)") == "14:05")
        #expect(BriefingRail.digestTime(title: "Scout Digest (7:30)") == "7:30")
        #expect(BriefingRail.digestTime(title: "Scout Digest") == nil)
    }

    /// The card's link to the digest page names how many files there are only when the card hides some.
    @Test func fullDigestNamesTheCountOnlyWhenRowsAreHidden() {
        #expect(BriefingRail.DigestCard.moreLabel(fileCount: 0) == "Full digest")
        #expect(BriefingRail.DigestCard.moreLabel(fileCount: 2) == "Full digest")
        #expect(BriefingRail.DigestCard.moreLabel(fileCount: 3) == "Full digest")
        #expect(BriefingRail.DigestCard.moreLabel(fileCount: 4) == "Full digest (4)")
        #expect(BriefingRail.DigestCard.moreLabel(fileCount: 5) == "Full digest (5)")
    }

    @Test func theMeetingsTitleNamesAnotherDay() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "UTC"))
        let today = try #require(calendar.date(from: DateComponents(year: 2026, month: 12, day: 9)))
        let yesterday = try #require(calendar.date(from: DateComponents(year: 2026, month: 12, day: 8)))
        let locale = Locale(identifier: "en_US")
        #expect(BriefingRail.meetingsTitle(day: today, today: today, locale: locale, calendar: calendar)
                == "Meetings today")
        #expect(BriefingRail.meetingsTitle(day: yesterday, today: today, locale: locale, calendar: calendar)
                == "Meetings on 8 Dec")
    }

    private static func showsDigest(_ section: ActionSection?) -> Bool {
        BriefingRail.showsDigest(section, content: section.map(DigestContent.init(section:)))
    }

    private static func rail(meetings: ActionSection?, digest: ActionSection?) -> BriefingRail {
        BriefingRail(meetings: meetings, digest: digest, openMeeting: { _ in }, openDigestNote: { _ in },
                     openDigest: {})
    }

    /// The page works the rail out once per document: the meeting rows, the digest split and its time.
    @Test func railContentIsWorkedOutFromTheDocument() {
        let other = ActionSection.Table(headers: ["Who", "When"], rows: [["Sam", "later"]])
        let meetings = Self.section(.meetings, title: "Meetings", tables: [Self.table, other])
        let digest = Self.section(.digest, title: "Scout Digest — Dec 9 (14:05)", bullets: ["Ran twice"])
        let todo = Self.section(.todo, title: "To Do")
        let content = BriefingRail.Content(sections: [todo, meetings, digest])
        #expect(content.meetings == meetings)
        #expect(content.meetingTables == [
            .rows([MeetingRow(id: 0, time: "09:00", name: "Planning with Alex",
                              prepNote: "platform-standup/2026-12-09", status: "confirmed")]),
            .raw(other),
        ])
        #expect(content.digest == digest)
        #expect(content.digestContent == DigestContent(section: digest))
        #expect(content.digestTime == "14:05")
        #expect(content.hasContent)
        #expect(!BriefingRail.Content(sections: [todo]).hasContent)
        #expect(BriefingRail.Content.empty == BriefingRail.Content(sections: []))
    }

    @Test func aMeetingRowNamesItselfForVoiceOver() {
        let row = MeetingRow(id: 0, time: "09:30", name: "**Platform** standup", prepNote: "platform-standup/2026-12-09",
                             status: "upcoming")
        #expect(BriefingRail.MeetingsCard.rowLabel(row) == "Platform standup, 09:30, open the meeting")
    }

    @Test func aRowOpensWhenItHasAPrepLinkOrAFileFoundByItsName() {
        let linked = MeetingRow(id: 0, time: "09:30", name: "Platform standup", prepNote: "platform-standup/2026-12-09",
                                status: "upcoming")
        let bare = MeetingRow(id: 1, time: "14:00", name: "Client check-in", prepNote: nil, status: "")
        let found = MeetingRow(id: 2, time: "15:00", name: "Design review", prepNote: nil, status: "")
        let content = BriefingRail.Content(meetings: nil, digest: nil)
            .withMeetingFiles(spaces: [0: "work", 2: "work"],
                              files: [2: "knowledge-base/work/meetings/design-review/2026-12-09.md"])
        #expect(content.meetingSpaces == [0: "work", 2: "work"])
        #expect(content.opens(linked))
        #expect(!content.opens(bare))
        #expect(content.opens(found))
        #expect(content.ref(for: bare) == nil)
        #expect(content.ref(for: linked)?.target == "platform-standup/2026-12-09")
        #expect(content.ref(for: found)?.target == "knowledge-base/work/meetings/design-review/2026-12-09.md")
        #expect(content.ref(for: found)?.name == "Design review")
    }

    @Test func aCardWithNothingToShowIsNotDrawn() {
        let emptyMeetings = Self.section(.meetings, title: "Meetings")
        let emptyDigest = Self.section(.digest, title: "Scout Digest — Dec 9 (14:05)")
        #expect(!BriefingRail.showsMeetings(emptyMeetings))
        #expect(!Self.showsDigest(emptyDigest))
        #expect(!BriefingRail.showsMeetings(nil))
        #expect(!Self.showsDigest(nil))
        #expect(!Self.rail(meetings: emptyMeetings, digest: emptyDigest).hasContent)
        #expect(BriefingRail.showsMeetings(Self.section(.meetings, title: "Meetings", tables: [Self.table])))
        #expect(Self.showsDigest(Self.section(.digest, title: "Digest", bullets: ["Ran twice"])))
    }

    /// Meetings files each day's as-run table under a `<details>`: a section holding only that still gets
    /// its card, and so does a digest holding only an archived block. An empty archive is nothing to draw.
    @Test func aSectionWithOnlyAnArchiveStillGetsItsCard() {
        func archived(_ kind: ActionSection.Kind, _ group: ActionSection.CollapsedGroup) -> ActionSection {
            ActionSection(id: ActionItemsParser.stableID("rail|s|archived-\(kind)"), emoji: "", title: "Archived",
                          kind: kind, tasks: [], bullets: [], tables: [], subheads: [], collapsed: [group])
        }
        let asRun = ActionSection.CollapsedGroup(
            id: ActionItemsParser.stableID("rail|g|as-run"), summary: "Yesterday, the as-run table",
            tasks: [], bullets: [], tables: [Self.table])
        let notes = ActionSection.CollapsedGroup(
            id: ActionItemsParser.stableID("rail|g|notes"), summary: "Earlier digest",
            tasks: [], bullets: ["Ran once"], tables: [])
        let empty = ActionSection.CollapsedGroup(
            id: ActionItemsParser.stableID("rail|g|empty"), summary: "Nothing", tasks: [], bullets: [], tables: [])
        #expect(BriefingRail.showsMeetings(archived(.meetings, asRun)))
        #expect(Self.showsDigest(archived(.digest, notes)))
        #expect(!BriefingRail.showsMeetings(archived(.meetings, empty)))
        #expect(Self.rail(meetings: archived(.meetings, asRun), digest: nil).hasContent)
    }
}
