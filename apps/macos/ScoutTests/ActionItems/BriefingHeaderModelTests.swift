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

    /// The fold a scroll leaves: the hysteresis and the short-list guard together, and nothing moves while
    /// the reader is searching (focused field or text in it), so typing never moves the header.
    @Test func scrollFoldsOnlyWhenNotSearching() {
        func fold(was: Bool, offset: CGFloat, content: CGFloat = 3000, searching: Bool = false) -> Bool {
            BriefingHeaderModel.collapsedAfterScroll(was: was, offset: offset, contentHeight: content,
                                                     viewportHeight: 600, searching: searching)
        }
        #expect(fold(was: false, offset: 100))
        #expect(!fold(was: false, offset: 100, content: 700))
        #expect(fold(was: true, offset: 30))
        #expect(!fold(was: true, offset: 0))
        #expect(!fold(was: false, offset: 500, searching: true))
        #expect(fold(was: true, offset: 0, searching: true))
    }

    /// The controls sit beside the title when both fit, under it otherwise; collapsed, always beside.
    @Test func controlsGoUnderTheTitleOnlyWhenTheyDoNotFit() {
        let gap = BriefingHeaderModel.rowSpacing
        #expect(BriefingHeaderModel.controlsBeside(titleWidth: 500, controlsWidth: 400, available: 900 + gap,
                                                   collapsed: false))
        #expect(!BriefingHeaderModel.controlsBeside(titleWidth: 500, controlsWidth: 400, available: 899 + gap,
                                                    collapsed: false))
        #expect(BriefingHeaderModel.controlsBeside(titleWidth: 500, controlsWidth: 400, available: 600,
                                                   collapsed: true))
    }

    /// "Open in Obsidian" opens the day file at its path in the vault.
    @Test func obsidianURLNamesTheDayFileInTheVault() {
        let vault = URL(fileURLWithPath: "/tmp/vault")
        let file = vault.appendingPathComponent("action-items/action-items-2026-12-09.md")
        #expect(BriefingHeaderModel.obsidianURL(of: file, in: vault)?.absoluteString
                == "obsidian://open?vault=Scout&file=action-items/action-items-2026-12-09.md")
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
