import SwiftUI
import Testing
@testable import Scout

/// The question page's own keys: ⌘↩ sends the answer, from the field too; Esc goes back, but only while
/// the page itself holds the keys (in the field Esc ends the edit first).
@Suite("Question page keys")
struct QuestionPageKeysTests {
    private func action(_ key: KeyEquivalent, _ modifiers: EventModifiers = [], editing: Bool = false,
                        canSend: Bool = true) -> QuestionPageKeys.Action? {
        QuestionPageKeys.action(for: key, modifiers: modifiers, editing: editing, canSend: canSend)
    }

    @Test func commandReturnSendsFromThePageAndFromTheField() {
        #expect(action(.return, .command) == .send)
        #expect(action(.return, .command, editing: true) == .send)
        // Caps lock held changes nothing.
        #expect(action(.return, [.command, .capsLock], editing: true) == .send)
    }

    @Test func nothingIsSentWhileThereIsNothingToSend() {
        #expect(action(.return, .command, canSend: false) == nil)
        #expect(action(.return, .command, editing: true, canSend: false) == nil)
    }

    @Test func aPlainReturnIsTheFieldsNewLine() {
        #expect(action(.return, editing: true) == nil)
        #expect(action(.return) == nil)
        #expect(action(.return, [.command, .shift]) == nil)
    }

    @Test func escapeGoesBackOnlyWhileThePageHoldsTheKeys() {
        #expect(action(.escape) == .back)
        #expect(action(.escape, canSend: false) == .back)
        #expect(action(.escape, editing: true) == nil)
        #expect(action(.escape, .command) == nil)
    }

    @Test func aLetterIsNoKeyOfThePage() {
        #expect(action("d") == nil)
        #expect(action("s") == nil)
    }
}
