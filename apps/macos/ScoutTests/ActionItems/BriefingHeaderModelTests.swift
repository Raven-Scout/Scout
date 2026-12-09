import Foundation
import Testing
@testable import Scout

/// The Daily Briefing's own header: when it collapses, and the words it shows.
@Suite("Daily Briefing header")
struct BriefingHeaderModelTests {

    private static let locale = Locale(identifier: "en_US")

    private static var calendar: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }

    private static func date(_ day: Int, _ hour: Int = 0, _ minute: Int = 0) -> Date {
        calendar.date(from: DateComponents(year: 2026, month: 12, day: day, hour: hour, minute: minute))!
    }

    @Test func collapsesPastTheThresholdAndStaysCollapsed() {
        #expect(!BriefingHeaderModel.isCollapsed(was: false, offset: 70))
        #expect(BriefingHeaderModel.isCollapsed(was: false, offset: 71))
        #expect(BriefingHeaderModel.isCollapsed(was: true, offset: 30))
        #expect(BriefingHeaderModel.isCollapsed(was: true, offset: 8))
        #expect(!BriefingHeaderModel.isCollapsed(was: true, offset: 7))
    }

    /// A list that would stop being scrollable past the threshold once the header gives its height back
    /// never collapses, so collapsing cannot pull the offset back under `expandBefore`.
    @Test func aShortListNeverCollapses() {
        let slack = BriefingHeaderModel.collapseAfter + BriefingHeaderModel.headerGivesBack
        #expect(!BriefingHeaderModel.canCollapse(contentHeight: 600 + slack, viewportHeight: 600))
        #expect(BriefingHeaderModel.canCollapse(contentHeight: 601 + slack, viewportHeight: 600))
        #expect(!BriefingHeaderModel.canCollapse(contentHeight: 300, viewportHeight: 600))
    }

    @Test func dayTitleIsWeekdayMonthDay() {
        #expect(BriefingHeaderModel.dayTitle(Self.date(8), calendar: Self.calendar, locale: Self.locale)
                == "Tuesday, December 8")
    }

    @Test func statusLineForToday() {
        let line = BriefingHeaderModel.statusLine(day: Self.date(8), today: Self.date(8),
                                                  fileModified: Self.date(8, 7, 30),
                                                  calendar: Self.calendar, locale: Self.locale)
        #expect(line == "Today · Week 50 · Q4 · updated 07:30")
    }

    @Test func statusLineForAnEarlierDay() {
        let line = BriefingHeaderModel.statusLine(day: Self.date(8), today: Self.date(9),
                                                  fileModified: Self.date(8, 19, 6),
                                                  calendar: Self.calendar, locale: Self.locale)
        #expect(line.hasPrefix("Earlier day"))
        #expect(line == "Earlier day · Week 50 · Q4 · updated 19:06")
    }

    @Test func statusLineWithoutAFileDropsTheUpdatedPart() {
        let line = BriefingHeaderModel.statusLine(day: Self.date(8), today: Self.date(8), fileModified: nil,
                                                  calendar: Self.calendar, locale: Self.locale)
        #expect(line == "Today · Week 50 · Q4")
    }

    @Test func defaultFiltersNameNothing() {
        let filter = ActionItemsFilter(kinds: [], status: .open, searchText: "")
        #expect(filter == ActionItemsFilter.default)
        #expect(BriefingHeaderModel.activeFilters(filter, view: .list) == [])
        // The search is in the field beside the chip; it is not a filter the chip names.
        let searching = ActionItemsFilter(kinds: [], status: .open, searchText: "Priya")
        #expect(BriefingHeaderModel.activeFilters(searching, view: .list) == [])
    }

    @Test func nonDefaultFiltersAreNamed() {
        let filter = ActionItemsFilter(kinds: [], status: .snoozed, searchText: "")
        #expect(BriefingHeaderModel.activeFilters(filter, view: .board) == ["Snoozed", "Board"])
        let sections = ActionItemsFilter(kinds: [.watching, .urgent], status: .open, searchText: "")
        #expect(BriefingHeaderModel.activeFilters(sections, view: .board) == ["Urgent", "Watching", "Board"])
        // Workstreams draws no filter row, so the filters it does not apply are not named.
        #expect(BriefingHeaderModel.activeFilters(filter, view: .topics) == ["Workstreams"])
    }
}
