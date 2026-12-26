import AppKit
import SwiftUI

/// The meeting page's text area, in two styles: a Prep part's box (the prototype's `.secedit`: mono at the label
/// size on raised paper, inside the focus ring) and the Notes area (`.notesarea`: the serif reading size in a
/// raised field, at least `notesMinHeight` tall, ringed while it has the keys).
///
/// It grows with its text and never scrolls inside itself: the page scrolls. It keeps no text of its own that
/// could drift from the file's: each change goes to `onEdit` (the meeting file editor's `type`), and when that
/// does not take it the area shows the editor's body as it is then (`current`). Nothing is sent while an input
/// method is composing (marked text): the committed text goes when the composition ends. `text` replaces what
/// is in the area only while no edit is open in it and nothing is being composed (`Coordinator.show`), so
/// typed text, an input method and the area's own Undo are never overtaken by an update. The area has an undo stack of its own, apart from the window's, which
/// holds the vault's undo steps (as the Knowledge Base's source editor does).
///
/// A Prep part's box is checked as code is (no spelling, no smart quotes or dashes); the Notes are prose and
/// keep the spelling check. Tab types a tab in both.
struct MeetingTextEditor: View {
    enum Style { case part, notes }

    /// The prototype's `.notesarea { min-height: 96px }`, its padding included. The design system has no
    /// spacing scale to take a multiple of, so it is the prototype's number.
    static let notesMinHeight: CGFloat = 96

    /// `.notesarea`'s padding.
    static let notesPadding: CGFloat = 12

    let style: Style
    let text: String
    /// The editor's body for this area as of its last parse (on load, and each time an edit ends or is refused;
    /// not per key): shown again after a change it did not take.
    let current: () -> String
    /// Whether the area's edit is open in the editor now, asked when an update arrives: while it is, no update
    /// replaces the text. A part's box is in the window only while its edit is open, so it need not say.
    var editing: () -> Bool = { true }
    var placeholder: String?
    /// The area's accessibility identifier and spoken name.
    let identifier: String
    let label: String
    /// Takes the keys as soon as it is in the window: a part's box just opened.
    var focusOnAppear = false
    /// Changed to give the area the keys (Return on the page's cursor).
    var focusRequest = 0
    /// The page's text areas: where a click ends an edit, and the one with the keys.
    var areas: MeetingTextAreas?
    /// Each change typed, the area's whole text: whether it was taken.
    let onEdit: (String) -> Bool
    /// The area took the keys (true) or let them go (false).
    let onFocus: (Bool) -> Void
    /// Esc in the area.
    let onEscape: () -> Void
    /// A click elsewhere in the window while the area has the keys: not in it, nor near it.
    var onClickAway: () -> Void = {}

    @State private var focused = false

    var body: some View {
        MeetingTextView(text: text, current: current, editing: editing, font: font, lineSpacing: lineSpacing,
                        spellChecks: style == .notes, identifier: identifier, label: label,
                        focusOnAppear: focusOnAppear, focusRequest: focusRequest, areas: areas, onEdit: onEdit,
                        onFocus: { has in
                            focused = has
                            onFocus(has)
                        },
                        onEscape: onEscape, onClickAway: onClickAway)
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
        case .part: return Self.mono(DS.TextStyle.label.pointSize)
        case .notes: return Self.serif(DS.TextStyle.headline.pointSize)
        }
    }

    /// The brand faces at the reader's text size, else the system's nearest (as the Knowledge Base's live
    /// editor drew them before it went).
    static func serif(_ size: CGFloat) -> NSFont {
        let size = DS.scaled(size)
        if DS.BrandFont.available, let font = NSFont(name: DS.BrandFont.newsreader(.regular), size: size) { return font }
        return NSFont(name: "New York", size: size) ?? NSFont.systemFont(ofSize: size)
    }

    static func mono(_ size: CGFloat) -> NSFont {
        let size = DS.scaled(size)
        if DS.BrandFont.available, let font = NSFont(name: DS.BrandFont.jetBrainsMono(.regular), size: size) { return font }
        return NSFont.monospacedSystemFont(ofSize: size, weight: .regular)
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
                    .frame(minHeight: MeetingTextEditor.notesMinHeight - 2 * MeetingTextEditor.notesPadding,
                           alignment: .topLeading)
                    .padding(.horizontal, 2)
                    .editorialCard(padding: MeetingTextEditor.notesPadding, cornerRadius: 10)
                    .dsFocusRing(focused, cornerRadius: 10, outset: 1)
            }
        }
    }
}

