import SwiftUI

/// The question page's own keys. ⌘↩ sends the answer wherever the keys are, the answer field included
/// (`AppShortcut.commit`); it does nothing while there is nothing to send. Esc goes back while the page
/// itself holds the keys: in the answer field every other key is text, and Esc there ends the edit first.
nonisolated enum QuestionPageKeys {
    enum Action: Equatable { case send, back }

    /// The page's action for `key`; nil for any other key. `editing`: the answer field has the keys.
    /// `canSend`: the field holds an answer and no write is running.
    static func action(for key: KeyEquivalent, modifiers: EventModifiers, editing: Bool, canSend: Bool) -> Action? {
        let modifiers = modifiers.subtracting([.capsLock, .numericPad, .function])
        if key == AppShortcut.commit.key, modifiers == AppShortcut.commit.modifiers {
            return canSend ? .send : nil
        }
        guard !editing, modifiers.isEmpty, key == AppShortcut.back.key else { return nil }
        return .back
    }
}
