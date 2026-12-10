import Foundation
import Testing
@testable import Scout

/// The card's "Tell Claude what to do about this" button: what Claude is told
/// when the reader types a note under a card in the List.
@MainActor
@Suite("Action Items card — tell Claude")
struct TaskCardAskClaudeTests {
    private func rows(_ lines: [String]) throws -> [ActionTask] {
        let text = (["# Action Items — 2026-07-20", "", "## 🔴 Urgent"] + lines).joined(separator: "\n")
        let doc = try ActionItemsParser.parse(
            text: text, sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-07-20.md"), sourceBytes: text.utf8.count)
        return doc.sections.flatMap(\.tasks)
    }

    private func row(_ lines: [String]) throws -> ActionTask {
        try #require(try rows(lines).first)
    }

    @Test func aCardGoesByWhatItsRowSays() throws {
        let all = try rows([
            "- [ ] [#AAAA] **Plain**",
            "- [ ] [#BBBB] **Says doing**",
            "  - State: doing",
            "- [ ] [#CCCC] **Snoozed**",
            "  - snoozed-until: 2099-01-01",
            "- [x] [#DDDD] **Ticked**",
        ])
        #expect(all.map { TaskCardView.plainState($0, kind: .urgent) } == [.mine, .doing, .hold, .done])
        #expect(TaskCardView.plainState(all[0], kind: .watching) == .waiting)
        #expect(TaskCardView.plainState(all[0], kind: .done) == .done)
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
}