#if DEBUG
extension MeetingTextEditor {
    /// Delivers an update carrying `text` to the meeting text area `view`, as SwiftUI does when it draws the
    /// area again: tests force one drawn before the latest keys, which SwiftUI sends on its own time. False
    /// when `view` is no meeting text area.
    @MainActor
    static func deliverUpdateForTests(_ text: String, to view: NSTextView) -> Bool {
        guard let update = (view as? GrowingTextView)?.updateForTests else { return false }
        update(text)
        return true
    }
}
#endif

/// An AppKit text view that is as tall as its text: no scroll view of its own.
private struct MeetingTextView: NSViewRepresentable {
    let text: String
    let current: () -> String
    let editing: () -> Bool
    let font: NSFont
    let lineSpacing: CGFloat
    let spellChecks: Bool
    let identifier: String
    let label: String
    let focusOnAppear: Bool
    let focusRequest: Int
    let areas: MeetingTextAreas?
    let onEdit: (String) -> Bool
    let onFocus: (Bool) -> Void
    let onEscape: () -> Void
    let onClickAway: () -> Void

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
        view.smartInsertDeleteEnabled = false
        view.isContinuousSpellCheckingEnabled = spellChecks
        view.isGrammarCheckingEnabled = false
        view.textContainerInset = .zero
        view.textContainer?.lineFragmentPadding = 0
        view.textContainer?.widthTracksTextView = true
        view.isVerticallyResizable = false
        view.isHorizontallyResizable = false
        view.setAccessibilityIdentifier(identifier)
        view.setAccessibilityLabel(label)
        view.focusOnAppear = focusOnAppear
        view.onFocus = onFocus
        view.onClickAway = onClickAway
        view.areas = areas
        context.coordinator.style(view, font: font, lineSpacing: lineSpacing)
        context.coordinator.focusRequest = focusRequest
        view.string = text
        #if DEBUG
        view.updateForTests = { [weak view, coordinator = context.coordinator] text in
            if let view { coordinator.show(text, in: view) }
        }
        #endif
        return view
    }

    func updateNSView(_ view: GrowingTextView, context: Context) {
        context.coordinator.parent = self
        view.onFocus = onFocus
        view.onClickAway = onClickAway
        view.areas = areas
        context.coordinator.style(view, font: font, lineSpacing: lineSpacing)
        if context.coordinator.focusRequest != focusRequest {
            context.coordinator.focusRequest = focusRequest
            DispatchQueue.main.async { [weak view] in
                guard let view, let window = view.window else { return }
                window.makeFirstResponder(view)
            }
        }
        context.coordinator.show(text, in: view)
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView view: GrowingTextView, context: Context) -> CGSize? {
        let width = proposal.width.flatMap { $0.isFinite ? $0 : nil } ?? max(view.bounds.width, 320)
        return CGSize(width: width, height: view.height(forWidth: width))
    }

    @MainActor
    final class Coordinator: NSObject, NSTextViewDelegate {
        var parent: MeetingTextView
        var focusRequest = 0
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
            (view as? GrowingTextView)?.baseFont = font
            view.textColor = ink
            view.defaultParagraphStyle = paragraph
            view.typingAttributes = [.font: font, .foregroundColor: ink, .paragraphStyle: paragraph]
            if let storage = view.textStorage, storage.length > 0 {
                storage.addAttributes(view.typingAttributes, range: NSRange(location: 0, length: storage.length))
            }
            view.invalidateIntrinsicContentSize()
        }

        /// An update from SwiftUI carrying `text`. It replaces what the area shows only while no edit is open
        /// in it, and only with the editor's text as it is then (`current`, parsed fresh once no edit is open):
        /// a reload, a run's write read from disk, the text an Undo put back.
        ///
        /// While the area's edit is open the view owns its text and no update replaces it. SwiftUI can deliver
        /// an update drawn before the latest keys, and nothing it carries tells it from a newer one: not its
        /// `text` against `current()`, which is the body as it was when the edit opened (the file is parsed
        /// again only when the edit ends), so an update carrying the opening text looked current, was put back
        /// over what had been typed since, and the next key sent that on to be saved. Whether the edit is open
        /// is asked of the editor now (`editing`), not read from the update, which may be as old as its text.
        ///
        /// Nothing needs to come through here during an edit: the first fill is `makeNSView`'s, a change the
        /// editor did not take is put back by `textDidChange`, and a reload or a write from disk closes the
        /// edit before the text changes. Having the keys does not decide it: the Notes can hold them with no
        /// edit open (after Reload, or while the file is changed on disk), and must then show a reload.
        func show(_ text: String, in view: NSTextView) {
            guard view.string != text, !view.hasMarkedText(), !parent.editing(), text == parent.current()
            else { return }
            replace(view, with: text)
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
            // A composition still open is not text yet: what it commits comes with the change that ends it.
            guard !view.hasMarkedText() else { return }
            if !parent.onEdit(view.string) {
                // Not taken: back to what the editor has now, not to a `text` drawn before the change.
                replace(view, with: parent.current())
            }
        }

        func textView(_ textView: NSTextView, doCommandBy selector: Selector) -> Bool {
            guard selector == #selector(NSResponder.cancelOperation(_:)) else { return false }
            parent.onEscape()
            return true
        }
    }
}

