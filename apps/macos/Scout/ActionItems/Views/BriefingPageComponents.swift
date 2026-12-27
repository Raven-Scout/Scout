import AppKit
import SwiftUI

// The pieces the Daily Briefing's pages share (the action item page, the note page): the header, the two
// columns, the section labels, the facts and the link rows, each after the prototype's element of the same
// role.

/// A page's header (the prototype's `.mh`): a dot, the title in the display serif and a line of meta chips
/// under it, with a rule below. It stays put above the columns. `ringed`: the page holds the keys and Tab
/// brought them there (`BriefingPageRing`), so the header is where its cursor ring goes.
struct BriefingPageHeader<Title: View, Meta: View>: View {
    let dot: Color
    let ringed: Bool
    let title: Title
    let meta: Meta

    init(dot: Color, ringed: Bool, @ViewBuilder title: () -> Title, @ViewBuilder meta: () -> Meta) {
        self.dot = dot
        self.ringed = ringed
        self.title = title()
        self.meta = meta()
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top, spacing: 14) {
                Circle()
                    .fill(dot)
                    .frame(width: 10, height: 10)
                    .padding(.top, 14)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 8) {
                    title
                        .dsFont(.display, .serif, weight: .medium)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: 900, alignment: .leading)
                        .accessibilityAddTraits(.isHeader)
                    meta
                }
            }
            .padding(.horizontal, 40)
            .padding(.top, 24)
            .padding(.bottom, 16)
            .frame(maxWidth: .infinity, alignment: .leading)
            .dsCursorRing(ringed, cornerRadius: 10, outset: -4)
            EditorialRule()
        }
    }
}

/// When a page's header shows the cursor ring. The prototype draws none on the page, and a page takes the
/// keys itself whenever it opens or is clicked, so a ring there was a frame around the header all the time.
/// The ring stays for keyboard navigation: it shows when Tab (or Shift-Tab) moved the keys onto the page,
/// so a Tab stop is never silent, and goes once the keys leave.
enum BriefingPageRing {
    static let tabKeyCode: UInt16 = 48

    /// Whether the keys arriving now came by Tab: the event being handled is a Tab key-down.
    nonisolated static func arrivedByTab(isKeyDown: Bool, keyCode: UInt16?) -> Bool {
        isKeyDown && keyCode == tabKeyCode
    }

    @MainActor static func arrivedByTab(_ event: NSEvent?) -> Bool {
        // `keyCode` raises on any event that is not a key event: read it only for a key-down.
        guard let event, event.type == .keyDown else { return false }
        return arrivedByTab(isKeyDown: true, keyCode: event.keyCode)
    }
}

extension View {
    /// Keeps `byTab` true while the page holds the keys that Tab brought it (`BriefingPageRing`).
    func briefingPageTracksTab(_ focused: Bool, byTab: Binding<Bool>) -> some View {
        onChange(of: focused) { _, focused in
            byTab.wrappedValue = focused && BriefingPageRing.arrivedByTab(NSApp.currentEvent)
        }
    }
}

/// A page's two columns (the prototype's `.dgrid`): the main column (`.dcol`, at most 720 wide) and the side
/// column (`.drail`, `sideWidth` 270 as the prototype's CSS has it, not the list's wider rail) right after it. The side column stays put while the main column scrolls, as the
/// prototype's `position: sticky; top: 0` keeps it; it scrolls on its own only when it is taller than the
/// page. The prototype has no breakpoint for the grid: the side column keeps its width and the main column
/// gives way, down to the narrowest window.
///
/// `mainScrolls` false: the main column fills the height and scrolls inside itself (the note page's reader).
/// Use it in a `BriefingPageFrame` with `scrollsContent: false`.
///
/// `pinned`: drawn at the top of the main column, above its scrolling content, so it stays in view however far
/// the column is scrolled (the meeting page's changed-on-disk banner). It sets its own top inset when it draws
/// something, and takes no room when it draws nothing.
struct BriefingPageColumns<Main: View, Side: View>: View {
    var mainScrolls = true
    var pinned: AnyView?
    let main: Main
    let side: Side

    init(mainScrolls: Bool = true, @ViewBuilder main: () -> Main, @ViewBuilder side: () -> Side) {
        self.mainScrolls = mainScrolls
        self.main = main()
        self.side = side()
    }

    init(@ViewBuilder pinned: () -> some View, @ViewBuilder main: () -> Main, @ViewBuilder side: () -> Side) {
        self.pinned = AnyView(pinned())
        self.main = main()
        self.side = side()
    }

