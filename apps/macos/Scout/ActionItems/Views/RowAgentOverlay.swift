import AppKit
import SwiftUI

extension EnvironmentValues {
    /// The list owns the single open row bar. Other PromptBox callers do not participate.
    @Entry var rowAgentID: Binding<UUID?>? = nil
    /// Reads the list's current page state again when a deferred focus return runs.
    @Entry var rowAgentCanReturnFocus: () -> Bool = { true }
}

/// Only the open row publishes an anchor. Resolving it in the viewport follows scrolling without
/// writing geometry into observed state or putting the bar inside any row's clipping surface.
struct RowAgentAnchor {
    let bounds: Anchor<CGRect>
    let task: ActionTask
    let kind: ActionSection.Kind
    let scoutDirectory: URL
    let onFailure: (String) -> Void
}

struct RowAgentAnchorKey: PreferenceKey {
    static var defaultValue: [UUID: RowAgentAnchor] { [:] }
    static func reduce(value: inout [UUID: RowAgentAnchor], nextValue: () -> [UUID: RowAgentAnchor]) {
        value.merge(nextValue(), uniquingKeysWith: { _, next in next })
    }
}

/// Attached outside the ScrollView, above all its rows and section headings. This stays in the same
/// focus hierarchy as the list; no popover or separate key window competes with the prompt's field.
struct RowAgentOverlay: View {
    @Binding var activeID: UUID?
    let anchors: [UUID: RowAgentAnchor]
    var isListVisible: () -> Bool = { true }

    var body: some View {
        // Only overlay content is conditional. There is no geometry reader, hit target, field or focus
        // handler when closed or under a page, and this view never contains the list itself.
        if isListVisible(), let id = activeID, let row = anchors[id] {
            GeometryReader { geometry in
                let actions: CGRect = geometry[row.bounds]
                let viewport: CGSize = geometry.size
                if actions.intersects(CGRect(origin: .zero, size: viewport)) {
                    RowAgentBarLayout(actions: actions) {
                        bar(id: id, row: row, actions: actions, viewport: viewport)
                    }
                }
            }
        }
    }

    private func bar(id: UUID, row: RowAgentAnchor, actions: CGRect, viewport: CGSize) -> some View {
        let open: Binding<Bool> = Binding(get: { activeID == id }, set: { open in
            if !open, activeID == id { activeID = nil }
        })
        return PromptBox(context: {
            TaskActionsView.agentContext(row.task, kind: row.kind, scoutDirectory: row.scoutDirectory)
        }, session: row.task.fields.session, scoutDirectory: row.scoutDirectory,
           isOpen: open, leadingInset: 0, tag: row.task.shortPrefix, onFailure: row.onFailure,
           isFloatingRowBar: true)
        .id(id)
        .onKeyPress(.escape) {
            if activeID == id { activeID = nil }
            return .handled
        }
        .background {
            RowAgentOutsideClick(actions: actions, viewport: viewport,
                                 isActive: { activeID == id && isListVisible() }) {
                if activeID == id { activeID = nil }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("briefing-row-agent-bar")
    }
}

/// The prototype's .rap is 560 wide, inside 10-point side padding and a 1-point border. Its pop() shifts
/// left by 190, then quick('agent') shifts another 330: left = agent button left - 520. That puts the
/// bar's trailing edge 34 points past the 28-point button. Clamp to this viewport with an 8-point margin
/// (the prototype's 220 left boundary is 8 past its 212-point sidebar). Below is button bottom + 6.
/// At the viewport bottom we flip above instead of moving any list content.
struct RowAgentBarLayout: Layout {
    let actions: CGRect
    static let width: CGFloat = 582
    static let margin: CGFloat = 8
    static let gap: CGFloat = 6

    static func barWidth(in viewport: CGSize) -> CGFloat {
        min(width, max(0, viewport.width - 2 * margin))
    }

    static func frame(actions: CGRect, viewport: CGSize, height: CGFloat) -> CGRect {
        let width = barWidth(in: viewport)
        let x = min(max(margin, actions.maxX - 28 - 520), max(margin, viewport.width - margin - width))
        let below = actions.maxY + gap
        let y = below + height <= viewport.height - margin ? below : actions.minY - gap - height
        return CGRect(x: x, y: max(margin, y), width: width, height: height)
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) -> CGSize {
        CGSize(width: proposal.width ?? 0, height: proposal.height ?? 0)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) {
        guard let bar = subviews.first else { return }
        let width = Self.barWidth(in: bounds.size)
        let size = bar.sizeThatFits(ProposedViewSize(width: width, height: nil))
        let frame = Self.frame(actions: actions, viewport: bounds.size, height: size.height)
        bar.place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY),
                  anchor: .topLeading, proposal: ProposedViewSize(width: frame.width, height: frame.height))
    }
}

/// The prototype's bscroll click handler does not prevent or stop the click: outside clicks dismiss
/// and still reach their destination, including another row's agent button. A local monitor preserves
/// that behavior without a hit-testing scrim over the list. Native picker menus have a different window.
private struct RowAgentOutsideClick: NSViewRepresentable {
    let actions: CGRect
    let viewport: CGSize
    let isActive: () -> Bool
    let dismiss: () -> Void

    func makeNSView(context: Context) -> WatchView { WatchView(configuration: self) }
    func updateNSView(_ view: WatchView, context: Context) { view.configuration = self }
    static func dismantleNSView(_ view: WatchView, coordinator: ()) { view.stop() }

    final class WatchView: NSView {
        var configuration: RowAgentOutsideClick
        nonisolated(unsafe) private var monitor: Any?

        init(configuration: RowAgentOutsideClick) {
            self.configuration = configuration
            super.init(frame: .zero)
        }

        required init?(coder: NSCoder) { nil }
        deinit { if let monitor { NSEvent.removeMonitor(monitor) } }
        override var isFlipped: Bool { true }
        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func isAccessibilityElement() -> Bool { false }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            stop()
            guard window != nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: .leftMouseDown) { [weak self] event in
                self?.observedMouseDown(event)
                return event
            }
        }

        private func observedMouseDown(_ event: NSEvent) {
            guard configuration.isActive(), event.window === window else { return }
            let point: CGPoint = convert(event.locationInWindow, from: nil)
            let bar: CGRect = RowAgentBarLayout.frame(actions: configuration.actions,
                                                      viewport: configuration.viewport, height: bounds.height)
            let inViewport = CGPoint(x: point.x - bounds.minX + bar.minX,
                                     y: point.y - bounds.minY + bar.minY)
            // Header, rail and pushed pages are outside this catcher's domain. The bar's background is
            // flipped like SwiftUI, so both coordinates run down from the viewport's top edge.
            guard CGRect(origin: .zero, size: configuration.viewport).contains(inViewport),
                  !bounds.contains(point) else { return }
            configuration.dismiss()
        }

        func stop() {
            if let monitor { NSEvent.removeMonitor(monitor) }
            monitor = nil
        }
    }
}
