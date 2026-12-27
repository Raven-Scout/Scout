import SwiftUI

/// The action item page's own keys (`AppShortcut.markDone`, `.snooze`, `.reopen`, `.back`): what a key press
/// does on the page, decided apart from the view so the rules are tested without a window.
nonisolated enum ActionItemPageKeys {
    enum Action: Equatable { case done, snooze, reopen, back }

    /// "d" done (open, writable), "s" snooze (open, writable), "r" reopen (done, writable), Esc back.
    /// Nil whenever `ownsKeys` is false: the comment box, the agent prompt or a popover has the keys.
    static func action(for key: KeyEquivalent, modifiers: EventModifiers, done: Bool, writable: Bool,
                       ownsKeys: Bool) -> Action? {
        guard ownsKeys, modifiers.subtracting([.capsLock, .numericPad, .function]).isEmpty else { return nil }
        if key == AppShortcut.back.key { return .back }
        guard writable else { return nil }
        let letter = String(key.character).lowercased()
        func matches(_ shortcut: KeyboardShortcut) -> Bool { letter == String(shortcut.key.character) }
        if done { return matches(AppShortcut.reopen) ? .reopen : nil }
        if matches(AppShortcut.markDone) { return .done }
        if matches(AppShortcut.snooze) { return .snooze }
        return nil
    }
}
