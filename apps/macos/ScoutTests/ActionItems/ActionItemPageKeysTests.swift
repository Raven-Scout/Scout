import AppKit
import SwiftUI
import Testing
@testable import Scout

/// The action item page's own keys: D marks done, S opens Snooze, R reopens, Esc goes back. Only while the
/// page itself has the keys: in the comment box or the agent prompt a letter is text.
@Suite("Action item page keys")
struct ActionItemPageKeysTests {
    private func action(_ key: KeyEquivalent, _ modifiers: EventModifiers = [], done: Bool = false,
                        writable: Bool = true, ownsKeys: Bool = true) -> ActionItemPageKeys.Action? {
        ActionItemPageKeys.action(for: key, modifiers: modifiers, done: done, writable: writable, ownsKeys: ownsKeys)
    }

    @Test func lettersActOnAnOpenActionItem() {
        #expect(action("d") == .done)
        #expect(action("s") == .snooze)
        #expect(action("r") == nil)
    }

    @Test func reopenOnlyOnADoneActionItem() {
        #expect(action("r", done: true) == .reopen)
        #expect(action("d", done: true) == nil)
        #expect(action("s", done: true) == nil)
    }

    @Test func escapeGoesBack() {
        for done in [false, true] {
            for writable in [false, true] {
                #expect(action(.escape, done: done, writable: writable) == .back)
            }
        }
    }

    @Test func nothingWritesOnAReadOnlyDay() {
        #expect(action("d", writable: false) == nil)
        #expect(action("s", writable: false) == nil)
        #expect(action("r", done: true, writable: false) == nil)
        #expect(action(.escape, writable: false) == .back)
    }

    @Test func lettersInTheCommentBoxAreText() {
        #expect(action("d", ownsKeys: false) == nil)
        #expect(action("s", ownsKeys: false) == nil)
        #expect(action("r", done: true, ownsKeys: false) == nil)
        #expect(action(.escape, ownsKeys: false) == nil)
    }

    @Test func aModifiedLetterIsNotAnAction() {
        #expect(action("d", .command) == nil)
        #expect(action("s", .option) == nil)
        #expect(action(.escape, .command) == nil)
    }

    /// The page slot's holder goes Back only on a plain Esc pressed after the event that changed the page: the
    /// Esc that closed the last page, handed round again by WebKit, is that event and is not one; a real Esc
    /// pressed while the new page renders, before the holder took the keys, is.
    @Test func theHolderTakesOnlyAnEscPressedAfterTheEventThatChangedThePage() {
        typealias Holder = PageSlotHolder.HolderView
        #expect(Holder.goesBack(keyCode: 53, modifiers: [], pressedAt: 10.5, changedAt: 10))
        #expect(Holder.goesBack(keyCode: 53, modifiers: .capsLock, pressedAt: 10.1, changedAt: 10))
        #expect(!Holder.goesBack(keyCode: 53, modifiers: [], pressedAt: 10, changedAt: 10))
        #expect(!Holder.goesBack(keyCode: 53, modifiers: [], pressedAt: 9.9, changedAt: 10))
        #expect(!Holder.goesBack(keyCode: 53, modifiers: .command, pressedAt: 11, changedAt: 10))
        #expect(!Holder.goesBack(keyCode: 36, modifiers: [], pressedAt: 11, changedAt: 10))
    }
}