    static var mainMaxWidth: CGFloat { 720 }
    /// The prototype's `.dcol { gap: 20px }`: between the blocks of a page's main column.
    static var mainSpacing: CGFloat { 20 }
    static var gap: CGFloat { 36 }
    /// The prototype's `.drail { width: 270px }`. Its own constant: the list's rail
    /// (`BriefingLayout.railWidth`) is wider, and at the minimum window the main column would be left under
    /// 400.
    static var sideWidth: CGFloat { 270 }
    static var sidePadding: CGFloat { 40 }

    /// The main column's width on a page `pageWidth` wide.
    static func mainWidth(pageWidth: CGFloat) -> CGFloat {
        min(mainMaxWidth, max(0, pageWidth - 2 * sidePadding - gap - sideWidth))
    }

    var body: some View {
        HStack(alignment: .top, spacing: Self.gap) {
            mainArea
                .frame(maxWidth: Self.mainMaxWidth, maxHeight: .infinity, alignment: .topLeading)
            ThinScrollView {
                side
                    .frame(maxWidth: .infinity, alignment: .topLeading)
                    .padding(.top, 22)
                    .padding(.bottom, 28)
            }
            .frame(width: Self.sideWidth)
            .frame(maxHeight: .infinity, alignment: .top)
        }
        // As wide as the two columns can use, at the left: the main column takes every point the side column
        // leaves (a Spacer here would split the slack with it).
        .frame(maxWidth: Self.mainMaxWidth + Self.gap + Self.sideWidth, alignment: .topLeading)
        .padding(.horizontal, Self.sidePadding)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    @ViewBuilder
    private var mainArea: some View {
        if mainScrolls, let pinned {
            // `pinned` brings its own top inset when it shows something; empty, it takes no room.
            VStack(alignment: .leading, spacing: 0) {
                pinned
                ThinScrollView {
                    main
                        .frame(maxWidth: .infinity, alignment: .topLeading)
                        .padding(.top, 22)
                        .padding(.bottom, 28)
                }
            }
        } else if mainScrolls {
            ThinScrollView {
                main
                    .frame(maxWidth: .infinity, alignment: .topLeading)
                    .padding(.top, 22)
                    .padding(.bottom, 28)
            }
        } else {
            main
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                .padding(.top, 22)
                .padding(.bottom, 28)
        }
    }
}

/// A section label on a page (the prototype's `h3.mh5`): small, uppercase, spaced.
struct PageSectionLabel: View {
    let title: String
    /// Wraps onto more lines rather than keep one: for a heading taken from a file (a meeting's Prep part),
    /// whose length nobody chose.
    var wraps = false

    init(_ title: String, wraps: Bool = false) {
        self.title = title
        self.wraps = wraps
    }

    var body: some View {
        // Upper case in the string, not `.textCase`: that would upper-case the spoken label too.
        Text(title.uppercased())
            .font(DS.font(.caption, weight: .semibold))
            .tracking(0.7)
            .foregroundStyle(DS.Ink.p2)
            .lineLimit(wraps ? nil : 1)
            .fixedSize(horizontal: !wraps, vertical: true)
            .accessibilityLabel(title)
            .accessibilityAddTraits(.isHeader)
    }
}

/// The prototype's `.facts` in one column: a label over its value per cell, hairlines between.
struct PageFactList: View {
    let facts: [ActionItemPage.Fact]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(facts.enumerated()), id: \.offset) { index, fact in
                VStack(alignment: .leading, spacing: 2) {
                    Text(fact.label)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                    // Wraps: a long time or attendee list is read whole, never cut short.
                    Text(fact.value)
                        .font(DS.font(.body, weight: .medium))
                        .foregroundStyle(DS.Ink.p1)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .overlay(alignment: .top) { if index > 0 { EditorialRule() } }
                .accessibilityElement(children: .combine)
            }
        }
        .editorialCard(padding: 0, cornerRadius: 10)
    }
}

/// One link on a page's side column (the prototype's `.lnk`): an icon, the name with an optional line under
/// it, and an arrow that says whether it opens in the app (›) or outside it (↗). Without an action it is an
/// inert row (a plain reference): no arrow, nothing to click.
struct PageLinkRow: View {
    enum Opens { case inApp, outside }

    let title: String
    let systemImage: String
    var sublabel: String? = nil
    /// Nil: an inert row.
    let opens: Opens?
    let help: String
    var action: (() -> Void)? = nil

    var body: some View {
        if let action {
            Button(action: action) { row }
                .buttonStyle(.dsCard(cornerRadius: 8))
                .help(help)
        } else {
            row
                .help(help)
                .accessibilityElement(children: .combine)
        }
    }

