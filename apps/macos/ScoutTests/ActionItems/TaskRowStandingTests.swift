import Foundation
import Testing
@testable import Scout

/// The closed row's second line: the next step for an item that is the
/// reader's to move, "Waiting" or "Blocked" in words for one that is not, and
/// what Claude is told when the reader types a note under the row.
@MainActor
@Suite("Action Items row — where an item stands")
struct TaskRowStandingTests {
    private func rows(_ lines: [String]) throws -> [ActionTask] {
        let text = (["# Action Items — 2026-07-20", "", "## 🔴 Urgent"] + lines).joined(separator: "\n")
        let doc = try ActionItemsParser.parse(
            text: text, sourceURL: URL(fileURLWithPath: "/tmp/action-items-2026-07-20.md"), sourceBytes: text.utf8.count)
        return doc.sections.flatMap(\.tasks)
    }

    private func row(_ lines: [String]) throws -> ActionTask {
        try #require(try rows(lines).first)
    }

    // MARK: - The line

    @Test func anItemOfYourOwnLeadsWithItsNextStep() throws {
        let task = try row(["- [ ] [#AAAA] **Land the API** — merge once CI is green", "  - Action: Merge"])
        let standing = try #require(TaskCardView.standing(task, state: .mine))
        #expect(standing.nextStep == "Merge")
        #expect(standing.word == nil)
        #expect(standing.text == task.summary)
        #expect(!standing.text.isEmpty)
    }

    /// The next step is a button only when the item is the reader's to move:
    /// a waiting item's `Action:` is somebody else's.
    @Test(arguments: [BoardState.doing, .waiting, .blocked, .hold, .done])
    func onlyAnItemOfYourOwnShowsANextStep(_ state: BoardState) throws {
        let task = try row(["- [ ] [#AAAA] **Land the API**", "  - Action: Merge"])
        #expect(TaskCardView.standing(task, state: state)?.nextStep == nil)
    }

    @Test(arguments: [
        (BoardState.doing, "In progress"), (.waiting, "Waiting"), (.blocked, "Blocked"),
    ])
    func anItemThatIsNotYoursToMoveSaysSoInWords(_ state: BoardState, _ word: String) throws {
        let task = try row(["- [ ] [#AAAA] **Land the API**"])
        #expect(TaskCardView.standing(task, state: state)?.word == word)
    }

    @Test func aBlockedItemWithNothingElseToSayNamesWhatItWaitsOn() throws {
        let task = try row(["- [ ] [#BBBB] **Ship the UI**", "  - Depends: #AAAA, #CCCC"])
        #expect(TaskCardView.standing(task, state: .blocked)?.text == "waits on #AAAA, #CCCC")
    }

    @Test func focusesReasonReplacesTheItemsOwnSummary() throws {
        let task = try row(["- [ ] [#AAAA] **Reply to Priya** — about the budget"])
        let standing = TaskCardView.standing(task, state: .mine, note: "She is blocked until you do.")
        #expect(standing?.text == "She is blocked until you do.")
    }

    /// A row with nothing to add is its title alone, not a title over an
    /// empty line.
    @Test func aBareItemOfYourOwnHasNoSecondLine() throws {
        let task = try row(["- [ ] [#AAAA] **Book the room**"])
        #expect(TaskCardView.standing(task, state: .mine) == nil)
        #expect(TaskCardView.standing(task, state: .hold) == nil)
        #expect(TaskCardView.standing(task, state: .done) == nil)
    }

    @Test func aCompactRowKeepsTheNextStepAndDropsTheReason() throws {
        let task = try row(["- [ ] [#AAAA] **Land the API** — merge once CI is green", "  - Action: Merge"])
        let full = TaskCardView.standing(task, state: .mine)
        #expect(TaskCardView.closedStanding(full, density: .comfortable) == full)
        let compact = TaskCardView.closedStanding(full, density: .compact)
        #expect(compact?.nextStep == "Merge")
        #expect(compact?.text == "")
        // With only a reason to show, a compact row has no second line.
        let plain = try row(["- [ ] [#BBBB] **Book the room** — for Thursday"])
        let reasonOnly = TaskCardView.standing(plain, state: .mine)
        #expect(reasonOnly != nil)
        #expect(TaskCardView.closedStanding(reasonOnly, density: .compact) == nil)
    }

    // MARK: - A row read on its own

    @Test func withoutThePageARowGoesByWhatItSaysItself() throws {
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

    // MARK: - What Claude is told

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
