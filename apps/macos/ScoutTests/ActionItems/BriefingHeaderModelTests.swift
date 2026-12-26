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
    /// the reader is typing in the search field, so typing never moves the header.
    @Test func scrollFoldsOnlyWhenNotTyping() {
        func fold(was: Bool, offset: CGFloat, content: CGFloat = 3000, typing: Bool = false) -> Bool {
            BriefingHeaderModel.collapsedAfterScroll(
                was: was, BriefingHeaderModel.ScrollPosture(offset: offset, contentHeight: content, viewportHeight: 600),
                typing: typing)
        }
        #expect(fold(was: false, offset: 100))
        #expect(!fold(was: false, offset: 100, content: 700))
        #expect(fold(was: true, offset: 30))
        #expect(!fold(was: true, offset: 0))
        #expect(!fold(was: false, offset: 500, typing: true))
        #expect(fold(was: true, offset: 0, typing: true))
    }

    /// Text left in a field that no longer has the keys is not typing: scrolling folds and unfolds as usual,
    /// so the filters are never out of reach behind a search.
    @Test func textInAnUnfocusedFieldDoesNotFreezeScrolling() {
        #expect(BriefingHeaderModel.isTyping(fieldFocused: false, searchText: "Priya") == false)
        let top = BriefingHeaderModel.ScrollPosture(offset: 0, contentHeight: 3000, viewportHeight: 600)
        let typing = BriefingHeaderModel.isTyping(fieldFocused: false, searchText: "Priya")
        #expect(!BriefingHeaderModel.collapsedAfterScroll(was: true, top, typing: typing))
    }

    /// Typing is a focused field with text in it. A focused field that is empty (just opened with ⌘F, or
    /// cleared with Escape) does not freeze the header.
    @Test func aFocusedEmptyFieldIsNotTyping() {
        #expect(BriefingHeaderModel.isTyping(fieldFocused: true, searchText: "Priya"))
        #expect(!BriefingHeaderModel.isTyping(fieldFocused: true, searchText: ""))
        #expect(!BriefingHeaderModel.isTyping(fieldFocused: false, searchText: ""))
    }

    /// Scroll down (the header folds), ⌘F, type, Escape (the text goes, the field keeps the keys), scroll to
    /// the top: the header opens, so the filter row is in reach again.
    @Test func escapeThenScrollingToTheTopOpensTheHeader() {
        let down = BriefingHeaderModel.ScrollPosture(offset: 500, contentHeight: 3000, viewportHeight: 600)
        let top = BriefingHeaderModel.ScrollPosture(offset: 0, contentHeight: 3000, viewportHeight: 600)
        var collapsed = BriefingHeaderModel.collapsedAfterScroll(
            was: false, down, typing: BriefingHeaderModel.isTyping(fieldFocused: false, searchText: ""))
        #expect(collapsed)
        // ⌘F and a few letters: typing, the header holds still.
        let typingNow = BriefingHeaderModel.isTyping(fieldFocused: true, searchText: "Pri")
        #expect(typingNow)
        // Escape clears the text and keeps the keys: typing ends, and the fold is decided again from the
        // last scroll (still far down, so it stays folded).
        let afterEscape = BriefingHeaderModel.isTyping(fieldFocused: true, searchText: "")
        #expect(typingNow != afterEscape, "the end of typing must be a change the page sees")
        collapsed = BriefingHeaderModel.collapsedAfterTyping(was: collapsed, down)
        #expect(collapsed)
        // Back at the top with the field still focused: the scroll is not frozen, the header opens.
        collapsed = BriefingHeaderModel.collapsedAfterScroll(was: collapsed, top, typing: afterEscape)
        #expect(!collapsed)
    }

    /// When typing ends, the fold is decided again from the last scroll: near the top, or a list too short
    /// to fold over, it opens; far down a long list it stays folded.
    @Test func endingASearchReevaluatesTheFold() {
        func after(_ offset: CGFloat, content: CGFloat = 3000) -> Bool {
            BriefingHeaderModel.collapsedAfterTyping(
                was: true, BriefingHeaderModel.ScrollPosture(offset: offset, contentHeight: content, viewportHeight: 600))
        }
        #expect(!after(0))
        #expect(!after(7))
        #expect(after(400))
        #expect(!after(400, content: 700))
        #expect(!BriefingHeaderModel.collapsedAfterTyping(was: true, nil))
        #expect(!BriefingHeaderModel.collapsedAfterTyping(
            was: false, BriefingHeaderModel.ScrollPosture(offset: 400, contentHeight: 3000, viewportHeight: 600)))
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
                                                  fileModified: Self.date(8, 7, 30), run: nil,
                                                  calendar: Self.calendar, locale: Self.locale)
        #expect(line == "Today · Week 50 · Q4 · updated 07:30")
    }

    @Test func statusLineForAnEarlierDay() {
        let line = BriefingHeaderModel.statusLine(day: Self.date(8), today: Self.date(9),
                                                  fileModified: Self.date(8, 19, 6), run: nil,
                                                  calendar: Self.calendar, locale: Self.locale)
        #expect(line.hasPrefix("Earlier day"))
        #expect(line == "Earlier day · Week 50 · Q4 · updated 19:06")
    }

    @Test func statusLineWithoutAFileDropsTheUpdatedPart() {
        let line = BriefingHeaderModel.statusLine(day: Self.date(8), today: Self.date(8), fileModified: nil, run: nil,
                                                  calendar: Self.calendar, locale: Self.locale)
        #expect(line == "Today · Week 50 · Q4")
    }

    @Test func theRunThatUpdatedToday() {
        let run = RunStamp(day: "2026-12-07", time: "13:01", slotKey: "midday-consolidation")
        let line = BriefingHeaderModel.statusLine(day: Self.date(7), today: Self.date(7),
                                                  fileModified: Self.date(7, 13, 29), run: run,
                                                  calendar: Self.calendar, locale: Self.locale)
        #expect(line == "Today · Week 50 · Q4 · updated by the 13:01 midday consolidation")
    }

    @Test func anEarlierDaySaysLastUpdated() {
        let run = RunStamp(day: "2026-12-06", time: "19:06", slotKey: "evening-consolidation")
        let line = BriefingHeaderModel.statusLine(day: Self.date(6), today: Self.date(7),
                                                  fileModified: nil, run: run,
                                                  calendar: Self.calendar, locale: Self.locale)
        #expect(line == "Earlier day · Week 49 · Q4 · last updated by the 19:06 evening consolidation")
    }

    @Test func aStampFromAnotherDayFallsBack() {
        let run = RunStamp(day: "2026-12-06", time: "19:06", slotKey: "evening-consolidation")
        let line = BriefingHeaderModel.statusLine(day: Self.date(7), today: Self.date(7),
                                                  fileModified: Self.date(7, 13, 29), run: run,
                                                  calendar: Self.calendar, locale: Self.locale)
        #expect(line == "Today · Week 50 · Q4 · updated 13:29")
    }

    @Test func noStampUsesTheModificationTime() {
        let line = BriefingHeaderModel.statusLine(day: Self.date(7), today: Self.date(7),
                                                  fileModified: Self.date(7, 13, 29), run: nil,
                                                  calendar: Self.calendar, locale: Self.locale)
        #expect(line == "Today · Week 50 · Q4 · updated 13:29")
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
        #expect(BriefingHeaderModel.activeFilters(filter, view: .list) == ["Snoozed"])
        let sections = ActionItemsFilter(kinds: [.watching, .urgent], status: .open, searchText: "")
        #expect(BriefingHeaderModel.activeFilters(sections, view: .list) == ["Urgent", "Watching"])
    }

    /// Only the List folds its header, so only the List's filters are named. The Board shows every status
    /// whatever the status filter says, so a chip there must never name one.
    @Test func onlyTheListNamesItsFilters() {
        let filter = ActionItemsFilter(kinds: [.urgent], status: .snoozed, searchText: "")
        #expect(BriefingHeaderModel.activeFilters(filter, view: .board).contains("Snoozed") == false)
        #expect(BriefingHeaderModel.activeFilters(filter, view: .board) == [])
        #expect(BriefingHeaderModel.activeFilters(filter, view: .topics) == [])
    }
}

extension BriefingHeaderModelTests {
    @Test func activeFiltersNameTheSpace() {
        var filter = ActionItemsFilter.default
        filter.space = "svj"
        #expect(BriefingHeaderModel.activeFilters(filter, view: .list).contains("Svj"))
    }
}