    private var row: some View {
        HStack(spacing: 8) {
            Image(systemName: systemImage)
                .font(DS.font(.caption))
                .foregroundStyle(opens == nil ? DS.Ink.p3 : DS.Accent.ink)
                .frame(width: 14)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 1) {
                Text(title)
                    .font(DS.font(.body))
                    .foregroundStyle(opens == nil ? DS.Ink.p2 : DS.Ink.p1)
                    .lineLimit(1)
                    .truncationMode(.tail)
                if let sublabel {
                    Text(sublabel)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 4)
            if let opens {
                Image(systemName: opens == .outside ? "arrow.up.right" : "chevron.right")
                    .font(DS.font(.caption2))
                    .foregroundStyle(DS.Ink.p3)
                    .accessibilityHidden(true)
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .editorialCard(padding: 0, cornerRadius: 8)
    }
}

/// Date text on the pages, from formatters made once per locale, zone and form rather than per render.
enum PageDates {
    private static var formatters: [String: DateFormatter] = [:]

    /// "December 8, 2026" for en_US: `NoteFrontmatter.dayString`'s form.
    static func long(_ date: Date, calendar: Calendar, locale: Locale) -> String {
        formatter("long", calendar, locale) { $0.dateStyle = .long; $0.timeStyle = .none }.string(from: date)
    }

    /// `template` through `setLocalizedDateFormatFromTemplate`: "MMMd" gives "Dec 8".
    static func template(_ template: String, _ date: Date, calendar: Calendar, locale: Locale) -> String {
        formatter("t:" + template, calendar, locale) { $0.setLocalizedDateFormatFromTemplate(template) }
            .string(from: date)
    }

    private static func formatter(_ form: String, _ calendar: Calendar, _ locale: Locale,
                                  _ configure: (DateFormatter) -> Void) -> DateFormatter {
        let key = "\(form)|\(locale.identifier)|\(calendar.identifier)|\(calendar.timeZone.identifier)"
        if let made = formatters[key] { return made }
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.locale = locale
        configure(formatter)
        formatters[key] = formatter
        return formatter
    }
}

/// A click on a page that leaves the keys nowhere useful gives them back to the page: a click into
/// selectable text (the note, the facts, a comment) makes that text the first responder, and the page's own
/// keys (D, S, R, Esc) would do nothing until something else was clicked. Text the click selected keeps the
/// keys, so ⌘C still copies it, and so does any field or editor the click went into.
///
/// Two ways in: the window's first responder changing (watched on the page's window), and every mouse-up in
/// that window while the page is shown, for a click that leaves the keys where they were (a second click
/// into text that drops its selection). Either way the check waits for the mouse to be up: a drag that
/// selects text is still going until then.
///
/// `takeKeys` must give the keys even when the page's focus state already says it has them: a click into
/// text moves the first responder without telling SwiftUI's focus (see `BriefingPageKeys.reclaim`).
struct PageClickKeys: ViewModifier {
    let takeKeys: () -> Void
    @State private var watch = Watch()

    /// Whether the keys sit where nothing types and nothing is selected.
    static func keysAreIdle(_ responder: NSResponder?) -> Bool {
        switch responder {
        case nil:
            return true
        case is NSWindow:
            return true
        case let text as NSTextView:
            return !text.isEditable && text.selectedRange().length == 0
        default:
            return false
        }
    }

    func body(content: Content) -> some View {
        content
            .background { WindowReporter { anchor in watch.start(anchor, takeKeys: takeKeys) } }
            .onDisappear { watch.stop() }
    }

    /// The page's window, its first responder and its mouse-ups, while the page is shown.
    @MainActor
    final class Watch {
        /// A view of the page's: once it has left its window, the page is gone and nothing is checked.
        private weak var anchor: NSView?
        private weak var window: NSWindow?
        // Unsafe only so `deinit` can let go of them; every other use is on the main actor.
        nonisolated(unsafe) private var observation: NSKeyValueObservation?
        nonisolated(unsafe) private var monitor: Any?
        private var takeKeys: () -> Void = {}
        private var gate = PageReclaimGate()

        deinit {
            observation?.invalidate()
            if let monitor { NSEvent.removeMonitor(monitor) }
        }

        func start(_ anchor: NSView, takeKeys: @escaping () -> Void) {
            self.takeKeys = takeKeys
            guard let window = anchor.window else { stop(); return }
            self.anchor = anchor
            guard window !== self.window else { return }
            stop()
            self.anchor = anchor
            self.window = window
            observation = window.observe(\.firstResponder, options: [.new]) { [weak self] window, _ in
                MainActor.assumeIsolated {
                    self?.gate.responderChanged(toWindowOrNothing: PageReclaimGate.isWindowOrNothing(window.firstResponder))
                }
                DispatchQueue.main.async { self?.check(tries: 40) }
            }
            monitor = NSEvent.addLocalMonitorForEvents(matching: .leftMouseUp) { [weak self] event in
                if event.window === self?.window {
                    DispatchQueue.main.async { self?.check(tries: 0) }
                }
                return event
            }
        }

        func stop() {
            observation?.invalidate()
            observation = nil
            if let monitor { NSEvent.removeMonitor(monitor) }
            monitor = nil
            window = nil
            anchor = nil
        }

        /// Gives the page the keys if they sit idle in its window once no mouse button is down, asking again
        /// every 50 ms up to `tries` times while one is.
        private func check(tries: Int) {
            guard let window, let anchor, anchor.window === window else { return }
            if NSEvent.pressedMouseButtons != 0 {
                guard tries > 0 else { return }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { [weak self] in self?.check(tries: tries - 1) }
                return
            }
            guard gate.shouldReclaim(idle: PageClickKeys.keysAreIdle(window.firstResponder)) else { return }
            takeKeys()
        }
    }
}

/// Hands itself to `found` each time it moves into a window or out of one.
private struct WindowReporter: NSViewRepresentable {
    let found: (NSView) -> Void

    func makeNSView(context: Context) -> ReportingView { ReportingView(found: found) }
    func updateNSView(_ view: ReportingView, context: Context) { view.found = found }

    final class ReportingView: NSView {
        var found: (NSView) -> Void

        init(found: @escaping (NSView) -> Void) {
            self.found = found
            super.init(frame: .zero)
        }

        required init?(coder: NSCoder) { nil }

        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func isAccessibilityElement() -> Bool { false }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            found(self)
        }
    }
}

extension View {
    /// `PageClickKeys`: a click that leaves the keys idle gives them to the page.
    func pageTakesKeysBackOnClick(_ takeKeys: @escaping () -> Void) -> some View {
        modifier(PageClickKeys(takeKeys: takeKeys))
    }

