import SwiftUI

/// Inline threaded comments under a task. Editorial voice: `> scout` for
/// SCOUT-generated lines, `// user` for human replies, in mono; comment
/// body in serif. Sits in a sunk panel with a left hairline rule.
///
/// Each comment row that `scoutctl` can address exposes hover-revealed
/// edit/delete affordances backed by `scoutctl action-items edit-comment` /
/// `delete-comment`. The 1-based `index` here counts the comments shown; the
/// card maps it to scoutctl's `--index` through
/// `ActionTask.commentSelector(at:)`.
struct CommentListView: View {
    let comments: [TaskComment]
    /// Invoked when the user clicks edit on a comment. The closure receives
    /// the 1-based index of the comment and the new body text.
    var onEdit: ((Int, String) async -> Bool)? = nil
    /// Invoked when the user clicks delete on a comment. The closure
    /// receives the 1-based index of the comment.
    var onDelete: ((Int) async -> Void)? = nil

    /// Rows whose editor is open, as their comments read when it opened.
    @State private var editing: [Row] = []

    /// One row, known by what its comment says. Not by its place: a run that
    /// adds or removes a comment above would leave an open editor, or the
    /// delete question, on the comment that moved into that place.
    struct Row: Identifiable, Equatable {
        struct ID: Hashable {
            /// The comment without its `engineIndex`, which is a place.
            let content: TaskComment
            /// Tells comments that read the same apart: 1 for the first.
            let copy: Int
        }

        let id: ID
        let comment: TaskComment
        /// 1-based place among the comments shown. Nil when there is nothing
        /// to write to: the comment is gone from the file or reads
        /// differently now, or `scoutctl` can't reach it.
        let index: Int?
    }

    /// A row per comment, then one for each open editor whose comment is no
    /// longer there, so what was typed stays on screen.
    static func rows(for comments: [TaskComment], editing: [Row] = []) -> [Row] {
        var copies: [TaskComment: Int] = [:]
        let rows = comments.enumerated().map { offset, comment in
            let content = TaskComment(author: comment.author, timestamp: comment.timestamp, text: comment.text)
            let copy = copies[content, default: 0] + 1
            copies[content] = copy
            return Row(id: .init(content: content, copy: copy), comment: comment,
                       index: comment.engineIndex == nil ? nil : offset + 1)
        }
        let shown = Set(rows.map(\.id))
        return rows + editing.filter { !shown.contains($0.id) }
            .map { Row(id: $0.id, comment: $0.comment, index: nil) }
    }

    /// Edit and delete show only for a comment `scoutctl` can reach by
    /// `--index`. For any other form (an inline `//==<< … >>==//` note, a
    /// quote line, a comment after a blank line) the index would be a guess,
    /// and a guess can land on another task's line (#556).
    static func offersActions(_ comment: TaskComment, canEdit: Bool, canDelete: Bool) -> Bool {
        comment.engineIndex != nil && (canEdit || canDelete)
    }

    var body: some View {
        let rows = Self.rows(for: comments, editing: editing)
        if rows.isEmpty {
            EmptyView()
        } else {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(rows) { row in
                    CommentRow(
                        index: row.index,
                        comment: row.comment,
                        onEdit: onEdit,
                        onDelete: onDelete,
                        onEditing: { open in
                            editing.removeAll { $0.id == row.id }
                            if open { editing.append(row) }
                        }
                    )
                }
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(DS.Paper.sunk.opacity(0.6))
            .overlay(alignment: .leading) {
                Rectangle().fill(DS.Rule.hard).frame(width: 2)
            }
            .clipShape(RoundedRectangle(cornerRadius: 6))
        }
    }
}

private struct CommentRow: View {
    /// See `CommentListView.Row.index`.
    let index: Int?
    let comment: TaskComment
    let onEdit: ((Int, String) async -> Bool)?
    let onDelete: ((Int) async -> Void)?
    /// The editor opened or closed.
    let onEditing: (Bool) -> Void

