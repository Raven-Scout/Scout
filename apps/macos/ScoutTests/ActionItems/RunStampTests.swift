import Foundation
import Testing
@testable import Scout

@Suite("Daily Briefing run stamp")
struct RunStampTests {
    private static func sections(_ text: String) throws -> [ActionSection] {
        let markdown = "# Day\n\n" + text
        return try ActionItemsParser.parse(
            text: markdown, sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-07.md"),
            sourceBytes: markdown.utf8.count).sections
    }

    @Test func readsTheNewestEntry() throws {
        let sections = try Self.sections("""
        ## 📝 Run notes
        - **2026-12-07 13:01 → 13:2x CET** (midday-consolidation, slot fired 13:01:14) \u{2014} 0 new / 1 updated
        - **2026-12-07 07:30 CET** (morning-briefing, slot fired 07:30:00) \u{2014} 1 new
        """)
        let run = try #require(RunStamp.latest(in: sections))
        #expect(run.day == "2026-12-07")
        #expect(run.time == "13:01")
        #expect(run.slotKey == "midday-consolidation")
        #expect(run.runName == "midday consolidation")
    }

    @Test func aFooterWithoutASlotKeyIsNil() throws {
        let sections = try Self.sections("""
        ## 📝 Run notes
        - **2026-12-07 13:01 CET** \u{2014} 0 new
        """)
        #expect(RunStamp.latest(in: sections) == nil)
    }

    @Test func aBulletElsewhereIsNotTheFooter() throws {
        let sections = try Self.sections("""
        ## 📋 Scout Digest
        - **2026-12-07 13:01 CET** (midday-consolidation, slot fired 13:01:14) \u{2014} 0 new
        """)
        #expect(RunStamp.latest(in: sections) == nil)
    }

    @Test func aCollapsedFooterIsNotRead() throws {
        let sections = try Self.sections("""
        ## 📝 Run notes
        <details><summary>Earlier runs</summary>

        - **2026-12-07 13:01 CET** (midday-consolidation, slot fired 13:01:14) \u{2014} 0 new

        </details>
        """)
        let footer = try #require(sections.first)
        #expect(footer.bullets.isEmpty)
        #expect(footer.collapsed.flatMap(\.bullets).count == 1)
        #expect(RunStamp.latest(in: sections) == nil)
    }

    @Test func skipsNonmatchingBulletsInTheFirstFooter() throws {
        let sections = try Self.sections("""
        ## 📝 RUN NOTES for today
        - No run stamp here
        - **2026-12-07 13:01 CET** (midday-consolidation, slot fired 13:01:14) \u{2014} 0 new
        """)
        #expect(RunStamp.latest(in: sections)
                == RunStamp(day: "2026-12-07", time: "13:01", slotKey: "midday-consolidation"))
    }

    @Test func doesNotSearchAnotherRunNotesSection() throws {
        let sections = try Self.sections("""
        ## 📝 Run notes
        - No run stamp here
        ## 📝 Older Run notes
        - **2026-12-06 19:06 CET** (evening-consolidation, slot fired 19:06:00) \u{2014} 0 new
        """)
        #expect(RunStamp.latest(in: sections) == nil)
    }
}
