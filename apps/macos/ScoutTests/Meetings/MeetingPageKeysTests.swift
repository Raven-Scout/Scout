import SwiftUI
import Testing
@testable import Scout

/// The meeting page's keys: Esc goes back only while no text area has them, and no letter is ever the page's.
@Suite("Meeting page keys")
struct MeetingPageKeysTests {
    @Test func escapeGoesBackWhenNothingIsEdited() {
        #expect(MeetingPageKeys.action(for: .escape, modifiers: [], editing: false) == .back)
    }

    @Test func escapeInAnEditorIsNotBack() {
        #expect(MeetingPageKeys.action(for: .escape, modifiers: [], editing: true) == nil)
    }

    @Test func lettersAreNeverThePages() {
        for letter in ["d", "s", "r"] {
            let key = KeyEquivalent(Character(letter))
            #expect(MeetingPageKeys.action(for: key, modifiers: [], editing: false) == nil)
            #expect(MeetingPageKeys.action(for: key, modifiers: [], editing: true) == nil)
        }
    }

    @Test func escapeWithAModifierIsNotBack() {
        #expect(MeetingPageKeys.action(for: .escape, modifiers: .command, editing: false) == nil)
    }
}
