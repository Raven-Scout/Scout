import AppKit
import SwiftUI

/// What the composer is writing: a comment, or a new question for the thread.
nonisolated enum LabComposerMode: Equatable, Sendable {
    case comment, question
}

/// One thing a comment can be about: the whole thread, an open question, or an experiment.
nonisolated struct LabCommentChoice: Equatable, Identifiable, Sendable {
    let target: LabCommentTarget
    let label: String
    var id: String { target.flag }
}

/// The thread's one composer, at its foot. Collapsed behind **Comment** and **Ask a new
/// question** until one is clicked, like Action Items' "Add comment". A comment can be about
/// the whole thread, an open question or an experiment; a new question is sent the way the
/// engine reads one (a thread comment starting `Q:`), so the owner never has to type the prefix.
/// It says who the comment is signed as while no name is set, and sends with ⌘↵ while it has
/// focus.
///
/// `CommentComposerView` is typed to `ActionTask` and stays untouched (ruling P3-f);
/// this reuses its draft state and text field.
struct LabCommentComposer: View {
    /// What a comment can be about; the first is the whole thread (`choices(for:)`).
    let choices: [LabCommentChoice]
    /// Another write (a verb or a comment) is in flight: Send waits, as the verb buttons do.
    var writing: Bool = false
    /// Writes the comment on its target; returns whether it landed. On false the editor
    /// keeps the text.
    let onSubmit: (LabCommentTarget, String) async -> Bool

    nonisolated static let commentButton = "Comment"
    nonisolated static let questionButton = "Ask a new question"
    nonisolated static let aboutLabel = "About"

    nonisolated static func canSend(canSubmit: Bool, writing: Bool) -> Bool {
        canSubmit && !writing
    }

    @State private var state = CommentDraftState()
    @State private var mode: LabComposerMode = .comment
    @State private var aboutID = LabCommentTarget.thread.flag
    @FocusState private var editorFocused: Bool
    @Environment(\.openSettings) private var openSettings
    /// Read so the "Set your name" link goes away as soon as one is set.
    @AppStorage(CommentAuthor.defaultsKey) private var authorName: String = ""

    // MARK: - Rules

    /// The whole thread, then each open question, then each experiment still planned or running.
    nonisolated static func choices(for doc: LabThreadDocument) -> [LabCommentChoice] {
        var choices = [LabCommentChoice(target: .thread, label: "The whole thread")]
        for q in doc.open {
            choices.append(LabCommentChoice(target: .question(q.qid), label: "\(q.qid): \(short(q.text))"))
        }
        for e in doc.experiments where e.status == "planned" || e.status == "running" {
            choices.append(LabCommentChoice(target: .experiment(e.eid), label: "\(e.eid): \(short(e.title))"))
        }
        return choices
    }

    /// What is sent, and on what. A new question goes on the thread as a comment starting
    /// `Q:`, which the engine reads as a question to add; one already starting so is sent as
    /// written.
    nonisolated static func outgoing(mode: LabComposerMode, about: LabCommentTarget,
                                     text: String) -> (target: LabCommentTarget, text: String) {
        switch mode {
        case .comment:
            return (about, text)
        case .question:
            let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.lowercased().hasPrefix("q:") { return (.thread, trimmed) }
            return (.thread, "Q: \(trimmed)")
        }
    }

    nonisolated static func placeholder(for mode: LabComposerMode) -> String {
        switch mode {
        case .comment: return "Write to Scout. It answers in its next research run."
        case .question: return "Ask Scout a new question to work on in this thread."
        }
    }

    nonisolated static func accessibilityLabel(for target: LabCommentTarget) -> String {
        switch target {
        case .thread: return "Comment on this thread"
        case .question(let qid): return "Comment on \(qid)"
        case .experiment(let eid): return "Comment on \(eid)"
        }
    }

    /// What VoiceOver says for the editor's Cancel and Send (or Ask): what each one applies to.
    nonisolated static func buttonLabels(mode: LabComposerMode, about: LabCommentTarget) -> (cancel: String, send: String) {
        if mode == .question { return ("Cancel the new question", "Ask Scout this question") }
        let what = accessibilityLabel(for: about).replacingOccurrences(of: "Comment on ", with: "")
        return ("Cancel the comment on \(what)", "Send the comment on \(what)")
    }

    /// A question or title cut to fit a menu item.
    private nonisolated static func short(_ text: String) -> String {
        let plain = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return plain.count > 60 ? String(plain.prefix(59)) + "…" : plain
    }

    private var about: LabCommentTarget {
        choices.first { $0.id == aboutID }?.target ?? .thread
    }

    // MARK: - View

