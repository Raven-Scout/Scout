import SwiftUI

/// An item's details over the Board: the List's own opened card, so Done,
/// Snooze, comments and the rest are the same controls writing the same way.
/// A sheet, not a popover: a click outside a popover closes it, and would take
/// a half-typed comment with it.
struct BoardItemSheet: View {
    let item: OpenBoardItem
    let displayedDate: Date
    let scoutDirectory: URL
    let fields: ActionItemsDisplay.Fields
    let onClose: () -> Void
    let onOp: @MainActor (WriteOp, Int?) async throws -> Void

    @State private var editingComment = false

    static let width: CGFloat = 680
    private static let maxContentHeight: CGFloat = 480

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                KindMarker(kind: item.column.kind, size: 14)
                Text(item.column.title)
                    .font(DS.font(.label, weight: .medium))
                    .foregroundStyle(DS.Ink.p2)
                Spacer(minLength: 0)
                Button("Close", action: onClose)
                    .buttonStyle(.ds(.secondary, size: .small))
                    // Not while a comment is being typed: Esc would drop it.
                    .keyboardShortcut(editingComment ? nil : .cancelAction)
            }
            FittedScrollView(maxHeight: Self.maxContentHeight, estimate: 260) {
                VStack(alignment: .leading, spacing: 0) {
                    // Not keyed by the task's id, which a write can change:
                    // the draft in its comment box must survive that.
                    card(item.task)
                    ForEach(item.subtasks) { card($0) }
                }
            }
            .onPreferenceChange(CommentEditorFocusedKey.self) { editingComment = $0 }
        }
        .padding(20)
        .frame(width: Self.width)
        .background(DS.Paper.base)
    }

    private func card(_ task: ActionTask) -> some View {
        TaskCardView(
            task: task, kind: item.column.kind, displayedDate: displayedDate, scoutDirectory: scoutDirectory,
            startsExpanded: true, collapses: false, fields: fields, onOp: onOp)
    }
}
