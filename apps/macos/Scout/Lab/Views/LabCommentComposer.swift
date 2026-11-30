import SwiftUI

/// The Lab's comment composer, on the thread, a question or an experiment. Collapsed
/// behind **Comment** until clicked, like Action Items' "Add comment"; it says who the
/// comment is signed as while no name is set, and sends with ⌘↵ while it has focus.
/// A thread-level comment that starts `Q:` asks Scout a new question.
///
/// `CommentComposerView` is typed to `ActionTask` and stays untouched (ruling P3-f);
/// this reuses its draft state and text field.
struct LabCommentComposer: View {
    let target: LabCommentTarget
    /// Another write (a verb or a comment) is in flight: Send waits, as the verb buttons do.
    var writing: Bool = false
    /// Writes the comment; returns whether it landed. On false the editor keeps the text.
    let onSubmit: (String) async -> Bool

    nonisolated static func canSend(canSubmit: Bool, writing: Bool) -> Bool {
        canSubmit && !writing
    }

    @State private var state = CommentDraftState()
    @FocusState private var editorFocused: Bool
    @Environment(\.openSettings) private var openSettings
    /// Read so the "Set your name" link goes away as soon as one is set.
    @AppStorage(CommentAuthor.defaultsKey) private var authorName: String = ""

    nonisolated static func placeholder(for target: LabCommentTarget) -> String? {
        target == .thread ? "Comment, or start with Q: to ask a new question" : nil
    }

    nonisolated static func accessibilityLabel(for target: LabCommentTarget) -> String {
        switch target {
        case .thread: return "Comment on this thread"
        case .question(let qid): return "Comment on \(qid)"
        case .experiment(let eid): return "Comment on \(eid)"
        }
    }

    /// "comment on Q3", for "Send comment on Q3".
    private var inSentence: String {
        let label = Self.accessibilityLabel(for: target)
        return label.prefix(1).lowercased() + label.dropFirst()
    }

    var body: some View {
        if state.expanded {
            editor
        } else {
            EditorialActionButton("Comment", systemImage: "text.bubble") {
                state.expanded = true
                DispatchQueue.main.async { editorFocused = true }
            }
            .accessibilityLabel(Self.accessibilityLabel(for: target))
        }
    }

    private var editor: some View {
        VStack(alignment: .leading, spacing: 6) {
            CommentTextEditor(text: $state.text, focus: $editorFocused, minHeight: 32)
                .overlay(alignment: .topLeading) {
                    if let placeholder = Self.placeholder(for: target), state.text.isEmpty {
                        Text(placeholder)
                            .dsFont(.body, .serif)
                            .foregroundStyle(DS.Ink.p4)
                            .padding(.horizontal, 11)
                            .padding(.vertical, 4)
                            .allowsHitTesting(false)
                            .accessibilityHidden(true)
                    }
                }
                .accessibilityLabel(Self.accessibilityLabel(for: target))
            HStack(spacing: 4) {
                if !CommentAuthor.isNameSet(authorName: authorName) {
                    Button("Signed \u{201C}\(CommentAuthor.fallback)\u{201D} · Set your name…") {
                        HelpActions.showSettings(openSettings, at: SettingsAnchor.authorship)
                    }
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityHint("Opens Settings at Your name")
                }
                Spacer()
                EditorialActionButton("Cancel") { state.cancel() }
                    .accessibilityLabel("Cancel \(inSentence)")
                EditorialActionButton(
                    "Send", style: .primary,
                    keyboardShortcut: editorFocused ? AppShortcut.commit : nil
                ) { submit() }
                    .disabled(!Self.canSend(canSubmit: state.canSubmit, writing: writing))
                    .accessibilityLabel("Send \(inSentence)")
            }
        }
    }

    private func submit() {
        guard !writing, let text = state.beginSubmit() else { return }
        Task { @MainActor in
            let landed = await onSubmit(text)
            state.finishSubmit(succeeded: landed)
        }
    }
}
