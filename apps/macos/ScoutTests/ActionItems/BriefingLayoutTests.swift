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
        let today = try #require(calendar.date(from: DateComponents(year: 2024, month: 3, day: 5)))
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

    private typealias Key = BriefingRail.Content.RowKey

    @Test func aRowOpensWhenItHasAPrepLinkOrAFileFoundByItsName() {
        let linked = MeetingRow(id: 0, time: "09:30", name: "Platform standup", prepNote: "platform-standup/2026-12-09",
                                status: "upcoming")
        let bare = MeetingRow(id: 1, time: "14:00", name: "Client check-in", prepNote: nil, status: "")
        let found = MeetingRow(id: 2, time: "15:00", name: "Design review", prepNote: nil, status: "")
        let table = ActionSection.Table(
            headers: ["Time", "Meeting", "Prep", "Status"],
            rows: [["09:30", "Platform standup", "[[platform-standup/2026-12-09]]", "upcoming"],
                   ["14:00", "Client check-in", "", ""], ["15:00", "Design review", "", ""]])
        let meetings = Self.section(.meetings, title: "Meetings", tables: [table])
        let path = "knowledge-base/work/meetings/design-review/2026-12-09.md"
        let content = BriefingRail.Content(meetings: meetings, digest: nil, day: "2026-12-09")
            .withMeetingFiles(.init(spaces: [Key(table: 0, row: 0): "work", Key(table: 0, row: 2): "work"],
                                    files: [Key(table: 0, row: 2): path]))
        #expect(content.meetingRows.map(\.row) == [linked, bare, found])
        #expect(content.opens(Key(table: 0, row: 0)))
        #expect(!content.opens(Key(table: 0, row: 1)))
        #expect(content.opens(Key(table: 0, row: 2)))
        #expect(content.ref(for: Key(table: 0, row: 1)) == nil)
        #expect(content.ref(for: Key(table: 0, row: 0))?.target == "platform-standup/2026-12-09")
        #expect(content.ref(for: Key(table: 0, row: 2))?.target == path)
        #expect(content.ref(for: Key(table: 0, row: 2))?.name == "Design review")
    }

    /// Row ids count from 0 in every table: a file found for table 1's first row is not table 2's.
    @Test func aRowsPlaceIncludesItsTable() {
        let header = ["Time", "Meeting", "Prep", "Status"]
        let one = ActionSection.Table(headers: header, rows: [["09:00", "Design review", "", ""]])
        let two = ActionSection.Table(headers: header, rows: [["11:00", "Client check-in", "", ""]])
        let content = BriefingRail.Content(meetings: Self.section(.meetings, title: "Meetings", tables: [one, two]),
                                           digest: nil, day: "2026-12-09")
            .withMeetingFiles(.init(spaces: [Key(table: 0, row: 0): "work"],
                                    files: [Key(table: 0, row: 0): "knowledge-base/work/meetings/design-review/2026-12-09.md"]))
        #expect(content.meetingRows.map(\.key) == [Key(table: 0, row: 0), Key(table: 1, row: 0)])
        #expect(content.opens(Key(table: 0, row: 0)))
        #expect(!content.opens(Key(table: 1, row: 0)))
        #expect(content.ref(for: Key(table: 1, row: 0)) == nil)
    }

    /// A recurring row with no Prep link is equal on every day; what was found for one day is not another's.
    @Test func foundFilesAreOnlyCarriedWithinTheSameDay() {
        let table = ActionSection.Table(headers: ["Time", "Meeting", "Prep", "Status"],
                                        rows: [["15:00", "Design review", "", "confirmed"]])
        let meetings = Self.section(.meetings, title: "Meetings", tables: [table])
        let path = "knowledge-base/work/meetings/design-review/2026-12-09.md"
        let key = Key(table: 0, row: 0)
        let old = BriefingRail.Content(meetings: meetings, digest: nil, day: "2026-12-09")
            .withMeetingFiles(.init(spaces: [key: "work"], files: [key: path]))
        let sameDay = BriefingRail.Content(meetings: meetings, digest: nil, day: "2026-12-09").carrying(old)
        #expect(sameDay.opens(key))
        #expect(sameDay.meetingSpaces[key] == "work")
        let nextDay = BriefingRail.Content(meetings: meetings, digest: nil, day: "2026-12-10").carrying(old)
        #expect(!nextDay.opens(key))
        #expect(nextDay.meetingSpaces.isEmpty)
        #expect(nextDay.ref(for: key) == nil)
        let noDay = BriefingRail.Content(meetings: meetings, digest: nil).carrying(old)
        #expect(!noDay.opens(key))
    }

    /// A lookup that lands after the page moved to another day is dropped, never applied to that day's rows.
    @Test func aLateResultForAnotherDayIsNotApplied() {
        let table = ActionSection.Table(headers: ["Time", "Meeting", "Prep", "Status"],
                                        rows: [["15:00", "Design review", "", ""]])
        let meetings = Self.section(.meetings, title: "Meetings", tables: [table])
        let key = Key(table: 0, row: 0)
        let found = BriefingRail.Content.Found(spaces: [key: "work"], files: [key: "knowledge-base/work/meetings/design-review/2026-12-09.md"])
        let dayB = BriefingRail.Content(meetings: meetings, digest: nil, day: "2026-12-10")
        let rows = dayB.meetingRows
        #expect(!dayB.applying(found, day: "2026-12-09", rows: rows).opens(key))
        #expect(dayB.applying(found, day: "2026-12-10", rows: rows).opens(key))
        #expect(!dayB.applying(found, day: "2026-12-10", rows: []).opens(key))
    }

    /// The rail's day is the document's own date, not the page's clock or its picked day.
    @Test func theRailsDayIsTheDocumentsDate() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .current
        let date = try #require(calendar.date(from: DateComponents(year: 2024, month: 3, day: 5)))
        let table = ActionSection.Table(headers: ["Time", "Meeting", "Prep", "Status"],
                                        rows: [["15:00", "Design review", "", ""]])
        let doc = ActionItemsDocument(date: date, title: "Day", preamble: [],
                                      sections: [Self.section(.meetings, title: "Meetings", tables: [table])],
                                      sourceURL: URL(fileURLWithPath: "/tmp/day.md"), sourceBytes: 0)
        let content = BriefingRail.Content.make(for: doc, carrying: .empty)
        #expect(content.day == ActionItemsDay.stem(for: date))
        #expect(content.day != ActionItemsDay.stem(for: Date()))
        // What an earlier content found stays only for the document's own day.
        let key = Key(table: 0, row: 0)
        let old = BriefingRail.Content.make(for: doc, carrying: .empty)
            .withMeetingFiles(.init(spaces: [key: "work"], files: [key: "knowledge-base/work/meetings/design-review/2026-12-09.md"]))
        #expect(BriefingRail.Content.make(for: doc, carrying: old).opens(key))
    }

    /// Prep shows for a row that opens a file found by its name as for a linked row.
    @Test func aRowThatOpensShowsPrep() {
        typealias Row = BriefingRail.MeetingRailRow
        let bare = MeetingRow(id: 0, time: "15:00", name: "Design review", prepNote: nil, status: "")
        let linked = MeetingRow(id: 1, time: "09:00", name: "Standup", prepNote: "standup/2026-12-09", status: "")
        #expect(Row.prepLine(bare, opens: true) == .prep)
        #expect(Row.prepLine(bare, opens: false) == .none)
        #expect(Row.prepLine(linked, opens: true) == .prep)
    }

    @Test func aRowsValueIsItsSpaceAndStatus() {
        typealias Row = BriefingRail.MeetingRailRow
        #expect(Row.value(space: "work", status: "upcoming") == "Work, upcoming")
        #expect(Row.value(space: nil, status: "upcoming") == "upcoming")
        #expect(Row.value(space: "work", status: " ") == "Work")
        #expect(Row.value(space: nil, status: "") == "")
    }

    // MARK: lookup

    /// A vault with `knowledge-base/work/meetings/<slug>/<day>.md` for each pair.
    private static func vault(_ files: [(slug: String, day: String)]) throws -> URL {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("rail-lookup-\(UUID().uuidString)")
        for file in files {
            let url = root.appendingPathComponent("knowledge-base/work/meetings/\(file.slug)/\(file.day).md")
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try "# \(file.slug)\n".write(to: url, atomically: true, encoding: .utf8)
        }
        return root
    }

    private static func keyed(_ names: [String]) -> [BriefingRail.Content.KeyedRow] {
        names.enumerated().map {
            .init(key: Key(table: 0, row: $0.offset),
                  row: MeetingRow(id: $0.offset, time: "09:00", name: $0.element, prepNote: nil, status: ""))
        }
    }

    @Test func lookupFindsANameWithPunctuationByItsSlug() throws {
        let root = try Self.vault([("alex-priya-1-1", "2026-12-09")]); defer { try? FileManager.default.removeItem(at: root) }
        let found = try #require(BriefingRail.Content.lookup(rows: Self.keyed(["**Alex & Priya** 1:1"]),
                                                             day: "2026-12-09", scoutDirectory: root))
        #expect(found.files[Key(table: 0, row: 0)] == "knowledge-base/work/meetings/alex-priya-1-1/2026-12-09.md")
        #expect(found.spaces[Key(table: 0, row: 0)] == "work")
    }

    /// A row without a Prep link named as the meetings registry names its series (the link's alias) finds that
    /// series' file, as the Meetings page lists it under Today.
    @Test func lookupFindsARowNamedByTheRegistrysAlias() throws {
        let root = try Self.vault([("priya-1-1", "2026-12-09")]); defer { try? FileManager.default.removeItem(at: root) }
        let registry = root.appendingPathComponent(VaultLayout.meetingsRegistry)
        try FileManager.default.createDirectory(at: registry.deletingLastPathComponent(), withIntermediateDirectories: true)
        try """
            ## Active Recurring Meetings

            | Meeting | Space | Calendar match |
            |---------|-------|----------------|
            | [[priya-1-1\\|1:1 with Priya]] | work | 1:1 Priya |
            """.write(to: registry, atomically: true, encoding: .utf8)
        let found = try #require(BriefingRail.Content.lookup(rows: Self.keyed(["1:1 with Priya"]),
                                                             day: "2026-12-09", scoutDirectory: root))
        #expect(found.files[Key(table: 0, row: 0)] == "knowledge-base/work/meetings/priya-1-1/2026-12-09.md")
    }

    @Test func lookupIsForTheDayItIsAskedFor() throws {
        let root = try Self.vault([("design-review", "2026-12-08")]); defer { try? FileManager.default.removeItem(at: root) }
        let rows = Self.keyed(["Design review"])
        #expect(BriefingRail.Content.lookup(rows: rows, day: "2026-12-09", scoutDirectory: root) == .init())
        #expect(BriefingRail.Content.lookup(rows: rows, day: "2026-12-08", scoutDirectory: root)?.files.count == 1)
    }

    @Test func twoRowsWithTheSameNameFindTheSameFile() throws {
        let root = try Self.vault([("design-review", "2026-12-09")]); defer { try? FileManager.default.removeItem(at: root) }
        let found = try #require(BriefingRail.Content.lookup(rows: Self.keyed(["Design review", "Design review"]),
                                                             day: "2026-12-09", scoutDirectory: root))
        #expect(found.files[Key(table: 0, row: 0)] != nil)
        #expect(found.files[Key(table: 0, row: 0)] == found.files[Key(table: 0, row: 1)])
    }

    @Test func aCancelledLookupWritesNothing() async throws {
        let root = try Self.vault([("design-review", "2026-12-09")]); defer { try? FileManager.default.removeItem(at: root) }
        let rows = Self.keyed(["Design review"])
        let task = Task.detached { () -> BriefingRail.Content.Found? in
            while !Task.isCancelled { await Task.yield() }
            return BriefingRail.Content.lookup(rows: rows, day: "2026-12-09", scoutDirectory: root)
        }
        task.cancel()
        #expect(await task.value == nil)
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
