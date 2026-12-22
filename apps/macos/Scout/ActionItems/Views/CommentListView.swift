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
    /// The write for an edit: from the 1-based index of the comment and the new
    /// body text. Nil when the comment can't be written to.
    var onEdit: Edit? = nil
    /// The write for a delete: from the 1-based index of the comment.
    var onDelete: Delete? = nil
    /// Where an edit's text is kept while the card is closed. Nil keeps none.
    var keeping: Keeping? = nil

    /// The draft store, and the task whose comments these are.
    struct Keeping {
        let store: CommentDraftStore
        let task: ActionTask
        let key: CommentDraftTaskKey
    }

    /// Runs a write; says whether it landed.
    ///
    /// It takes no arguments: `performSave` and `performDelete` say why.
    typealias Write = @MainActor () async -> Bool
    typealias Edit = @MainActor (Int, String) -> Write?
    typealias Delete = @MainActor (Int) -> Write?

    /// The open editors and delete questions, in the order they opened.
    @State private var editors: [Editor] = []

    /// What a row reports about its editor or delete question.
    enum EditorState: Equatable {
        case open, saving(String), closed
    }

    /// An open editor or delete question, with what its row needs to stay in
    /// place once its comment is gone from the file. Were the question's row to
    /// go, SwiftUI would close its sheet in the middle of a layout pass, which
    /// can crash in AppKit.
    struct Editor: Equatable {
        let row: Row
        /// The row above when the editor opened, and the number of rows above
        /// it, for when that one is gone too.
        let above: Row.ID?
        let offset: Int
        /// How many comments read the same when the editor opened, this one
        /// included.
        let copies: Int
        /// The text being saved.
        var saving: String?
    }

    /// One row, known by what its comment says. Not by its place: a run that
    /// adds or removes a comment above would leave an open editor, or the
    /// delete question, on the comment that moved into that place.
    nonisolated struct Row: Identifiable, Equatable {
        struct ID: Hashable, Sendable {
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

    /// A row per comment, and one for each open editor or delete question whose
    /// comment is no longer there, where it was, so what was typed stays on
    /// screen. With comments that read the same, one more or one less of them
    /// counts as gone too: nothing says which one the editor was opened on.
    static func rows(for comments: [TaskComment], editors: [Editor] = []) -> [Row] {
        var copies: [TaskComment: Int] = [:]
        var rows = comments.enumerated().map { offset, comment in
            let content = TaskComment(author: comment.author, timestamp: comment.timestamp, text: comment.text)
            let copy = copies[content, default: 0] + 1
            copies[content] = copy
            return Row(id: .init(content: content, copy: copy), comment: comment,
                       index: comment.engineIndex == nil ? nil : offset + 1)
        }
        let held = Set(editors.map(\.row.id))
        for editor in editors {
            let id = editor.row.id
            let above = editor.above.flatMap { above in rows.firstIndex { $0.id == above } }
            let place = above.map { $0 + 1 } ?? min(editor.offset, rows.count)
            let shown = rows.firstIndex { $0.id == id }
            // The new text of this editor's own save, which the page can show
            // before the save is done.
            if place < rows.count, rows[place].comment.text == editor.saving,
               rows[place].comment.author == id.content.author, !held.contains(rows[place].id) {
                if let shown {
                    // A copy below that now counts as the editor's number.
                    let free = rows.count { $0.id.content == id.content } + 1
                    rows[shown] = Row(id: .init(content: id.content, copy: free),
                                      comment: rows[shown].comment, index: rows[shown].index)
                }
                rows[place] = Row(id: id, comment: rows[place].comment, index: rows[place].index)
            } else if let shown {
                if copies[id.content] != editor.copies {
                    rows[shown] = Row(id: id, comment: rows[shown].comment, index: nil)
                }
            } else {
                rows.insert(Row(id: id, comment: editor.row.comment, index: nil), at: place)
            }
        }
        return rows
    }

    private func note(_ state: EditorState, of row: Row, in rows: [Row]) {
        let known = editors.firstIndex { $0.row.id == row.id }
        switch state {
        case .open:
            if let known {
                editors[known].saving = nil
            } else if let offset = rows.firstIndex(of: row) {
                editors.append(Editor(row: row, above: offset > 0 ? rows[offset - 1].id : nil, offset: offset,
                                      copies: rows.count { $0.id.content == row.id.content }))
            }
        case .saving(let text):
            if let known { editors[known].saving = text }
        case .closed:
            editors.removeAll { $0.row.id == row.id }
        }
    }

    /// What an edit of `row`'s comment is kept under: the row, and how many
    /// comments read the same, from when its editor opened.
    private func draft(of row: Row, in rows: [Row]) -> CommentRow.Keeper? {
        keeping.map { keeping in
            let copies = editors.first { $0.row.id == row.id }?.copies
                ?? rows.count { $0.id.content == row.id.content }
            return .init(store: keeping.store, task: keeping.task,
                         key: CommentDraftID(task: keeping.key, target: .edit(row.id, copies: copies)))
        }
    }

    /// Edit and delete show only for a comment `scoutctl` can reach by
    /// `--index`. For any other form (an inline `//==<< … >>==//` note, a
    /// quote line, a comment after a blank line) the index would be a guess,
    /// and a guess can land on another task's line (#556).
    static func offersActions(_ comment: TaskComment, canEdit: Bool, canDelete: Bool) -> Bool {
        comment.engineIndex != nil && (canEdit || canDelete)
    }

    var body: some View {
        let rows = Self.rows(for: comments, editors: editors)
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
                        onEditing: { note($0, of: row, in: rows) },
                        keeper: draft(of: row, in: rows)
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

struct CommentRow: View {
    /// See `CommentListView.Row.index`.
    let index: Int?
    let comment: TaskComment
    let onEdit: CommentListView.Edit?
    let onDelete: CommentListView.Delete?
    let onEditing: (CommentListView.EditorState) -> Void
    /// Where an edit's text is kept while the card is closed, as for the
    /// composer (`CommentDraftStore`).
    private let keeper: Keeper?
    /// The kept edit's write, so an editor built again mid-Save doesn't save
    /// twice, and closes once the first lands.
    private let sending: CommentSendState?

    struct Keeper {
        let store: CommentDraftStore
        let task: ActionTask
        let key: CommentDraftID
    }

    @State private var hovering = false
    @State private var editing = false
    @State private var draft = ""
    @State private var submitting = false
    @State private var confirmingDelete = false
    @FocusState private var editorFocused: Bool
    @Environment(\.cardClickFocus) private var clickFocus
    /// Save and Delete are off; opening the editor and typing are not.
    @Environment(\.actionItemsSaving) private var saving

    /// `hovering` and `draft` start the row under the pointer or being edited,
    /// for tests: both states otherwise need the pointer in a key window.
    init(index: Int?, comment: TaskComment,
         onEdit: CommentListView.Edit?, onDelete: CommentListView.Delete?,
         onEditing: @escaping (CommentListView.EditorState) -> Void = { _ in },
         keeper: Keeper? = nil, hovering: Bool = false, draft: String? = nil) {
        self.index = index
        self.comment = comment
        self.onEdit = onEdit
        self.onDelete = onDelete
        self.onEditing = onEditing
        self.keeper = keeper
        sending = keeper.map { $0.store.sendState(for: $0.key) }
        // An edit kept from before the card closed opens again as it was, with
        // writes off too (Save waits for them).
        let draft = draft ?? keeper.flatMap { $0.store.text(for: $0.key) }
        _hovering = State(initialValue: hovering)
        _editing = State(initialValue: draft != nil)
        _draft = State(initialValue: draft ?? "")
    }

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
                        .keepsDraft(keeper?.key, in: keeper?.store) { kept in
                            // Nothing kept for this comment of the task the
                            // row is on now: no edit of it is open. A box
                            // opened and not changed yet stays as it is.
                            if let kept { draft = kept } else if draft != comment.text { close() }
                        }
                        .onChange(of: draft) { _, text in
                            guard let keeper else { return }
                            keeper.store.update(text, for: keeper.key, task: keeper.task)
                        }
                        // The end of a Save begun before the card closed.
                        .onChange(of: sending?.landed ?? 0) { before, landed in
                            if landed > before { close() }
                        }
                        .onChange(of: sendInFlight) { _, inFlight in
                            // Still kept: that Save failed.
                            if !inFlight, editing, let keeper, keeper.store.text(for: keeper.key) != nil {
                                onEditing(.open)
                            }
                        }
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
        .onChange(of: editing || confirmingDelete) { _, open in onEditing(open ? .open : .closed) }
        // `onChange` says nothing about an editor the row was built with.
        .onAppear {
            guard editing else { return }
            onEditing(.open)
            if sendInFlight { onEditing(.saving(trimmed)) }
        }
        .alert("Delete this comment?", isPresented: $confirmingDelete) {
            Button("Delete", role: .destructive) { performDelete() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Removes the line from today's markdown. Git history keeps it.")
        }
    }

    private var trimmed: String { draft.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var sendInFlight: Bool { sending?.inFlight ?? false }

    private func close() {
        editing = false
        draft = ""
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
                .disabled(saving)
                .help("Delete comment")
                .accessibilityLabel("Delete comment")
            }
        }
    }

    private var editor: some View {
        VStack(alignment: .leading, spacing: 6) {
            CommentTextEditor(text: $draft, focus: $editorFocused, minHeight: 28)
            if index == nil && !submitting && !sendInFlight {
                Text("This comment changed in the file, so your edit can't be saved. Copy your text to keep it.")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 4) {
                Spacer()
                EditorialActionButton("Cancel") {
                    close()
                    if let keeper { keeper.store.discard(keeper.key) }
                }
                // ⌘↵ saves only while this editor has focus (see the composer).
                EditorialActionButton(
                    "Save", style: .primary,
                    keyboardShortcut: editorFocused ? AppShortcut.commit : nil
                ) { performSave() }
                    .disabled(
                        onEdit == nil || submitting || sendInFlight || saving || index == nil ||
                        trimmed.isEmpty ||
                        draft == comment.text
                    )
                    // A new button when the comment's place changes: ⌘↵ keeps
                    // running the action it was bound with, for the old place.
                    .id([index, comment.engineIndex])
            }
        }
        .preference(key: CommentDraftKey.self, value: draft != comment.text)
    }

    private func performSave() {
        // `onEdit` is called here, outside the Task, on purpose: built with
        // Xcode 26.3, an async handler given the index received 0 (#1084).
        let trimmed = trimmed
        guard !trimmed.isEmpty, !submitting, !sendInFlight, trimmed != comment.text,
              let index, let write = onEdit?(index, trimmed) else { return }
        submitting = true
        onEditing(.saving(trimmed))
        // Captured, so a write that lands after the card closed still clears
        // the kept draft.
        let keeper = keeper
        Task { @MainActor in
            // A failed write keeps the editor open with the text intact.
            let landed: Bool
            if let keeper {
                landed = await keeper.store.send(for: keeper.key, through: write)
            } else {
                landed = await write()
            }
            submitting = false
            guard landed else {
                // Cancel may have closed the editor meanwhile: told it is open
                // again, the list would keep its row for good.
                if editing { onEditing(.open) }
                return
            }
            close()
        }
    }

    private func performDelete() {
        // Called outside the Task on purpose, like `onEdit` in `performSave`.
        guard !submitting, let index, let write = onDelete?(index) else { return }
        submitting = true
        Task { @MainActor in
            _ = await write()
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
