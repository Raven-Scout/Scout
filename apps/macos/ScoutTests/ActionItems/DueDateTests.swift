import Foundation
import Testing
@testable import Scout

@Suite("Due dates")
struct DueDateTests {
    private var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }

    private func day(_ day: Int) -> Date {
        calendar.date(from: DateComponents(year: 2026, month: 12, day: day))!
    }

    @Test func labels() {
        let cases: [(Int, String, DueDate.Urgency)] = [
            (8, "3 days late", .late), (10, "1 day late", .late), (11, "Today", .today),
            (12, "Tomorrow", .later), (18, "Fri 18 Dec", .later)
        ]
        for (due, text, urgency) in cases {
            #expect(DueDate.label(due: day(due), day: day(11), calendar: calendar,
                                  locale: Locale(identifier: "en_US_POSIX")) == DueDate.Label(text: text, urgency: urgency))
        }
    }

    @Test func anInvalidDateIsNil() {
        #expect(DueDate.parse("due 2026-02-30", near: day(11), calendar: calendar) == nil)
    }

    @Test func theFirstDueWins() {
        #expect(DueDate.parse("due 2026-12-18, was due 2026-12-01", near: day(11), calendar: calendar) == day(18))
    }
}
