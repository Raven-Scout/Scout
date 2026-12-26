import SwiftUI
import Testing
@testable import Scout

/// The meeting page's keys: Esc goes back only while no text area has them, ↑ ↓ move the page's cursor and
/// Return opens what it is on, and no letter is ever the page's.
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

    @Test func arrowsMoveTheCursorAndReturnOpens() {
        #expect(MeetingPageKeys.action(for: .upArrow, modifiers: [], editing: false) == .previous)
        #expect(MeetingPageKeys.action(for: .downArrow, modifiers: [], editing: false) == .next)
        #expect(MeetingPageKeys.action(for: .return, modifiers: [], editing: false) == .open)
    }

    @Test func inAnEditorTheArrowsAndReturnAreText() {
        for key in [KeyEquivalent.upArrow, .downArrow, .return] {
            #expect(MeetingPageKeys.action(for: key, modifiers: [], editing: true) == nil)
        }
        #expect(MeetingPageKeys.action(for: .return, modifiers: .command, editing: false) == nil)
    }
}
