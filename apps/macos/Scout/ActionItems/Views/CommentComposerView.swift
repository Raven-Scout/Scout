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

/// The action item page's comment box (the prototype's `.cbox`): always open, its button "Comment". Esc lets
/// go of the keys, back to the page around it, and keeps the draft.
struct CommentComposerView: View {
    let task: ActionTask
    let displayedDate: Date
    /// Writes the comment; returns whether it landed. On false the composer
    /// keeps the text so a failed write never eats what the user typed. `@MainActor`, never a plain async
    /// closure: while it was a plain one, CI's Xcode 26.3 build crashed (EXC_BAD_ACCESS in swift_retain) when
    /// ⌘↵ posted a comment on an action item page. The other comment and snooze closures follow it.
    let onSubmit: @MainActor (String) async -> Bool
    /// Where the draft lives while the page is away (`PageDrafts`): the box starts from it and writes each
    /// change back, so a page drawn again on Back has what was typed. Nil: the box keeps its own.
    let draft: Binding<String>?

    @State private var state: CommentDraftState
    @FocusState private var editorFocused: Bool
    @Environment(\.openSettings) private var openSettings
    /// Read so the "Set your name" link goes away as soon as one is set.
    @AppStorage(CommentAuthor.defaultsKey) private var authorName: String = ""

    init(task: ActionTask, displayedDate: Date, draft: Binding<String>? = nil,
         onSubmit: @escaping @MainActor (String) async -> Bool) {
        self.task = task
        self.displayedDate = displayedDate
        self.draft = draft
        self.onSubmit = onSubmit
        _state = State(initialValue: CommentDraftState(text: draft?.wrappedValue ?? ""))
    }

    /// The prototype's `.cbox`: the box and, beside it at its top, Comment with its ⌘↵. Under them, only when
    /// there is something to say: who the comment is signed as, and Cancel for a draft.
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .top, spacing: 8) {
                CommentTextEditor(text: $state.text, focus: $editorFocused, minHeight: 32)
                    .preference(key: CommentDraftPendingKey.self,
                                value: !state.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    // Sent or cancelled, the text is cleared here and there.
                    .onChange(of: state.text) { _, text in draft?.wrappedValue = text }
                    // Esc is not a key for the page around it: it only lets go of the keys.
                    .onKeyPress(.escape) {
                        editorFocused = false
                        return .handled
                    }
                // ⌘↵ sends only while this editor has focus: Done on the cursor row owns it otherwise
                // (`commentEditorFocused`).
                EditorialActionButton(
                    "Comment", style: .primary,
                    keyboardShortcut: editorFocused ? AppShortcut.commit : nil
                ) { submit() }
                    .disabled(!state.canSubmit)
                    .padding(.top, 4)
            }
            let unsigned = !CommentAuthor.isNameSet(authorName: authorName)
            if unsigned || !state.text.isEmpty {
                HStack(spacing: 4) {
                    if unsigned {
                        // UI audit #85: say who the comment will be signed as, and
                        // where to change it, while Scout doesn't know the name.
                        Button("Signed \u{201C}\(CommentAuthor.fallback)\u{201D} · Set your name…") {
                            HelpActions.showSettings(openSettings, at: SettingsAnchor.authorship)
                        }
                        .buttonStyle(.ds(.link, size: .small))
                        .accessibilityHint("Opens Settings at Your name")
                    }
                    Spacer()
                    if !state.text.isEmpty {
                        EditorialActionButton("Cancel") { cancel() }
                    }
                }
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
