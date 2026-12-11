import SwiftUI

/// The meeting page's own keys. The page has no single-letter keys: its letters are always text for a Prep
/// part or the Notes. Esc goes back only while no text area has the keys; in one, Esc ends the edit first.
nonisolated enum MeetingPageKeys {
    enum Action: Equatable { case back }

    /// Esc goes back only when no editor has the keys; any other key is never the page's.
    static func action(for key: KeyEquivalent, modifiers: EventModifiers, editing: Bool) -> Action? {
        guard !editing, modifiers.subtracting([.capsLock, .numericPad, .function]).isEmpty else { return nil }
        return key == AppShortcut.back.key ? .back : nil
    }
}
