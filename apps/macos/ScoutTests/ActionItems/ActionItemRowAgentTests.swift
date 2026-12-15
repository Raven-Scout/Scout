import CoreGraphics
import Foundation
import SwiftUI
import Testing
@testable import Scout

/// A row's "Start an agent session" quick action: what Claude is told when the reader types a note under
/// a row in the List.
@MainActor
@Suite("Action item row: start an agent session")
struct ActionItemRowAgentTests {
    private func rows(_ lines: [String]) throws -> [ActionTask] {
        let text = (["# Action Items — 2026-07-20", "", "## 🔴 Urgent"] + lines).joined(separator: "\n")
        let doc = try ActionItemsParser.parse(
            text: text, sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-07-20.md"), sourceBytes: text.utf8.count)
        return doc.sections.flatMap(\.tasks)
    }

    private func row(_ lines: [String]) throws -> ActionTask {
        try #require(try rows(lines).first)
    }

    @Test func commentUsesTheWriteGateOnAnEarlierDay() async throws {
        var calendar = BriefingNoteWindow.calendar
        calendar.locale = Locale(identifier: "en_US_POSIX")
        let today = try #require(calendar.date(from: DateComponents(year: 2026, month: 12, day: 11)))
        let earlier = try #require(calendar.date(byAdding: .day, value: -1, to: today))
        let task = try row(["- [ ] [#XI7391] Reply to Priya"])
        #expect(ActionItemRow.QuickAction.comment.systemImage == "text.bubble")
        for day in [earlier, today] {
            let enabled = DayWriteRule.allowsWrites(displayed: day, today: today, calendar: calendar)
            let nodes = await AccessibilityTree.nodes(of:
                ActionItemRow(task: task, kind: .urgent, displayedDate: day,
                              scoutDirectory: URL(fileURLWithPath: "/tmp"), selection: nil,
                              onOp: { _ in Issue.record("Unexpected write") }, open: {})
                    .environment(\.actionItemsWritesEnabled, enabled)
                    .environment(\.calendar, calendar)
                    .environment(\.locale, Locale(identifier: "en_US_POSIX")))
            let button = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Comment" })
            #expect(button.isEnabled == (day == today))
        }
    }

    @Test func onlyTaggedDoneRowsOfferComment() async throws {
        let tagged = try row(["- [x] [#IOTA] Book the room"])
        let untagged = try row(["- [x] Reply to Priya"])
        #expect(ActionItemRow.quickActions(for: tagged) == [.reopen, .comment])
        #expect(ActionItemRow.quickActions(for: untagged) == [.reopen])
        let section = SmokeFixtures.section(kind: .done, tasks: [tagged, untagged])
        let nodes = await AccessibilityTree.nodes(of:
            SectionView(section: section, displayedDate: SmokeFixtures.day,
                        scoutDirectory: URL(fileURLWithPath: "/tmp"), selection: nil,
                        window: TaskWindow(), onShowMore: {}, onOp: { _ in }))
        let comments = nodes.filter { $0.role == "AXButton" && $0.label == "Comment" }
        #expect(comments.count == 1)
        #expect(comments.first?.identifier == "briefing-row-comment-\(tagged.id)")
        #expect(comments.first?.isEnabled == true)
    }

    @Test func aRowGoesByWhatItsLineSays() throws {
        let all = try rows([
            "- [ ] [#AAAA] **Plain**",
            "- [ ] [#BBBB] **Says doing**",
            "  - State: doing",
            "- [ ] [#CCCC] **Snoozed**",
            "  - snoozed-until: 2099-01-01",
            "- [x] [#DDDD] **Ticked**",
        ])
        #expect(all.map { ActionItemRow.plainState($0, kind: .urgent) } == [.mine, .doing, .hold, .done])
        #expect(ActionItemRow.plainState(all[0], kind: .watching) == .waiting)
        #expect(ActionItemRow.plainState(all[0], kind: .done) == .done)
    }

    @Test func theNoteToClaudeCarriesWhereTheItemStands() throws {
        let task = try row([
            "- [ ] [#BBBB] **Ship the UI** — needs the API",
            "  - State: blocked",
            "  - Depends: #AAAA",
            "  - Session: https://claude.ai/code/session_0456",
        ])
        let prompt = BoardPrompt.step(task, state: .blocked)
        #expect(prompt.hasPrefix("Help me make progress on this action item:"))
        #expect(prompt.hasSuffix("""
        Where it stands:
        - State: Blocked
        - Waits on: #AAAA
        - Session: https://claude.ai/code/session_0456
        """))
    }

    @Test func anItemWithNoFieldsStillSaysItsState() throws {
        let task = try row(["- [ ] [#AAAA] **Book the room**"])
        #expect(BoardPrompt.standingLines(task, state: .mine) == ["- State: Mine"])
    }

    @Test func theFloatingBarMatchesThePrototypeOffsetsAndWidth() {
        let actions = CGRect(x: 750, y: 100, width: 124, height: 26)
        let viewport = CGSize(width: 1000, height: 600)
        let bar = RowAgentBarLayout.frame(actions: actions, viewport: viewport, height: 50)
        #expect(bar.width == 582)
        #expect(bar.minX == actions.maxX - 28 - 520)
        #expect(bar.maxX == actions.maxX + 34)
        #expect(bar.minY == actions.maxY + 6)
        #expect(bar.width < viewport.width)
    }

    @Test func theFloatingBarSpansItsRowWhenTheRowIsKnown() {
        let actions = CGRect(x: 750, y: 100, width: 124, height: 26)
        let row = CGRect(x: 40, y: 20, width: 860, height: 120)
        let viewport = CGSize(width: 1000, height: 600)
        let bar = RowAgentBarLayout.frame(actions: actions, row: row, viewport: viewport, height: 50)
        #expect(bar.minX == row.minX)
        #expect(bar.maxX == row.maxX)
        #expect(bar.minY == actions.maxY + 6)
        // A row wider than the viewport is clamped to the margin on both sides.
        let wide = RowAgentBarLayout.frame(actions: actions, row: CGRect(x: -20, y: 20, width: 1100, height: 120),
                                           viewport: viewport, height: 50)
        #expect(wide.minX == 8)
        #expect(wide.maxX == viewport.width - 8)
    }

    @Test func theFloatingBarFlipsAboveAtTheViewportBottom() {
        let actions = CGRect(x: 750, y: 270, width: 124, height: 26)
        let viewport = CGSize(width: 1000, height: 300)
        let bar = RowAgentBarLayout.frame(actions: actions, viewport: viewport, height: 50)
        #expect(bar.maxY == actions.minY - 6)
        #expect(CGRect(origin: .zero, size: viewport).contains(bar))
    }

    @Test func theFloatingBarFitsNarrowViewportsAndFollowsItsAnchor() {
        let viewport = CGSize(width: 500, height: 600)
        let actions = CGRect(x: 330, y: 100, width: 124, height: 26)
        let bar = RowAgentBarLayout.frame(actions: actions, viewport: viewport, height: 50)
        #expect(bar.minX == 8)
        #expect(bar.maxX == viewport.width - 8)
        let scrolled = RowAgentBarLayout.frame(actions: actions.offsetBy(dx: 0, dy: -20),
                                               viewport: viewport, height: 50)
        #expect(scrolled == bar.offsetBy(dx: 0, dy: -20))
    }
}
