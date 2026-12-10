import SwiftUI

/// Who may comment on an action item, and change its comments: the same rules on a row and on its page.
nonisolated enum CommentRules {
    /// Whether the comment composer shows. Open action items always; a done one only with a `[#TAG]`,
    /// because scoutctl reaches a done action item by `--by-id` alone (its `--subject` lookup matches open
    /// ones).
    static func canComment(_ task: ActionTask) -> Bool {
        !task.done || task.shortPrefix != nil
    }

    /// Whether a comment's Edit and Delete show: only where a comment could be added, and only while
    /// writes are on. With the engine check failing they'd fail every time, so they're left out like any
    /// write.
    static func canChangeComments(_ task: ActionTask, writesEnabled: Bool) -> Bool {
        writesEnabled && canComment(task)
    }
}

/// Collapsed-by-default composer. Most task cards don't need an editor
/// allocated — LazyVGrid ends up instantiating a ``TextEditor`` (NSTextView
/// under the hood) per open task, which stalls scroll on a full day. The
/// button is cheap; only once the user clicks does the editor materialize.
///
/// `expanded`: the box is always open (the action item page's, the
/// prototype's `.cbox`), its button reads "Comment", and Esc only gives the
/// keys back to the page around it.
struct CommentComposerView: View {
    let task: ActionTask
    let displayedDate: Date
    var expanded = false
    /// Writes the comment; returns whether it landed. On false the composer
    /// keeps the text so a failed write never eats what the user typed.
    let onSubmit: (String) async -> Bool

    init(task: ActionTask, displayedDate: Date, expanded: Bool = false,
         onSubmit: @escaping (String) async -> Bool) {
        self.task = task
        self.displayedDate = displayedDate
        self.expanded = expanded
        self.onSubmit = onSubmit
    }

    @State private var state = CommentDraftState()
    @FocusState private var editorFocused: Bool
    @Environment(\.openSettings) private var openSettings
    @Environment(\.cardClickFocus) private var clickFocus
    /// Read so the "Set your name" link goes away as soon as one is set.
    @AppStorage(CommentAuthor.defaultsKey) private var authorName: String = ""

    var body: some View {
        if expanded || state.expanded {
            expandedEditor
        } else {
            EditorialActionButton("Add comment", systemImage: "text.bubble") {
                // The editor takes the keys, not the list the click is on.
                clickFocus?.claimKeys()
                state.expanded = true
                DispatchQueue.main.async { editorFocused = true }
            }
        }
    }

    private var expandedEditor: some View {
        VStack(alignment: .leading, spacing: 6) {
            CommentTextEditor(text: $state.text, focus: $editorFocused, minHeight: 32)
                .preference(key: CommentDraftPendingKey.self,
                            value: !state.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                // Esc closes the box and keeps the draft for the next time it opens; an always-open box
                // only lets go of the keys. Either way Esc is not a key for the page around it.
                .onKeyPress(.escape) {
                    if expanded { editorFocused = false } else { state.close() }
                    return .handled
                }
            HStack(spacing: 4) {
                if !CommentAuthor.isNameSet(authorName: authorName) {
                    // UI audit #85: say who the comment will be signed as, and
                    // where to change it, while Scout doesn't know the name.
                    Button("Signed \u{201C}\(CommentAuthor.fallback)\u{201D} · Set your name…") {
                        HelpActions.showSettings(openSettings, at: SettingsAnchor.authorship)
                    }
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityHint("Opens Settings at Your name")
                }
                Spacer()
                if !expanded || !state.text.isEmpty {
                    EditorialActionButton("Cancel") { cancel() }
                }
                // ⌘↵ sends only while this editor has focus: another card's
                // composer, or Done on the keyboard-current card, owns it
                // otherwise (`commentEditorFocused`).
                EditorialActionButton(
                    expanded ? "Comment" : "Send", style: .primary,
                    keyboardShortcut: editorFocused ? AppShortcut.commit : nil
                ) { submit() }
                    .disabled(!state.canSubmit)
            }
        }
    }

    private func cancel() {
        state.cancel()
    }

    private func submit() {
        guard let text = state.beginSubmit() else { return }
        Task { @MainActor in
            let landed = await onSubmit(text)
            state.finishSubmit(succeeded: landed)
        }
    }
}

/// The composer's draft. The text is cleared only once the write lands; a
/// failed send leaves it in the open editor to retry or copy.
struct CommentDraftState: Equatable {
    var text = ""
    var expanded = false
    private(set) var submitting = false

    init(text: String = "", expanded: Bool = false) {
        self.text = text
        self.expanded = expanded
    }

    var canSubmit: Bool {
        !submitting && !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    /// Marks the draft as sending and returns the text to write, or nil when
    /// there is nothing to send. Does not clear the text.
    mutating func beginSubmit() -> String? {
        guard canSubmit else { return nil }
        submitting = true
        return text.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    mutating func finishSubmit(succeeded: Bool) {
        submitting = false
        guard succeeded else { return }
        text = ""
        expanded = false
    }

    mutating func cancel() {
        text = ""
        expanded = false
    }

    /// Closes the box and keeps the text, for the next time it opens (Esc).
    mutating func close() {
        expanded = false
    }
}

/// The comment text field: serif like the comment bodies, on the recessed input
/// surface. Shared by the composer and the inline comment editor.
struct CommentTextEditor: View {
    @Binding var text: String
    let focus: FocusState<Bool>.Binding
    var minHeight: CGFloat = 32

    var body: some View {
        TextEditor(text: $text)
            .dsFont(.body, .serif)
            .foregroundStyle(DS.Ink.p1)
            .focused(focus)
            .scrollContentBackground(.hidden)
            .padding(.horizontal, 6)
            .padding(.vertical, 4)
            .frame(minHeight: minHeight, maxHeight: 120)
            .neumorphicPressed(cornerRadius: 5)
            .preference(key: CommentEditorFocusedKey.self, value: focus.wrappedValue)
    }
}

/// True while any comment editor on the page has keyboard focus. Action Items
/// reads it so ⌘↵ goes to that editor's Send or Save, not to Done on the
/// keyboard-current card: two buttons bound to one key would fire either.
struct CommentEditorFocusedKey: PreferenceKey {
    static let defaultValue = false
    static func reduce(value: inout Bool, nextValue: () -> Bool) {
        value = value || nextValue()
    }
}

/// True while a comment box on the page holds text: the action item page keeps that box when its day turns
/// read only.
struct CommentDraftPendingKey: PreferenceKey {
    static let defaultValue = false
    static func reduce(value: inout Bool, nextValue: () -> Bool) {
        value = value || nextValue()
    }
}