/// A meeting page's text areas, owned by the page: the page's content (`pages`, the views `meetingClickArea`
/// puts behind it), where a click ends an edit, and the area that has the keys, whose composition the page
/// commits before it ends an edit.
@MainActor
final class MeetingTextAreas {
    /// Every view `meetingClickArea` made, held strongly: SwiftUI may make more than one (the last one made or
    /// updated is not always the one in the window), and a weak hold lost the live one. The one in the event's
    /// window is used; the ones in no window are dropped then, so the list stays as long as SwiftUI's copies.
    fileprivate var pages: [NSView] = []
    fileprivate weak var keyed: GrowingTextView?

    /// Commits what an input method is composing in the area with the keys, as typed text (it reaches the
    /// editor as any change does), so an edit that ends now keeps it.
    func commitComposition() { keyed?.commitComposition() }

    /// Whether the area with `identifier` has the keys.
    func hasKeys(_ identifier: String) -> Bool {
        guard let keyed, keyed.window?.firstResponder === keyed else { return false }
        return keyed.accessibilityIdentifier() == identifier
    }

    fileprivate func add(_ page: NSView) {
        if !pages.contains(where: { $0 === page }) { pages.append(page) }
    }

    /// The page's content in `window`'s coordinates, when it is in that window.
    fileprivate func pageFrame(in window: NSWindow) -> NSRect? {
        pages.removeAll { $0.window == nil }
        guard let page = pages.last(where: { $0.window === window }) else { return nil }
        return page.convert(page.bounds, to: nil)
    }
}

extension View {
    /// Marks this view as the meeting page's content for `areas`: a click that lands in it ends an open edit.
    func meetingClickArea(_ areas: MeetingTextAreas) -> some View {
        background { MeetingClickArea(areas: areas) }
    }
}

/// The AppKit view behind the meeting page's content: its frame in the window is where a click ends an edit,
/// in whichever hosting view the page sits (a split view's column has its own).
private struct MeetingClickArea: NSViewRepresentable {
    let areas: MeetingTextAreas

    func makeNSView(context: Context) -> NSView {
        let view = Marker()
        areas.add(view)
        return view
    }

    func updateNSView(_ view: NSView, context: Context) { areas.add(view) }

    private final class Marker: NSView {
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func isAccessibilityElement() -> Bool { false }
    }
}

