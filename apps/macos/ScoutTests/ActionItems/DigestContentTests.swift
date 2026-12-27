import Testing
import Foundation
@testable import Scout

/// The Scout Digest section split into summary, files to review, KB growth and the rest.
/// Format: `plugin/phases/core/action-items.md`, "Scout Digest".
@Suite("Digest content")
struct DigestContentTests {
    private func digest(_ body: String) throws -> DigestContent {
        let text = "# Action Items — Wednesday, December 9, 2026\n\n## 📋 Scout Digest — Dec 9 (14:05)\n\n" + body
        let doc = try ActionItemsParser.parse(
            text: text,
            sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-09.md"),
            sourceBytes: text.utf8.count
        )
        return DigestContent(section: try #require(doc.sections.first { $0.kind == .digest }))
    }

    @Test func splitsFilesGrowthAndSummary() throws {
        let d = try digest("""
        **Scout ran 3 sessions today** (briefing, dreaming). Here's what needs your attention:

        ### Files to Review
        - **[[auth/platform-auth]]** — PROJ-1234 moved to review

        ### KB Growth Today
        - 116 entities
        """)
        #expect(d.summary == "**Scout ran 3 sessions today** (briefing, dreaming). Here's what needs your attention:")
        #expect(d.files.count == 1)
        #expect(d.files[0].note == "auth/platform-auth")
        #expect(d.files[0].name == "platform-auth")
        #expect(d.files[0].reason == "PROJ-1234 moved to review")
        #expect(d.growth == ["116 entities"])
        #expect(d.other.isEmpty)
    }

    @Test func fileLineWithoutWikilinkKeepsItsText() throws {
        let d = try digest("""
        ### Files to Review
        - **Quarterly plan** — Alex changed the dates
        """)
        #expect(d.files[0].note == nil)
        #expect(d.files[0].name == "Quarterly plan")
        #expect(d.files[0].reason == "Alex changed the dates")
    }

    /// Runs write `- **[[path|NAME]]**: reason`: a colon right after the link (or its closing `**`) separates
    /// the reason, as the spaced dashes do. A colon further on is part of the reason.
    @Test func colonAfterTheLinkSeparatesTheReason() throws {
        let d = try digest("""
        ### Files to Review
        - **[[a/b|PROJ-1234]]**: moved to review
        - [[c/d|PROJ-5678]]: Alex asked: is it done?
        - **[[e/f|PROJ-9012]]** needs a note: see the thread
        """)
        #expect(d.files[0].name == "PROJ-1234")
        #expect(d.files[0].note == "a/b")
        #expect(d.files[0].reason == "moved to review")
        #expect(d.files[1].name == "PROJ-5678")
        #expect(d.files[1].reason == "Alex asked: is it done?")
        #expect(d.files[2].reason == "needs a note: see the thread")
    }

    @Test func digestWithoutHeadingsPutsEveryBulletInOther() throws {
        let d = try digest("""
        Scout ran 2 sessions.

        - First thing
        - Second thing
        """)
        #expect(d.summary == "Scout ran 2 sessions.")
        #expect(d.other == ["First thing", "Second thing"])
        #expect(d.files.isEmpty)
        #expect(d.growth.isEmpty)
    }

    @Test func otherHeadingsLandInOther() throws {
        let d = try digest("""
        ### Notes
        - Sam is out Friday
        """)
        #expect(d.other == ["Sam is out Friday"])
    }

    @Test func inputNeededTableIsIgnored() throws {
        let d = try digest("""
        ### Your Input Needed
        | Item | What Scout needs | Priority |
        |------|------------------|----------|
        | PROJ-1234 | Approve the plan | 🔴 |

        ### KB Growth Today
        - 3 new patterns
        """)
        #expect(d.other.isEmpty)
        #expect(d.files.isEmpty)
        #expect(d.growth == ["3 new patterns"])
    }

    @Test func separatorCanBeEmDashEnDashOrHyphen() throws {
        let d = try digest("""
        ### Files to Review
        - **[[a/one]]** — em reason
        - **[[a/two]]** – en reason
        - **[[a/three]]** - hyphen reason
        """)
        #expect(d.files.map(\.reason) == ["em reason", "en reason", "hyphen reason"])
        #expect(d.files.map(\.name) == ["one", "two", "three"])
    }

    @Test func filteringASectionKeepsItsGroupsAndLead() throws {
        let text = "# Action Items — Wednesday, December 9, 2026\n\n## 📋 Scout Digest — Dec 9 (14:05)\n\nLead.\n\n### Files to Review\n- **[[a/one]]** — why\n"
        let doc = try ActionItemsParser.parse(
            text: text, sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-12-09.md"), sourceBytes: text.utf8.count
        )
        let section = try #require(doc.sections.first { $0.kind == .digest })
        let filtered = ActionItemsFilter(kinds: [], status: .all, searchText: "").applied(to: section)
        #expect(filtered.lead == "Lead.")
        #expect(filtered.bulletGroups == section.bulletGroups)
        #expect(!filtered.bulletGroups.isEmpty)
    }

    @Test func proseUnderAHeadingWithoutBulletsIsKeptInOther() throws {
        let d = try digest("""
        ### Notes
        Nothing to review today.
        - Sam is out Friday
        """)
        #expect(d.other == ["Nothing to review today.", "Sam is out Friday"])
    }

    @Test func hyphenWithoutSpacesIsNotASeparator() throws {
        let d = try digest("""
        ### Files to Review
        - **[[a]]** -5 files
        """)
        #expect(d.files[0].name == "a")
        #expect(d.files[0].reason == "-5 files")
    }

    @Test func boldWrapperAroundTheWholeLineLeavesNoStars() throws {
        let d = try digest("""
        ### Files to Review
        - **[[a]] — why**
        """)
        #expect(d.files[0].note == "a")
        #expect(d.files[0].reason == "why")
    }

    @Test func textBeforeTheWikilinkStaysInTheName() throws {
        let d = try digest("""
        ### Files to Review
        - Plan for [[x]] — why
        """)
        #expect(d.files[0].name == "Plan for x")
        #expect(d.files[0].note == "x")
        #expect(d.files[0].reason == "why")
    }

    @Test func aliasBecomesTheNameAndTargetTheNote() throws {
        let d = try digest("""
        ### Files to Review
        - **[[a/b|Alias]]** — why
        """)
        #expect(d.files[0].name == "Alias")
        #expect(d.files[0].note == "a/b")
    }
}