    var body: some View {
        if state.expanded {
            editor
        } else {
            HStack(spacing: 8) {
                EditorialActionButton(Self.commentButton, systemImage: "text.bubble") { open(.comment) }
                    .accessibilityLabel(Self.accessibilityLabel(for: .thread))
                EditorialActionButton(Self.questionButton, systemImage: "questionmark.bubble") { open(.question) }
            }
        }
    }

    private func open(_ next: LabComposerMode) {
        mode = next
        aboutID = LabCommentTarget.thread.flag
        state.expanded = true
        DispatchQueue.main.async { editorFocused = true }
    }

    private var editor: some View {
        VStack(alignment: .leading, spacing: 6) {
            if mode == .comment && choices.count > 1 {
                LabCommentAboutPicker(choices: choices, aboutID: $aboutID)
            }
            CommentTextEditor(text: $state.text, focus: $editorFocused, minHeight: 32)
                .refusesKeysWhenDisabled()
                .overlay(alignment: .topLeading) {
                    if state.text.isEmpty {
                        Text(Self.placeholder(for: mode))
                            .dsFont(.body, .serif)
                            .foregroundStyle(DS.Ink.p4)
                            .padding(.horizontal, 11)
                            .padding(.vertical, 4)
                            .allowsHitTesting(false)
                            .accessibilityHidden(true)
                    }
                }
                .accessibilityLabel(mode == .question ? Self.questionButton : Self.accessibilityLabel(for: about))
            HStack(spacing: 4) {
                if !CommentAuthor.isNameSet(authorName: authorName) {
                    Button("Signed \u{201C}\(CommentAuthor.fallback)\u{201D} · Set your name…") {
                        HelpActions.showSettings(openSettings, at: SettingsAnchor.authorship)
                    }
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityHint("Opens Settings at Your name")
                }
                Spacer()
                let labels = Self.buttonLabels(mode: mode, about: about)
                EditorialActionButton("Cancel") { state.cancel() }
                    .accessibilityLabel(labels.cancel)
                EditorialActionButton(
                    mode == .question ? "Ask" : "Send", style: .primary,
                    keyboardShortcut: editorFocused ? AppShortcut.commit : nil
                ) { submit() }
                    .disabled(!Self.canSend(canSubmit: state.canSubmit, writing: writing))
                    .accessibilityLabel(labels.send)
            }
        }
    }

    private func submit() {
        guard !writing, let text = state.beginSubmit() else { return }
        let sent = Self.outgoing(mode: mode, about: about, text: text)
        Task { @MainActor in
            let landed = await onSubmit(sent.target, sent.text)
            state.finishSubmit(succeeded: landed)
        }
    }
}

/// What a comment is about, as a menu: as wide as its longest choice, or as its pane when
/// that is narrower. One that couldn't shrink pushed the whole page past the pane's edge.
struct LabCommentAboutPicker: View {
    let choices: [LabCommentChoice]
    @Binding var aboutID: String

    var body: some View {
        ViewThatFits(in: .horizontal) {
            picker.fixedSize()
            picker
        }
    }

    private var picker: some View {
        Picker(LabCommentComposer.aboutLabel, selection: $aboutID) {
            ForEach(choices) { choice in
                Text(choice.label).tag(choice.id)
            }
        }
        .pickerStyle(.menu)
    }
}

extension View {
    /// For a `TextEditor`: takes the keys from it, and keeps Tab off it, while it is disabled.
    /// SwiftUI leaves a disabled one editable, so a comment box covered by a note went on
    /// taking what was typed. The box, its text and its caret stay as they are.
    func refusesKeysWhenDisabled() -> some View { background(DisabledTextEditorKeys()) }
}

private struct DisabledTextEditorKeys: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView { NSView() }

    func updateNSView(_ marker: NSView, context: Context) {
        let enabled = context.environment.isEnabled
        guard let box = Self.textBox(at: marker) else { return }
        if !enabled { box.window?.releaseKeys(from: box) }
        // Tab stops at the text view even when that is hidden, but not when its scroll view is.
        if box.isHidden == enabled { box.isHidden = !enabled }
    }

    /// The text view over `marker`, as the scroll view it is in. SwiftUI puts it beside the
    /// marker, in the page's scroll view, so another page's box in the same place is further
    /// away than this one.
    private static func textBox(at marker: NSView) -> NSScrollView? {
        let place = marker.convert(marker.bounds, to: nil)
        func find(in view: NSView) -> NSScrollView? {
            if let text = view as? NSTextView, !text.isFieldEditor,
               let box = text.enclosingScrollView, box.convert(box.bounds, to: nil).intersects(place) { return box }
            return view.subviews.lazy.compactMap(find).first
        }
        return sequence(first: marker, next: \.superview).lazy.compactMap(find).first
    }
}
