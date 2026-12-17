import SwiftUI

/// The one-line composer of a floating row bar: an icon, a field and one action button with the Return
/// keycap. The action items' comment bar and the answer bar of a question are both this view.
///
/// Return sends the trimmed text and Escape closes; there is no Cancel. Text that is empty or all spaces
/// leaves the button off. While `submit` runs, the field and the button are off. A failure shows under the
/// field, which keeps its text and takes the keys again; a send that landed closes the bar and drops the
/// draft (`CommentDraftState`). The caller owns the draft, so it survives the bar closing without a send.
struct RowComposerBar: View {
    nonisolated struct Style: Equatable, Sendable {
        let systemImage: String
        let placeholder: String
        let actionTitle: String
        let fieldID: String
        let sendID: String
        /// Says so through `CommentEditorFocusedKey` while the field has the keys. A bar inside the Daily
        /// Briefing's list does (its own keys and the cursor row's ⌘↩ stay off while typing); the action
        /// items' own bars do not, the list already knows one is open.
        var reportsEditorFocus = false

        static let comment = Style(systemImage: "text.bubble", placeholder: "Add a comment", actionTitle: "Comment",
                                   fieldID: "briefing-row-comment-field", sendID: "briefing-row-comment-send")
        static let answer = Style(systemImage: "arrowshape.turn.up.left", placeholder: "Write your answer",
                                  actionTitle: "Answer", fieldID: "question-answer-field",
                                  sendID: "question-answer-send", reportsEditorFocus: true)
    }

    let style: Style
    @Binding var draft: CommentDraftState
    @Binding var isOpen: Bool
    /// Off while the caller cannot take a send at all (writes are off, another write on the row runs).
    var enabled = true
    /// Writes the trimmed text; nil when it landed, or the line to show under the field.
    let submit: @MainActor (String) async -> String?

    @FocusState private var focused: Bool
    @State private var failure: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Image(systemName: style.systemImage)
                    .font(DS.font(.headline))
                    .foregroundStyle(DS.Accent.fill)
                    .frame(width: 16, height: 16)
                    .accessibilityHidden(true)
                TextField(style.placeholder, text: $draft.text)
                    .dsField(focus: $focused, inline: true)
                    .accessibilityIdentifier(style.fieldID)
                    .onSubmit(send)
                    .onKeyPress(.escape) {
                        isOpen = false
                        return .handled
                    }
                    .disabled(draft.submitting || !enabled)
                    .task {
                        try? await Task.sleep(for: .milliseconds(50))
                        if !Task.isCancelled, isOpen { focused = true }
                    }
                EditorialActionButton(style.actionTitle, style: .primary, keycap: .defaultAction, action: send)
                    .fixedSize()
                    .accessibilityIdentifier(style.sendID)
                    .disabled(!enabled || !draft.canSubmit)
            }
            if let failure {
                Text(failure)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
            }
        }
        .modifier(DSAgentBar(active: true, focused: focused))
        .contentShape(Rectangle())
        .onTapGesture { if isOpen { focused = true } }
        .preference(key: CommentEditorFocusedKey.self, value: style.reportsEditorFocus && focused)
    }

    private func send() {
        guard isOpen, enabled, let text = draft.beginSubmit() else { return }
        Task { @MainActor in
            let error = await submit(text)
            draft.finishSubmit(succeeded: error == nil)
            guard isOpen else { return }
            if let error {
                failure = error
                focused = true
                // Again a turn later: the field was off while the send ran, and a field that is only now
                // enabled again can miss the first request.
                DispatchQueue.main.async { if isOpen { focused = true } }
            } else {
                isOpen = false
            }
        }
    }
}
