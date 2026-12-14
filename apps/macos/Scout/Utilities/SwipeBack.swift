import AppKit
import SwiftUI
import WebKit

/// The system's two-finger "swipe between pages" gesture, as Back for a page over a list.
///
/// It follows the Trackpad setting: with "Swipe between pages" off, `NSEvent` reports swipe tracking as
/// disabled and nothing happens. Only a swipe toward Back is tracked, and one that starts over content that
/// can still scroll that way horizontally (a wide table) scrolls it instead.
struct SwipeBack: NSViewRepresentable {
    let onBack: () -> Void

    func makeNSView(context: Context) -> SwipeBackView {
        let view = SwipeBackView()
        view.onBack = onBack
        return view
    }

    func updateNSView(_ view: SwipeBackView, context: Context) {
        view.onBack = onBack
    }

    static func dismantleNSView(_ view: SwipeBackView, coordinator: ()) {
        view.stopMonitoring()
    }
}

extension View {
    /// Back on the system's two-finger swipe, over this view's area.
    func swipeBack(_ onBack: @escaping () -> Void) -> some View {
        background(SwipeBack(onBack: onBack))
    }
}

final class SwipeBackView: NSView {
    var onBack: (() -> Void)?
    private var monitor: Any?
    /// One swipe is one Back, even with two pages mounted for a moment during a transition.
    private static var claimed: TimeInterval = 0

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        stopMonitoring()
        guard window != nil else { return }
        monitor = NSEvent.addLocalMonitorForEvents(matching: .scrollWheel) { [weak self] event in
            self?.consider(event)
            return event
        }
    }

    func stopMonitoring() {
        if let monitor { NSEvent.removeMonitor(monitor) }
        monitor = nil
    }

    /// Whether a scroll gesture with these properties starts a Back swipe. Pure, for tests.
    nonisolated static func startsSwipe(enabled: Bool, began: Bool, precise: Bool, deltaX: CGFloat, deltaY: CGFloat,
                                        inside: Bool, canScrollBack: Bool) -> Bool {
        enabled && began && precise && inside && !canScrollBack && deltaX > 0 && abs(deltaX) > abs(deltaY)
    }

    private func consider(_ event: NSEvent) {
        guard event.phase == .began, let window, event.window === window, !isHiddenOrHasHiddenAncestor,
              event.timestamp != Self.claimed else { return }
        let point = convert(event.locationInWindow, from: nil)
        let started = Self.startsSwipe(
            enabled: NSEvent.isSwipeTrackingFromScrollEventsEnabled, began: event.phase == .began,
            precise: event.hasPreciseScrollingDeltas, deltaX: event.scrollingDeltaX, deltaY: event.scrollingDeltaY,
            inside: bounds.contains(point),
            canScrollBack: Self.reservesSwipe(window.contentView?.hitTest(event.locationInWindow)))
        guard started else { return }
        Self.claimed = event.timestamp
        event.trackSwipeEvent(options: [.lockDirection], dampenAmountThresholdMin: 0, max: 1) { [weak self] amount, _, complete, stop in
            guard let self, self.window != nil else { stop.pointee = true; return }
            if Self.completesBack(amount: amount, isComplete: complete) { self.onBack?() }
        }
    }

    /// The physical phase can end at a fractional amount. AppKit then settles at -1, 0 or 1.
    nonisolated static func completesBack(amount: CGFloat, isComplete: Bool) -> Bool {
        isComplete && amount == 1
    }

    /// Editors, web content and a wide table away from its leading edge handle their own scrolling.
    static func reservesSwipe(_ hit: NSView?) -> Bool {
        var view = hit
        while let current = view {
            if current is WKWebView { return true }
            if let text = current as? NSTextView, text.isEditable || text.isFieldEditor { return true }
            if let scroll = current as? NSScrollView, scroll.contentView.bounds.minX > 0.5 { return true }
            view = current.superview
        }
        return false
    }
}
