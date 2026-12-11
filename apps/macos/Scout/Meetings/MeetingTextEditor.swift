import AppKit
import SwiftUI

/// The meeting page's text area, in two styles: a Prep part's box (the prototype's `.secedit`: mono at the label
/// size on raised paper, inside the focus ring) and the Notes area (`.notesarea`: the serif reading size in a
/// raised field, at least `notesMinHeight` tall, ringed while it has the keys).
///
/// It grows with its text and never scrolls inside itself: the page scrolls. It keeps no text of its own that
/// could drift from the file's: each change goes to `onEdit` (the meeting file editor's `type`), and when that
/// does not take it the area shows `text` again, the text the editor last took. `text` replaces what is in the
/// area only when the two differ and nothing is being composed (marked text), so an input method and the
/// area's own Undo keep working while typing. The area has an undo stack of its own, apart from the window's,
/// which holds the vault's saves (as the Knowledge Base's source editor does).
struct MeetingTextEditor: View {
    enum Style { case part, notes }

    /// The prototype's `.notesarea { min-height: 96px }`: twelve steps of the 8 pt grid.
    static let notesMinHeight: CGFloat = 96

    let style: Style
    let text: String
    var placeholder: String?
    /// The area's accessibility identifier and spoken name.
    let identifier: String
    let label: String
    /// Takes the keys as soon as it is in the window: a part's box just opened.
    var focusOnAppear = false
    /// Each change typed, the area's whole text: whether it was taken.
    let onEdit: (String) -> Bool
    /// The area took the keys (true) or let them go (false).
    let onFocus: (Bool) -> Void
    /// Esc in the area.
    let onEscape: () -> Void

    @State private var focused = false

    var body: some View {
        MeetingTextView(text: text, font: font, lineSpacing: lineSpacing, identifier: identifier, label: label,
                        focusOnAppear: focusOnAppear, onEdit: onEdit,
                        onFocus: { has in
                            focused = has
                            onFocus(has)
                        },
                        onEscape: onEscape)
            .overlay(alignment: .topLeading) {
                if let placeholder, text.isEmpty {
                    Text(placeholder)
                        .dsReading(.headline, lineHeight: 1.55)
                        .foregroundStyle(DS.Ink.p3)
                        .allowsHitTesting(false)
                        .accessibilityHidden(true)
                }
            }
            .modifier(Chrome(style: style, focused: focused))
            // Nothing on the page around it reads the keys it is typed with (⌘↵, the list's keys).
            .preference(key: CommentEditorFocusedKey.self, value: focused)
    }

    private var font: NSFont {
        switch style {
        case .part: return KBLiveEditor.Coordinator.mono(DS.TextStyle.label.pointSize)
        case .notes: return KBLiveEditor.Coordinator.serif(DS.TextStyle.headline.pointSize)
        }
    }

    /// `.secedit`'s 1.6 over the mono face's own 1.32; `.notesarea`'s 1.55 over the serif's.
    private var lineSpacing: CGFloat {
        switch style {
        case .part: return DS.leading(pointSize: DS.scaled(DS.TextStyle.label.pointSize), lineHeight: 1.6,
                                      natural: 1.32)
        case .notes: return DS.serifLeading(.headline, lineHeight: 1.55)
        }
    }

    private struct Chrome: ViewModifier {
        let style: Style
        let focused: Bool

        func body(content: Content) -> some View {
            switch style {
            case .part:
                // `.secedit`: padding 10/12, radius 8, raised paper, the 2 pt ring for as long as it is open.
                content
                    .padding(.vertical, 10)
                    .padding(.horizontal, 12)
                    .background(DS.Paper.raised, in: RoundedRectangle(cornerRadius: 8)) // ds-guard: not a card - the open text box
                    .dsFocusRing(true, cornerRadius: 8, outset: 0)
            case .notes:
                // `.notesarea`: padding 12/14, radius 10, raised field; the ring 1 pt out while it has the keys.
                content
                    .frame(minHeight: MeetingTextEditor.notesMinHeight - 24, alignment: .topLeading)
                    .padding(.horizontal, 2)
                    .editorialCard(padding: 12, cornerRadius: 10)
                    .dsFocusRing(focused, cornerRadius: 10, outset: 1)
            }
        }
    }
}

/// An AppKit text view that is as tall as its text: no scroll view of its own.
private struct MeetingTextView: NSViewRepresentable {
    let text: String
    let font: NSFont
    let lineSpacing: CGFloat
    let identifier: String
    let label: String
    let focusOnAppear: Bool
    let onEdit: (String) -> Bool
    let onFocus: (Bool) -> Void
    let onEscape: () -> Void

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    func makeNSView(context: Context) -> GrowingTextView {
        let view = GrowingTextView(frame: .zero)
        view.delegate = context.coordinator
        view.isRichText = false
        view.importsGraphics = false
        view.allowsUndo = true
        view.drawsBackground = false
        view.isAutomaticQuoteSubstitutionEnabled = false
        view.isAutomaticDashSubstitutionEnabled = false
        view.isAutomaticTextReplacementEnabled = false
        view.isAutomaticSpellingCorrectionEnabled = false
        view.textContainerInset = .zero
        view.textContainer?.lineFragmentPadding = 0
        view.textContainer?.widthTracksTextView = true
        view.isVerticallyResizable = false
        view.isHorizontallyResizable = false
        view.setAccessibilityIdentifier(identifier)
        view.setAccessibilityLabel(label)
        view.focusOnAppear = focusOnAppear
        view.onFocus = onFocus
        context.coordinator.style(view, font: font, lineSpacing: lineSpacing)
        view.string = text
        return view
    }

