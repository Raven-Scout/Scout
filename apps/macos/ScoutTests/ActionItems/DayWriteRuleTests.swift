import Foundation
import Testing
@testable import Scout

@Suite("Day write rule")
struct DayWriteRuleTests {
    private static let cal: Calendar = {
        var c = Calendar(identifier: .iso8601)
        c.timeZone = TimeZone(identifier: "Europe/Prague")!
        return c
    }()

    private static func date(_ d: Int, _ h: Int, _ m: Int) -> Date {
        Self.cal.date(from: DateComponents(year: 2026, month: 12, day: d, hour: h, minute: m))!
    }

    private func allows(_ displayed: Date, _ today: Date) -> Bool {
        DayWriteRule.allowsWrites(displayed: displayed, today: today, calendar: Self.cal)
    }

    @Test func todayAllowsWrites() {
        #expect(allows(Self.date(9, 0, 0), Self.date(9, 0, 0)))
        #expect(allows(Self.date(9, 0, 0), Self.date(9, 23, 59)))
        #expect(allows(Self.date(9, 23, 59), Self.date(9, 0, 0)))
    }

    @Test func yesterdayIsReadOnly() {
        #expect(!allows(Self.date(8, 0, 0), Self.date(9, 0, 0)))
        #expect(!allows(Self.date(8, 23, 59), Self.date(9, 0, 0)))
    }

    @Test func tomorrowAllowsWrites() {
        #expect(allows(Self.date(10, 0, 0), Self.date(9, 12, 0)))
    }

    @Test func midnightTurnsTheOpenDayReadOnly() {
        let displayed = Self.date(8, 0, 0)
        #expect(allows(displayed, Self.date(8, 23, 59)))
        #expect(!allows(displayed, Self.date(9, 0, 1)))
    }

    @Test func writesNeedBothAWorkingEngineAndAWritableDay() {
        let today = Self.date(9, 0, 0), yesterday = Self.date(8, 0, 0)
        let failed = ActionItemsEnvironmentResult(ok: false, message: "scoutctl not found")
        #expect(ActionItemsView.writesEnabled(.okResult, displayed: today, today: today))
        #expect(!ActionItemsView.writesEnabled(.okResult, displayed: yesterday, today: today))
        #expect(!ActionItemsView.writesEnabled(failed, displayed: today, today: today))
    }

    @Test func aRefusedWriteNamesItsCause() {
        let today = Self.date(9, 0, 0), yesterday = Self.date(8, 0, 0)
        let failed = ActionItemsEnvironmentResult(ok: false, message: "scoutctl not found")
        let earlier = ActionItemsView.refusal(.okResult, displayed: yesterday, today: today)
        #expect(earlier.reason == .earlierDay)
        #expect(earlier.errorDescription == "This day is read only. Go to today to change action items.")
        #expect(WriteProblem.from(earlier, action: "mark done").message
                == "This day is read only. Go to today to change action items.")
        // A failed engine check keeps its own wording, even on an earlier day.
        for displayed in [today, yesterday] {
            let engine = ActionItemsView.refusal(failed, displayed: displayed, today: today)
            #expect(engine == ActionItemsWritesOffError())
            #expect(WriteProblem.from(engine, action: "mark done").message.contains("engine check"))
        }
    }

    @Test func bannerNamesTheDayAndTheRule() {
        let day = Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 8, hour: 12))!
        #expect(EarlierDayBanner.title(for: day, locale: Locale(identifier: "en_US")) == "Tuesday, December 8")
        #expect(EarlierDayBanner.body
                == "This is an earlier day, so it is read only. Change action items on today's page.")
    }
}
