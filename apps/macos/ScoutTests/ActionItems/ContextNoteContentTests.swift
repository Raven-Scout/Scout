import Foundation
import Testing
@testable import Scout

@Suite("Context note content")
struct ContextNoteContentTests {
    static var calendar: Calendar {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = TimeZone(identifier: "UTC")!
        c.locale = Locale(identifier: "en_US_POSIX")
        return c
    }
    static let near = calendar.date(from: DateComponents(year: 2026, month: 12, day: 11))!

    func parse(_ body: String) -> ContextNoteContent {
        ContextNoteContent.parse(body, near: Self.near, calendar: Self.calendar)
    }

    @Test func legacyTimelineLines() throws {
        let rows: [(String, Int, String?, String?, String)] = [
            ("- 2026-12-11 (briefing): Priya replied.", 11, nil, "briefing", "Priya replied."),
            ("- 2026-12-11 14:15 (research): Checked PROJ-1234.", 11, "14:15", "research", "Checked PROJ-1234."),
            ("- 2026-12-10 14:15 CET (consolidation): Sam confirmed.", 10, "14:15 CET", "consolidation", "Sam confirmed."),
            ("- 2026-12-10 18:3x CET (dreaming): Linked [[people/priya]].", 10, "18:3x CET", "dreaming", "Linked [[people/priya]]."),
            ("- 2026-12-09 19:1x: Alex replied.", 9, "19:1x", nil, "Alex replied."),
            ("- 2026-12-09: Sam sent the draft.", 9, nil, nil, "Sam sent the draft."),
            ("- Dec 8: Priya reviewed.", 8, nil, nil, "Priya reviewed."),
            ("- **2026-12-08** (briefing): Found the thread.", 8, nil, "briefing", "Found the thread."),
            ("- 2026-12-08 (Alex): Please ask Sam.", 8, nil, "Alex", "Please ask Sam."),
            ("- 2026-12-08 (legacy-run): Kept for compatibility.", 8, nil, "legacy-run", "Kept for compatibility."),
            ("## 2026-12-07\n- Sam sent a quote.", 7, nil, nil, "Sam sent a quote."),
            ("## 2026-12-07\n14:15 CET (research): Checked the quote.", 7, "14:15 CET", "research", "Checked the quote.")
        ]
        for (markdown, day, time, run, text) in rows {
            let content = parse(markdown)
            #expect(content.timeline.count == 1)
            let e = try #require(content.timeline.first)
            #expect(e.date == Self.calendar.date(from: DateComponents(year: 2026, month: 12, day: day)))
            #expect(e.time == time)
            #expect(e.run == run)
            #expect(e.text == text)
            #expect(e.sourceOrder == 0)
            #expect(content.prose.isEmpty)
        }
        #expect(parse("- Waiting for Priya.").prose == "- Waiting for Priya.")
    }

    @Test func undatedBulletsStayProse() {
        let body = "- Waiting for Priya.\n  - 2026-12-11: Nested background.\n\n```\n- 2026-12-11: Code only.\n```"
        #expect(parse(body).timeline.isEmpty)
        #expect(parse(body).prose == body)
        let nested = "  - 2026-12-11: Nested background."
        #expect(parse(nested).timeline.isEmpty)
        #expect(parse(nested).prose == nested)
        #expect(parse(" \n\n" + nested + "\n\t\n").prose == nested)
    }

    @Test func invalidDatesStayProse() {
        #expect(parse("- 2026-02-30: Invalid.").timeline.isEmpty)
        #expect(parse("- 2026-02-30: Invalid.").prose == "- 2026-02-30: Invalid.")
    }

    @Test func englishMonthUsesTheNearestYear() throws {
        let near = Self.calendar.date(from: DateComponents(year: 2027, month: 1, day: 2))!
        let content = ContextNoteContent.parse("- Dec 31: Sam replied.", near: near, calendar: Self.calendar)
        #expect(content.timeline.first?.date == Self.calendar.date(from: DateComponents(year: 2026, month: 12, day: 31)))
    }

    @Test func factsAreOptional() {
        #expect(parse("- 2026-12-11: Priya replied.").keyFacts.isEmpty)
    }

    @Test func factsKeepLinks() {
        let content = parse("## Key facts\n- **Owner:** [[people/priya|Priya]]\n- **Reference:** PROJ-1234")
        #expect(content.keyFacts == [.init(label: "Owner", value: "[[people/priya|Priya]]"),
                                     .init(label: "Reference", value: "PROJ-1234")])
        #expect(content.prose.isEmpty)
    }

    @Test func timelineIsStableNewestFirst() {
        let content = parse("- 2026-12-09: Older.\n- 2026-12-11 09:00: Morning.\n"
                            + "- 2026-12-11 18:3x: Masked.\n- 2026-12-11: No time.\n"
                            + "- 2026-12-11 14:15: Afternoon.\n- 2026-12-11 14:15: Tied.")
        #expect(content.timeline.map(\.text) == ["Afternoon.", "Masked.", "No time.", "Tied.", "Morning.", "Older."])
        #expect(content.timeline.map(\.sourceOrder) == [4, 2, 3, 5, 1, 0])
    }

    @Test func carriedDetailIsSeparate() {
        let passage = "2026-12-01 (legacy-run): stepped down, past due with no news [[people/sam]]."
        let content = parse("## Carried detail\n- \(passage)\n\n## Background\nStill useful.")
        #expect(content.carried == [passage])
        #expect(content.timeline.isEmpty)
        #expect(content.prose == "## Background\nStill useful.")
    }

    @Test func newestEntryAloneIsLatest() {
        let content = parse("- 2026-12-11: First.\n- 2026-12-11: Second.")
        #expect(content.latest?.text == "First.")
        #expect(content.timeline.filter { $0.sourceOrder == content.latest?.sourceOrder }.count == 1)
        #expect(parse("Background.").latest == nil)
    }

    @Test func datedHeadingDoesNotDuplicateEntry() {
        let content = parse("## 2026-12-07\nFirst paragraph.\n\nSecond [[people/sam|paragraph]].\n## Background\n- Waiting.")
        #expect(content.timeline.map(\.text) == ["First paragraph.\n\nSecond [[people/sam|paragraph]]."])
        #expect(content.prose == "## Background\n- Waiting.")
        #expect(parse("## 2026-12-07").timeline.isEmpty)
    }
}
