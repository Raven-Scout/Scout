import AppKit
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
    /// A write from this panel is under way. The panel stays until it returns,
    /// so the card can say how it went.
    var isSaving = false
    /// A typed comment isn't saved (`BoardPanel.hasDraft`).
    var hasDraft = false
    /// The page's toast, which this panel covers.
    var notice: String?
    var onDraft: (Bool) -> Void = { _ in }
    /// The page's undo and redo. The panel is a window of its own, so ⌘Z
    /// would look for the page's changes here and find none.
    var onUndo: () -> Void = {}
    var onRedo: () -> Void = {}
    let onClose: () -> Void
    let onOp: @MainActor (WriteOp, Int?) async throws -> Void

    @State private var editingComment = false

    static let width: CGFloat = 680
    private static let maxContentHeight: CGFloat = 480

    /// Whether Esc closes the panel: not while a comment is being typed, not
    /// over one that was typed and left, and not during a write.
    static func escCloses(editing: Bool, hasDraft: Bool, isSaving: Bool) -> Bool {
        !editing && !hasDraft && !isSaving
    }

    private var escCloses: Bool {
        Self.escCloses(editing: editingComment, hasDraft: hasDraft, isSaving: isSaving)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                KindMarker(kind: item.column.kind, size: 14)
                Text(item.column.title)
                    .font(DS.font(.label, weight: .medium))
                    .foregroundStyle(DS.Ink.p2)
                Spacer(minLength: 0)
                if isSaving {
                    Text("Saving…")
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                }
                Button("Close", action: onClose)
                    .buttonStyle(.ds(.secondary, size: .small))
                    .keyboardShortcut(escCloses ? .cancelAction : nil)
                    .disabled(isSaving)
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
            .onPreferenceChange(CommentDraftKey.self) { onDraft($0) }
        }
        .padding(20)
        .frame(width: Self.width)
        .background(DS.Paper.base)
        // In a comment box the keys are the text's own.
        .background { PageUndoKeys(isOn: !editingComment && !isSaving, undo: onUndo, redo: onRedo) }
        .overlay(alignment: .top) {
            if let notice { ActionItemsToast(text: notice).padding(.top, 12) }
        }
        .interactiveDismissDisabled(!escCloses)
    }

    private func card(_ task: ActionTask) -> some View {
        TaskCardView(
            task: task, kind: item.column.kind, displayedDate: displayedDate, scoutDirectory: scoutDirectory,
            startsExpanded: true, collapses: false, fields: fields, onOp: onOp)
    }
}

/// ⌘Z and ⇧⌘Z in the panel's window, for the page's changes. A view that
/// reads the keys itself: with two hidden buttons bound to them, SwiftUI ran
/// either one for either key, so ⌘Z could redo.
private struct PageUndoKeys: NSViewRepresentable {
    let isOn: Bool
    let undo: () -> Void
    let redo: () -> Void

    final class KeyView: NSView {
        var isOn = false
        var undo: () -> Void = {}
        var redo: () -> Void = {}

        override func performKeyEquivalent(with event: NSEvent) -> Bool {
            guard isOn, event.type == .keyDown, event.charactersIgnoringModifiers?.lowercased() == "z" else {
                return super.performKeyEquivalent(with: event)
            }
            switch event.modifierFlags.intersection([.command, .shift, .option, .control]) {
            case .command:           undo()
            case [.command, .shift]: redo()
            default:                 return super.performKeyEquivalent(with: event)
            }
            return true
        }
    }

    func makeNSView(context: Context) -> KeyView { KeyView() }

    func updateNSView(_ view: KeyView, context: Context) {
        view.isOn = isOn
        view.undo = undo
        view.redo = redo
    }
}

/// The Action Items page's passing message, over the page or over the Board's
/// details panel.
struct ActionItemsToast: View {
    let text: String

    var body: some View {
        Text(text)
            .font(DS.font(.label))
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(RoundedRectangle(cornerRadius: 8).fill(.ultraThinMaterial))
            .shadow(radius: 4)
            .frame(maxWidth: 520)
    }
}
