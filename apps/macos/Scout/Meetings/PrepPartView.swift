import AppKit
import SwiftUI

/// One Prep part on the meeting page (the prototype's `.kbsec` under its `.kbl.h3` heading): read, its body
/// drawn as Markdown with a quiet wash under the pointer; edited, its body in a text box (`.secedit`) under the
/// same heading. A read-only file opens no box.
///
/// Four ways open the box: a double-click anywhere on the part but its pencil, seen by an AppKit event monitor
/// before any view gets the click (`DoubleClickWatcher`), so the selectable Markdown under the pointer cannot
/// take it; the pencil button that shows in the heading row under the pointer and while the part is the page's
/// keyboard cursor; Return on that cursor (the page's keys); and the accessibility action "Edit" on the part's
/// element.
struct PrepPartView: View {
    let heading: String?
    let pieces: [MeetingPage.Piece]
    /// Where the part is in `file.prep`: its element's identifier (which carries "Edit") and its pencil's.
    let index: Int
    /// False for a read-only file: no wash, no double-click, no pencil.
    let editable: Bool
    /// The box is open on this part.
    let editing: Bool
    /// The page's keyboard cursor is on this part: it rings, shows its pencil, and is scrolled into view.
    let isCurrent: Bool
    /// Changed to give the open box the keys again (Return or the pencil on a part whose box lost them).
    let focusRequest: Int
    /// The page's text areas.
    let areas: MeetingTextAreas
    /// Bumped each time an arrow key moves the page's cursor: the part scrolls into view when it is current.
    let keyMove: Int
    /// The box's text, as the meeting file editor last took it.
    let boxText: String
    /// The part's body as the editor has it now, for a box that must show it again.
    let current: () -> String
    let onBeginEdit: () -> Void
    /// Each change typed: whether the editor took it.
    let onEdit: (String) -> Bool
    /// The box let go of the keys (`byEscape` when Esc did it, so the page takes them), or a click landed
    /// elsewhere on the page (`clickedAway`).
    let onEndEdit: (_ reason: MeetingPage.EndReason) -> Void
    /// The box took the keys (true) or let them go (false).
    let onFocus: (Bool) -> Void

    @State private var hovered = false
    @Environment(\.dsFocusContainerShowsCursor) private var showsCursor

    var body: some View {
        parts
            .background { MeetingScrollTarget(isCurrent: isCurrent, keyMove: keyMove) }
            // A part that opens drops the wash and the pencil it had under the pointer.
            .onChange(of: editing) { _, now in if now { hovered = false } }
    }

    @ViewBuilder
    private var parts: some View {
        if editing {
            VStack(alignment: .leading, spacing: 6) {
                if let heading {
                    PageSectionLabel(heading, wraps: true)
                }
                MeetingTextEditor(style: .part, text: boxText, current: current, identifier: MeetingPage.partEditorID,
                                  label: heading.map { "\($0), editing" } ?? "Prep, editing",
                                  focusOnAppear: true, focusRequest: focusRequest, areas: areas, onEdit: onEdit,
                                  onFocus: { has in
                                      onFocus(has)
                                      if !has { onEndEdit(.keysLeft) }
                                  },
                                  onEscape: { onEndEdit(.escape) },
                                  onClickAway: { onEndEdit(.clickedAway) })
                    // `.kbsec.editing { margin: 0 -8px }`: the box reaches 8 past the text on each side.
                    .padding(.horizontal, -8)
            }
        } else if editable {
            VStack(alignment: .leading, spacing: 6) {
                if let heading {
                    PageSectionLabel(heading, wraps: true)
                        // The part's element for VoiceOver: its heading, which offers "Edit".
                        .accessibilityIdentifier(MeetingPage.partIdentifier(index))
                        .accessibilityAction(named: "Edit", onBeginEdit)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        // Over the row, so showing it moves nothing.
                        .overlay(alignment: .trailing) { pencil }
                    read
                } else {
                    // No heading: the body's group offers "Edit"; its links stay elements of their own.
                    read
                        .accessibilityElement(children: .contain)
                        .accessibilityIdentifier(MeetingPage.partIdentifier(index))
                        .accessibilityAction(named: "Edit", onBeginEdit)
                        .overlay(alignment: .topTrailing) { pencil }
                }
            }
            .contentShape(Rectangle())
            .onHover { hovered = $0 }
            .background { DoubleClickWatcher(perform: onBeginEdit) }
            .help("Double-click to edit this section")
        } else {
            VStack(alignment: .leading, spacing: 6) {
                if let heading {
                    PageSectionLabel(heading, wraps: true)
                }
                read
            }
        }
    }

    /// The pencil, under the pointer and on the keyboard cursor (not drawn otherwise, so not a Tab stop then).
    @ViewBuilder
    private var pencil: some View {
        if hovered || (isCurrent && showsCursor) {
            Button(action: onBeginEdit) {
                Image(systemName: "pencil")
                    .font(DS.font(.caption, weight: .semibold))
            }
            .buttonStyle(.ds(.secondary, size: .small))
            .help("Edit this section")
            .accessibilityLabel("Edit")
            .accessibilityIdentifier(MeetingPage.partEditButtonID(index))
            // A double-click on it is the button's, not the part's watcher's.
            .background { DoubleClickQuietZone() }
        }
    }