    @State private var hovering = false
    @State private var editing = false
    @State private var draft = ""
    @State private var submitting = false
    @State private var confirmingDelete = false
    @FocusState private var editorFocused: Bool
    @Environment(\.cardClickFocus) private var clickFocus

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Text(markGlyph(for: comment.author))
                .font(DS.font(.caption, .mono, weight: .medium))
                .foregroundStyle(DS.Ink.p4)
                .padding(.top, 2)
                .frame(width: 14, alignment: .leading)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(comment.author)
                        .font(DS.font(.label, weight: .medium))
                        .foregroundStyle(authorColor(comment.author))
                    if !comment.timestamp.isEmpty {
                        Text(comment.timestamp)
                            .font(DS.font(.caption, .mono))
                            .foregroundStyle(DS.Ink.p4)
                    }
                    Spacer(minLength: 8)
                    if hovering && !editing, CommentListView.offersActions(comment, canEdit: onEdit != nil, canDelete: onDelete != nil) {
                        actions
                    }
                }
                if editing {
                    editor
                } else {
                    InlineMarkdownText(comment.text)
                        .dsFont(.body, .serif)
                        .foregroundStyle(DS.Ink.p3)
                        .lineSpacing(2)
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
            }
        }
        .onKeyWindowHover { hovering = $0 }
        .onChange(of: editing) { _, open in onEditing(open) }
        .alert("Delete this comment?", isPresented: $confirmingDelete) {
            Button("Delete", role: .destructive) { performDelete() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Removes the line from today's markdown. Git history keeps it.")
        }
    }

    private var actions: some View {
        HStack(spacing: 4) {
            if onEdit != nil {
                Button {
                    // The editor takes the keys, not the list the click is on.
                    clickFocus?.claimKeys()
                    draft = comment.text
                    editing = true
                    DispatchQueue.main.async { editorFocused = true }
                } label: {
                    Image(systemName: "pencil")
                        .font(DS.font(.caption2))
                }
                .buttonStyle(.plainHit)
                .foregroundStyle(DS.Ink.p3)
                .help("Edit comment")
                .accessibilityLabel("Edit comment")
            }
            if onDelete != nil {
                Button {
                    confirmingDelete = true
                } label: {
                    Image(systemName: "trash")
                        .font(DS.font(.caption2))
                }
                .buttonStyle(.plainHit)
                .foregroundStyle(DS.Ink.p3)
                .help("Delete comment")
                .accessibilityLabel("Delete comment")
            }
        }
    }

    private var editor: some View {
        VStack(alignment: .leading, spacing: 6) {
            CommentTextEditor(text: $draft, focus: $editorFocused, minHeight: 28)
            if index == nil && !submitting {
                Text("This comment changed in the file, so your edit can't be saved. Copy your text to keep it.")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 4) {
                Spacer()
                EditorialActionButton("Cancel") {
                    draft = ""
                    editing = false
                }
                // ⌘↵ saves only while this editor has focus (see the composer).
                EditorialActionButton(
                    "Save", style: .primary,
                    keyboardShortcut: editorFocused ? AppShortcut.commit : nil
                ) { performSave() }
                    .disabled(
                        submitting || index == nil ||
                        draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
                        draft == comment.text
                    )
                    // A new button when the comment's place changes: ⌘↵ keeps
                    // running the action it was bound with, for the old place.
                    .id([index, comment.engineIndex])
            }
        }
    }

    private func performSave() {
        let trimmed = draft.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, !submitting, trimmed != comment.text, let index, let onEdit else { return }
        submitting = true
        Task { @MainActor in
            // A failed write keeps the editor open with the text intact.
            let landed = await onEdit(index, trimmed)
            submitting = false
            guard landed else { return }
            editing = false
            draft = ""
        }
    }

    private func performDelete() {
        guard !submitting, let index, let onDelete else { return }
        submitting = true
        Task { @MainActor in
            await onDelete(index)
            submitting = false
        }
    }

    private func markGlyph(for author: String) -> String {
        let a = author.lowercased()
        if a == "scout" || a.contains("briefing") || a.contains("dreaming") { return ">" }
        let userName = CommentAuthor.configuredName()
        if CommentAuthor.isOwn(commentAuthor: author, userName: userName) { return "//" }
        return "·"
    }

    private func authorColor(_ author: String) -> Color {
        let a = author.lowercased()
        if a == "scout" || a.contains("briefing") || a.contains("dreaming") { return DS.Accent.ink }
        return DS.Ink.p2
    }
}