    func updateNSView(_ view: GrowingTextView, context: Context) {
        context.coordinator.parent = self
        view.onFocus = onFocus
        context.coordinator.style(view, font: font, lineSpacing: lineSpacing)
        // Only a text from elsewhere (a reload, a change the editor did not take) replaces what is shown.
        if view.string != text, !view.hasMarkedText() {
            context.coordinator.replace(view, with: text)
        }
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView view: GrowingTextView, context: Context) -> CGSize? {
        let width = proposal.width.flatMap { $0.isFinite ? $0 : nil } ?? max(view.bounds.width, 320)
        return CGSize(width: width, height: view.height(forWidth: width))
    }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: MeetingTextView
        /// The area's own undo, apart from the window's, which holds the vault's undo steps.
        let textUndo = UndoManager()
        private var appliedFont: NSFont?
        private var appliedSpacing: CGFloat?
        private var appliedInk: NSColor?

        init(_ parent: MeetingTextView) { self.parent = parent }

        /// Font, leading and ink; applied on every update so Settings ▸ General ▸ Text size reaches an open area.
        func style(_ view: NSTextView, font: NSFont, lineSpacing: CGFloat) {
            let ink = NSColor(DS.Ink.p1)
            guard font != appliedFont || lineSpacing != appliedSpacing || ink != appliedInk else { return }
            appliedFont = font
            appliedSpacing = lineSpacing
            appliedInk = ink
            let paragraph = NSMutableParagraphStyle()
            paragraph.lineSpacing = lineSpacing
            view.font = font
            view.textColor = ink
            view.defaultParagraphStyle = paragraph
            view.typingAttributes = [.font: font, .foregroundColor: ink, .paragraphStyle: paragraph]
            if let storage = view.textStorage, storage.length > 0 {
                storage.addAttributes(view.typingAttributes, range: NSRange(location: 0, length: storage.length))
            }
            view.invalidateIntrinsicContentSize()
        }

        func replace(_ view: NSTextView, with text: String) {
            let selection = view.selectedRange()
            // Typing undo recorded against the old text would replay onto the new one.
            textUndo.removeAllActions()
            view.string = text
            let length = (text as NSString).length
            view.setSelectedRange(NSRange(location: min(selection.location, length), length: 0))
            view.invalidateIntrinsicContentSize()
        }

        func undoManager(for view: NSTextView) -> UndoManager? { textUndo }

        func textDidChange(_ notification: Notification) {
            guard let view = notification.object as? NSTextView else { return }
            view.invalidateIntrinsicContentSize()
            if !parent.onEdit(view.string), !view.hasMarkedText() {
                // Not taken: back to the text the editor has.
                replace(view, with: parent.text)
            }
        }

        func textView(_ textView: NSTextView, doCommandBy selector: Selector) -> Bool {
            guard selector == #selector(NSResponder.cancelOperation(_:)) else { return false }
            parent.onEscape()
            return true
        }
    }
}

/// A text view that reports when it takes and lets go of the keys, can take them as it appears, and measures
/// its height for a width.
private final class GrowingTextView: NSTextView {
    var focusOnAppear = false
    var onFocus: (Bool) -> Void = { _ in }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        guard focusOnAppear, window != nil else { return }
        focusOnAppear = false
        // A turn later: the view is placed by then.
        DispatchQueue.main.async { [weak self] in
            guard let self, let window = self.window else { return }
            window.makeFirstResponder(self)
            self.setSelectedRange(NSRange(location: (self.string as NSString).length, length: 0))
        }
    }

    override func viewWillMove(toWindow newWindow: NSWindow?) {
        // Taken out of the window with the keys (a box that closed): it lets go of them without being asked.
        if newWindow == nil, let window, window.firstResponder === self { report(false) }
        super.viewWillMove(toWindow: newWindow)
    }

    override func becomeFirstResponder() -> Bool {
        let became = super.becomeFirstResponder()
        if became { report(true) }
        return became
    }

    override func resignFirstResponder() -> Bool {
        let resigned = super.resignFirstResponder()
        if resigned { report(false) }
        return resigned
    }

    /// After the responder change: SwiftUI state is not written while AppKit is mid-change.
    private func report(_ focused: Bool) {
        let onFocus = onFocus
        DispatchQueue.main.async { onFocus(focused) }
    }

    /// The text's height laid out `width` wide; one line when empty.
    func height(forWidth width: CGFloat) -> CGFloat {
        guard let container = textContainer, let layout = layoutManager else { return 0 }
        let lineHeight = layout.defaultLineHeight(for: font ?? .systemFont(ofSize: 13))
            + ((defaultParagraphStyle?.lineSpacing) ?? 0)
        // Measured at no width (a column's minimum), it asks for one line, not one glyph per line.
        guard width >= 1 else { return ceil(lineHeight) }
        if abs(container.size.width - width) > 0.5 {
            container.size = NSSize(width: width, height: CGFloat.greatestFiniteMagnitude)
        }
        layout.ensureLayout(for: container)
        let used = layout.usedRect(for: container).height
        return ceil(max(used, lineHeight))
    }

    override var intrinsicContentSize: NSSize {
        NSSize(width: NSView.noIntrinsicMetric, height: height(forWidth: bounds.width))
    }
}
