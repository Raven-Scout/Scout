import Testing
import Foundation
@testable import Scout

@Suite("Note frontmatter dates")
struct NoteFrontmatterTests {
    private let zone = TimeZone(identifier: "Europe/Prague")!
    private let locale = Locale(identifier: "en_US")
    private var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        return calendar
    }

    private func day(_ date: Date?) -> String? {
        date.map { NoteFrontmatter.dayString($0, calendar: calendar, locale: locale) }
    }

    @Test func readsCreatedAndUpdatedDays() {
        let note = NoteFrontmatter(
            text: "---\ntag: XI7391\ncreated: 2026-11-30\nupdated: 2026-12-08\n---\nBody", timeZone: zone)
        #expect(day(note.created) == "November 30, 2026")
        #expect(day(note.updated) == "December 8, 2026")
    }

    @Test func readsADateTime() {
        let note = NoteFrontmatter(text: "---\nupdated: 2026-12-08T07:30:00+01:00\n---\nBody", timeZone: zone)
        #expect(day(note.updated) == "December 8, 2026")
        #expect(note.created == nil)
    }

    @Test func noFrontmatterMeansNoDates() {
        let note = NoteFrontmatter(text: "Body\ncreated: 2026-11-30", timeZone: zone)
        #expect(note.created == nil)
        #expect(note.updated == nil)
    }

    @Test func anUnreadableDateIsNil() {
        let note = NoteFrontmatter(text: "---\nupdated: soon\n---\nBody", timeZone: zone)
        #expect(note.updated == nil)
    }

    private func iso(_ date: Date?, in id: String) -> String {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: id)!
        return NoteFrontmatter.dayString(date!, calendar: c, locale: locale)
    }

    @Test func aDateOnlyIsMidnightInTheGivenZone() {
        let text = "---\nupdated: 2026-12-08\n---\n"
        let la = NoteFrontmatter(text: text, timeZone: TimeZone(identifier: "America/Los_Angeles")!)
        let utc = NoteFrontmatter(text: text, timeZone: TimeZone(identifier: "UTC")!)
        #expect(iso(la.updated, in: "America/Los_Angeles") == "December 8, 2026")
        #expect(la.updated == utc.updated?.addingTimeInterval(8 * 3600))
    }

    @Test func aDateTimeWithAnOffsetKeepsItsInstant() {
        let note = NoteFrontmatter(text: "---\nupdated: 2026-12-08T23:30:00-08:00\n---\n",
                                   timeZone: TimeZone(identifier: "America/Los_Angeles")!)
        #expect(iso(note.updated, in: "America/Los_Angeles") == "December 8, 2026")
        #expect(iso(note.updated, in: "UTC") == "December 9, 2026")
    }

    @Test func aDateTimeWithNoOffsetIsReadInTheGivenZone() {
        let la = TimeZone(identifier: "America/Los_Angeles")!
        let note = NoteFrontmatter(text: "---\nupdated: 2026-12-08T23:30:00\n---\n", timeZone: la)
        #expect(iso(note.updated, in: "America/Los_Angeles") == "December 8, 2026")
        #expect(iso(note.updated, in: "UTC") == "December 9, 2026")
    }

    @Test func quotedValuesAreRead() {
        let note = NoteFrontmatter(text: "---\ncreated: \"2026-11-30\"\nupdated: '2026-12-08'\n---\n", timeZone: zone)
        #expect(day(note.created) == "November 30, 2026")
        #expect(day(note.updated) == "December 8, 2026")
    }

    @Test func crlfLinesAreRead() {
        let note = NoteFrontmatter(text: "---\r\ncreated: 2026-11-30\r\nupdated: 2026-12-08\r\n---\r\nBody", timeZone: zone)
        #expect(day(note.created) == "November 30, 2026")
        #expect(day(note.updated) == "December 8, 2026")
    }

    @Test func aFenceInsideTheBodyIsNotFrontmatter() {
        let note = NoteFrontmatter(text: "Intro\n---\nupdated: 2026-12-08\n---\n", timeZone: zone)
        #expect(note.updated == nil)
    }

    @Test func anUnclosedFenceMeansNoDates() {
        let note = NoteFrontmatter(text: "---\nupdated: 2026-12-08\nBody", timeZone: zone)
        #expect(note.updated == nil)
    }

    @Test func anOffsetDifferentFromTheZoneIsHonoured() {
        let note = NoteFrontmatter(text: "---\nupdated: 2026-12-09T02:00:00+09:00\n---\n",
                                   timeZone: TimeZone(identifier: "America/Los_Angeles")!)
        #expect(iso(note.updated, in: "America/Los_Angeles") == "December 8, 2026")
        #expect(iso(note.updated, in: "UTC") == "December 8, 2026")
        #expect(note.updated == ISO8601DateFormatter().date(from: "2026-12-08T17:00:00Z"))
    }
}

extension NoteFrontmatterTests {
    @Test func readsTheSpace() {
        #expect(NoteFrontmatter(text: "---\nspace: svj\n---").space == "svj")
        #expect(NoteFrontmatter(text: "---\nspace: \"Personal\"\n---").space == "personal")
        #expect(NoteFrontmatter(text: "---\nspace: two words\n---").space == nil)
        #expect(NoteFrontmatter(text: "---\ntag: XI7391\n---").space == nil)
    }
}
