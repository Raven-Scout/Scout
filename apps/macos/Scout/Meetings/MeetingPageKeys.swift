import SwiftUI

/// The meeting page's own keys. The page has no single-letter keys: its letters are always text for a Prep
/// part or the Notes. While the page itself holds the keys (no text area does), Esc goes back, ↑ and ↓ move its
/// keyboard cursor over the parts that can be edited and the Notes, and Return opens the one under the cursor.
/// In a text area every key is the area's: Esc ends the edit first.
nonisolated enum MeetingPageKeys {
    enum Action: Equatable { case back, previous, next, open }

    /// The page's action for `key`; nil while a text area has the keys, and for any other key.
    static func action(for key: KeyEquivalent, modifiers: EventModifiers, editing: Bool) -> Action? {
        guard !editing, modifiers.subtracting([.capsLock, .numericPad, .function]).isEmpty else { return nil }
        switch key {
        case AppShortcut.back.key: return .back
        case .upArrow: return .previous
        case .downArrow: return .next
        case .return: return .open
        default: return nil
        }
    }
}