    @ViewBuilder
    private var read: some View {
        let content = Group {
            if pieces.isEmpty {
                MeetingPlaceholder(editable ? "Nothing here yet. Double-click to write." : "Nothing here yet.")
            } else {
                MeetingPiecesView(pieces: pieces)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        if editable {
            content
                // `.kbsec { padding: 2px 8px; margin: 0 -8px; border-radius: 8px }`, sunk under the pointer.
                .padding(.vertical, 2)
                .padding(.horizontal, 8)
                .background(hovered ? DS.Paper.sunk : .clear, in: RoundedRectangle(cornerRadius: 8))
                .dsCursorRing(isCurrent, cornerRadius: 8, outset: 0)
                .padding(.horizontal, -8)
        } else {
            content
        }
    }
}

/// A control inside a part (its pencil): a double-click on it is not the part's.
struct DoubleClickQuietZone: NSViewRepresentable {
    func makeNSView(context: Context) -> QuietView { QuietView() }
    func updateNSView(_ view: QuietView, context: Context) {}

    final class QuietView: NSView {
        static let all = NSHashTable<QuietView>.weakObjects()
        override init(frame: NSRect) {
            super.init(frame: frame)
            Self.all.add(self)
        }
        required init?(coder: NSCoder) { nil }
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func isAccessibilityElement() -> Bool { false }

        /// A quiet zone in `window` holds `point` (window coordinates).
        static func covers(_ point: NSPoint, in window: NSWindow) -> Bool {
            all.allObjects.contains { $0.window === window && $0.bounds.contains($0.convert(point, from: nil)) }
        }
    }
}

/// Scrolls its stop into view when the page's keyboard cursor moves onto it by a key (`keyMove` changed and
/// the stop is current). A pointer that gives a stop the cursor (a click into the Notes) scrolls nothing.
struct MeetingScrollTarget: NSViewRepresentable {
    let isCurrent: Bool
    /// Bumped by the page each time an arrow key moves the cursor.
    let keyMove: Int

    func makeNSView(context: Context) -> NSView { Target() }
    func updateNSView(_ view: NSView, context: Context) {
        let moved = context.coordinator.keyMove != keyMove
        context.coordinator.keyMove = keyMove
        guard isCurrent, moved else { return }
        DispatchQueue.main.async { [weak view] in
            guard let view else { return }
            view.scrollToVisible(view.bounds.insetBy(dx: 0, dy: -24))
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator(keyMove: keyMove) }
    final class Coordinator {
        var keyMove: Int
        init(keyMove: Int) { self.keyMove = keyMove }
    }

    private final class Target: NSView {
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func isAccessibilityElement() -> Bool { false }
    }
}

/// Calls `perform` on a double-click inside the view it backs. It watches the app's mouse-downs through a local
/// event monitor, which sees each one before the window hands it to a view, so no view inside (selectable text
/// that takes a double-click to select a word) can keep it from the part. The click goes on to that view.
private struct DoubleClickWatcher: NSViewRepresentable {
    let perform: () -> Void

    func makeNSView(context: Context) -> WatchingView { WatchingView(perform: perform) }
    func updateNSView(_ view: WatchingView, context: Context) { view.perform = perform }

    final class WatchingView: NSView {
        var perform: () -> Void
        // Unsafe only so `deinit` can let go of it; every other use is on the main actor.
        nonisolated(unsafe) private var monitor: Any?

        init(perform: @escaping () -> Void) {
            self.perform = perform
            super.init(frame: .zero)
        }

        required init?(coder: NSCoder) { nil }

        deinit { if let monitor { NSEvent.removeMonitor(monitor) } }

        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func isAccessibilityElement() -> Bool { false }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if let monitor { NSEvent.removeMonitor(monitor) }
            monitor = nil
            guard window != nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: .leftMouseDown) { [weak self] event in
                guard let self, event.clickCount == 2, event.window === self.window, !self.isHiddenOrHasHiddenAncestor
                else { return event }
                // Only where the part is on screen: not under the page's header, not scrolled away.
                let point = self.convert(event.locationInWindow, from: nil)
                if self.bounds.contains(point), self.visibleRect.contains(point),
                   let window = self.window, !DoubleClickQuietZone.QuietView.covers(event.locationInWindow, in: window) {
                    let perform = self.perform
                    DispatchQueue.main.async { perform() }
                }
                return event
            }
        }
    }
}

/// A body as the meeting page draws it (`MeetingPage.pieces`): Markdown at the page's reading size, and each
/// whole-line HTML comment as a quiet hint.
struct MeetingPiecesView: View {
    let pieces: [MeetingPage.Piece]

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(pieces.enumerated()), id: \.offset) { _, piece in
                switch piece {
                case .blocks(let blocks):
                    // The prototype's `.kbl`: 15/1.55, the page's reading size.
                    MarkdownBodyView(blocks: blocks, reading: .page)
                case .hint(let text):
                    MeetingPlaceholder(text)
                }
            }
        }
    }
}

/// The prototype's `.kbl .ph`: italic, the quietest ink, at the reading size.
struct MeetingPlaceholder: View {
    let text: String

    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .dsReading(.headline, lineHeight: 1.55)
            .italic()
            .foregroundStyle(DS.Ink.p3)
            .fixedSize(horizontal: false, vertical: true)
    }
}
