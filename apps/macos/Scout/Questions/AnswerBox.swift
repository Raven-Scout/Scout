import SwiftUI

/// The inline answer to one of Scout's questions (the prototype's `.ansbox` / `.ansrow`): a one-line field,
/// Send and Cancel. Return sends the trimmed text, Escape cancels, and Send stays off while the field holds
/// nothing but spaces. It keeps no state of its own beyond the field's focus, so the Questions page, the
/// question page and the Daily Briefing's block each own their draft.
struct AnswerBox: View {
    @Binding var text: String
    let onSend: (String) -> Void
    let onCancel: () -> Void

    static let placeholder = "Write your answer…"
    static let fieldID = "answer-box-field"
    static let sendID = "answer-box-send"
    static let cancelID = "answer-box-cancel"

    @FocusState private var focused: Bool
    /// Off while the caller's write runs (`.disabled`); the field takes the keys back when it turns on
    /// again, so a failed send can be fixed and sent at once.
    @Environment(\.isEnabled) private var isEnabled

    init(text: Binding<String>, onSend: @escaping (String) -> Void, onCancel: @escaping () -> Void) {
        self._text = text
        self.onSend = onSend
        self.onCancel = onCancel
    }

    /// The text Send sends: nil while there is nothing to send.
    nonisolated static func sendable(_ text: String) -> String? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    var body: some View {
        HStack(spacing: 8) {
            TextField(Self.placeholder, text: $text)
                // The prototype's `.ansrow input`: the question's serif, 15 pt.
                .dsFont(.headline, .serif)
                .dsField(focus: $focused)
                .onSubmit(send)
                .onExitCommand(perform: onCancel)
                .accessibilityLabel("Your answer")
                .accessibilityIdentifier(Self.fieldID)
            Button("Send", action: send)
                .buttonStyle(.ds(.primary, size: .small))
                .disabled(Self.sendable(text) == nil)
                .accessibilityIdentifier(Self.sendID)
                .help("Send the answer (Return)")
            Button("Cancel", action: onCancel)
                .buttonStyle(.ds(.secondary, size: .small))
                .accessibilityIdentifier(Self.cancelID)
                .help("Close without sending (Escape)")
        }
        // The Daily Briefing reads it as a comment editor's: while the field has the keys, the list's own keys
        // and the cursor row's ⌘↩ are off, and the list takes the keys back when the box goes.
        .preference(key: CommentEditorFocusedKey.self, value: focused)
        .onAppear { DispatchQueue.main.async { focused = true } }
        .onChange(of: isEnabled) { _, enabled in
            if enabled { focused = true }
        }
    }

    private func send() {
        guard let answer = Self.sendable(text) else { return }
        onSend(answer)
    }
}