    /// The keys of a page with nothing to write (the note page, the digest page): a focus container whose
    /// header rings only when Tab brought the keys (`byTab`), Esc as Back while the page holds them (the
    /// action item page's rule, `ActionItemPageKeys`), the keys back on a click that leaves them idle, and
    /// the keys taken a turn after the page appears, once its focus sink is in the window.
    func readOnlyPageKeys(_ focus: FocusState<Bool>.Binding, byTab: Binding<Bool>,
                          onBack: @escaping () -> Void) -> some View {
        self.dsFocusContainer(focus, showsCursor: focus.wrappedValue)
            .briefingPageTracksTab(focus.wrappedValue, byTab: byTab)
            .onKeyPress(phases: .down) { press in
                guard ActionItemPageKeys.action(for: press.key, modifiers: press.modifiers, done: false,
                                                writable: false, ownsKeys: focus.wrappedValue) == .back
                else { return .ignored }
                onBack()
                return .handled
            }
            .pageTakesKeysBackOnClick { BriefingPageKeys.reclaim(focus) }
            .onAppear { DispatchQueue.main.async { focus.wrappedValue = true } }
    }
}

/// Giving a page its keys back.
enum BriefingPageKeys {
    /// Puts the keys on the page's own sink. Its focus state may still read true while selectable text holds
    /// the first responder (that text is not something SwiftUI focuses), and writing true over true moves
    /// nothing; so it is cleared first, and set a turn later.
    @MainActor
    static func reclaim(_ focus: FocusState<Bool>.Binding) {
        focus.wrappedValue = false
        DispatchQueue.main.async { focus.wrappedValue = true }
    }
}

/// When `PageClickKeys` may give the page its keys back. A reclaim clears the page's focus and sets it again a
/// turn later, and in between the first responder is the window, which looks idle; that turn must not count
/// as one more idle click. So a reclaim holds the gate shut until the first responder next becomes something
/// other than the window (the page's sink taking over, or the next click's text). No timer: a second click
/// into text right after the first is a responder change too, and is checked.
struct PageReclaimGate: Equatable {
    private(set) var reclaiming = false

    /// Whether to reclaim now, keys `idle`; when it says yes, the gate shuts until `responderChanged`.
    mutating func shouldReclaim(idle: Bool) -> Bool {
        guard idle, !reclaiming else { return false }
        reclaiming = true
        return true
    }

    /// The window's first responder changed. Only the window itself (or nothing) keeps the gate shut.
    mutating func responderChanged(toWindowOrNothing: Bool) {
        if !toWindowOrNothing { reclaiming = false }
    }

    static func isWindowOrNothing(_ responder: NSResponder?) -> Bool {
        responder == nil || responder is NSWindow
    }
}
