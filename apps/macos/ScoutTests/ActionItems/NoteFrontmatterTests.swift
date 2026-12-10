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
}
