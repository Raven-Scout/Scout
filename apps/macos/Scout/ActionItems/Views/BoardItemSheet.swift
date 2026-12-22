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
    /// That write is taking long (`BoardPanel.slowAfter`), so Close works again.
    var isSavingSlowly = false
    /// The item left the file; the panel only keeps a typed comment.
    var isGone = false
    /// A typed comment isn't saved (`BoardPanel.hasDraft`).
    var hasDraft = false
    /// The page's toast, which this panel covers.
    var notice: String?
    var onDraft: (Bool) -> Void = { _ in }
    /// Where the card keeps unsent comments, for tests to hold their own.
    var drafts: CommentDraftStore = .shared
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

    /// The line beside Close.
    static func status(isSaving: Bool, isSavingSlowly: Bool, isGone: Bool) -> String? {
        if isSavingSlowly { return "Still saving. You can close this; the save goes on." }
        if isSaving { return "Saving…" }
        if isGone { return "This item was finished or left the file. Copy your comment to keep it." }
        return nil
    }

    /// Whether ⌘Q is refused: only while quitting would lose a typed comment
    /// or cut a save short. A sheet refuses it always unless told otherwise.
    static func blocksQuit(hasDraft: Bool, isSaving: Bool, isSavingSlowly: Bool) -> Bool {
        hasDraft || (isSaving && !isSavingSlowly)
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
                if let status = Self.status(isSaving: isSaving, isSavingSlowly: isSavingSlowly, isGone: isGone) {
                    Text(status)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                }
                Button("Close", action: onClose)
                    .buttonStyle(.ds(.secondary, size: .small))
                    .keyboardShortcut(escCloses ? .cancelAction : nil)
                    .disabled(isSaving && !isSavingSlowly)
            }
            FittedScrollView(maxHeight: Self.maxContentHeight, estimate: 260) {
                VStack(alignment: .leading, spacing: 0) {
                    // Not keyed by the task's id, which a write can change:
                    // the draft in its comment box must survive that.
                    card(item.task)
                    ForEach(item.subtasks) { card($0) }
                }
            }
            .environment(\.actionItemsSaving, isSaving)
            .onPreferenceChange(CommentEditorFocusedKey.self) { editingComment = $0 }
            .onPreferenceChange(CommentDraftKey.self) { onDraft($0) }
        }
        .padding(20)
        .frame(width: Self.width)
        .background(DS.Paper.base)
        .background {
            PanelWindow(
                // In a comment box the keys are the text's own.
                bindsUndo: !editingComment && !isSaving, undo: onUndo, redo: onRedo,
                blocksQuit: Self.blocksQuit(hasDraft: hasDraft, isSaving: isSaving, isSavingSlowly: isSavingSlowly))
        }
        .overlay(alignment: .top) {
            if let notice { ActionItemsToast(text: notice).padding(.top, 12) }
        }
        .interactiveDismissDisabled(!escCloses)
    }

    private func card(_ task: ActionTask) -> some View {
        TaskCardView(
            task: task, kind: item.column.kind, displayedDate: displayedDate, scoutDirectory: scoutDirectory,
            startsExpanded: true, collapses: false, fields: fields,
            drafts: drafts, onOp: onOp)
    }
}

/// What the panel needs of its own window: ⌘Z and ⇧⌘Z for the page's changes,
/// and whether ⌘Q is refused. It reads the keys itself: with two hidden
/// buttons bound to them, SwiftUI ran either one for either key, so ⌘Z could
/// redo.
private struct PanelWindow: NSViewRepresentable {
    let bindsUndo: Bool
    let undo: () -> Void
    let redo: () -> Void
    let blocksQuit: Bool

    final class KeyView: NSView {
        var bindsUndo = false
        var undo: () -> Void = {}
        var redo: () -> Void = {}
        var blocksQuit = true {
            didSet { window?.preventsApplicationTerminationWhenModal = blocksQuit }
        }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            window?.preventsApplicationTerminationWhenModal = blocksQuit
        }

        override func performKeyEquivalent(with event: NSEvent) -> Bool {
            guard bindsUndo, event.type == .keyDown, event.charactersIgnoringModifiers?.lowercased() == "z" else {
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
        view.bindsUndo = bindsUndo
        view.blocksQuit = blocksQuit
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
