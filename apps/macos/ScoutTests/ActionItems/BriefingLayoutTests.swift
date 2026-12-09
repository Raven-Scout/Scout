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

    @Test func aCardWithNothingToShowIsNotDrawn() {
        let emptyMeetings = Self.section(.meetings, title: "Meetings")
        let emptyDigest = Self.section(.digest, title: "Scout Digest — Dec 9 (14:05)")
        #expect(!BriefingRail.showsMeetings(emptyMeetings))
        #expect(!BriefingRail.showsDigest(emptyDigest))
        #expect(!BriefingRail.showsMeetings(nil))
        #expect(!BriefingRail.showsDigest(nil))
        #expect(BriefingRail.showsMeetings(Self.section(.meetings, title: "Meetings", tables: [Self.table])))
        #expect(BriefingRail.showsDigest(Self.section(.digest, title: "Digest", bullets: ["Ran twice"])))
    }
}