/// A text view that reports when it takes and lets go of the keys, can take them as it appears, and measures
/// its height for a width.
private final class GrowingTextView: NSTextView {
    var focusOnAppear = false
    var onFocus: (Bool) -> Void = { _ in }
    var onClickAway: () -> Void = {}
    weak var areas: MeetingTextAreas?
    #if DEBUG
    /// An update from SwiftUI carrying `text`, as `updateNSView` handles one.
    var updateForTests: ((String) -> Void)?
    #endif
    /// The area's font, set with its style: the height of an empty area.
    var baseFont: NSFont?
    // Unsafe only so `deinit` can let go of it; every other use is on the main actor.
    nonisolated(unsafe) private var clickMonitor: Any?

    deinit { if let clickMonitor { NSEvent.removeMonitor(clickMonitor) } }

    /// Read as text by VoiceOver even when SwiftUI hosts it in a container that says otherwise.
    override func isAccessibilityEnabled() -> Bool { true }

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
        if newWindow == nil { watchClicks(false) }
        super.viewWillMove(toWindow: newWindow)
    }

    override func becomeFirstResponder() -> Bool {
        let became = super.becomeFirstResponder()
        if became {
            report(true)
            watchClicks(true)
            areas?.keyed = self
        }
        return became
    }

    override func resignFirstResponder() -> Bool {
        let resigned = super.resignFirstResponder()
        if resigned {
            report(false)
            watchClicks(false)
        }
        return resigned
    }

    /// Ends an input method's composition as typed text: the change goes to the editor as any typing does.
    func commitComposition() {
        guard hasMarkedText() else { return }
        unmarkText()
        inputContext?.discardMarkedText()
        didChangeText()
    }

    /// While the area has the keys: a mouse-down on the meeting page's own content, outside the area and its
    /// padding, is a click away (seen before any view gets it, so one on a view that keeps no keys counts too).
    /// Not one on a scroller, the title bar or toolbar, the sidebar or another window: the edit stays open with
    /// its keys. The event goes on as it was.
    private func watchClicks(_ on: Bool) {
        if let clickMonitor { NSEvent.removeMonitor(clickMonitor) }
        clickMonitor = nil
        guard on else { return }
        clickMonitor = NSEvent.addLocalMonitorForEvents(matching: .leftMouseDown) { [weak self] event in
            guard let self, self.isClickAway(event) else { return event }
            // What an input method composes is kept: the edit is about to end.
            self.commitComposition()
            let away = self.onClickAway
            DispatchQueue.main.async { away() }
            return event
        }
    }

    private func isClickAway(_ event: NSEvent) -> Bool {
        guard let window, event.window === window, window.firstResponder === self,
              let page = areas?.pageFrame(in: window) else { return false }
        // The box's padding (12) and ring are the box's too.
        if bounds.insetBy(dx: -16, dy: -14).contains(convert(event.locationInWindow, from: nil)) { return false }
        guard page.contains(event.locationInWindow),
              let frame = window.contentView?.superview ?? window.contentView,
              let hit = frame.hitTest(event.locationInWindow) else { return false }
        var view: NSView? = hit
        while let current = view {
            if current is NSScroller || current === self { return false }
            // A thin overlay scroller is not hit while it is hidden, but its strip is still the scroller's.
            if let scroll = current as? NSScrollView,
               [scroll.verticalScroller, scroll.horizontalScroller].contains(where: { bar in
                   guard let bar, !bar.isHidden else { return false }
                   return bar.convert(bar.bounds, to: nil).contains(event.locationInWindow)
               }) { return false }
            view = current.superview
        }
        return true
    }

    /// After the responder change: SwiftUI state is not written while AppKit is mid-change.
    private func report(_ focused: Bool) {
        let onFocus = onFocus
        DispatchQueue.main.async { onFocus(focused) }
    }

    /// The text's height laid out `width` wide; one line when empty.
    func height(forWidth width: CGFloat) -> CGFloat {
        guard let container = textContainer, let layout = layoutManager else { return 0 }
        guard let face = baseFont ?? font else { return 0 }
        let lineHeight = layout.defaultLineHeight(for: face)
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
