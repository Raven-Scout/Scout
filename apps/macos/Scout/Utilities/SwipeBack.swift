import AppKit
import SwiftUI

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
        guard let window, event.window === window, !isHiddenOrHasHiddenAncestor,
              event.timestamp != Self.claimed else { return }
        let point = convert(event.locationInWindow, from: nil)
        let started = Self.startsSwipe(
            enabled: NSEvent.isSwipeTrackingFromScrollEventsEnabled, began: event.phase == .began,
            precise: event.hasPreciseScrollingDeltas, deltaX: event.scrollingDeltaX, deltaY: event.scrollingDeltaY,
            inside: bounds.contains(point), canScrollBack: Self.canScrollBack(at: event.locationInWindow, in: window))
        guard started else { return }
        Self.claimed = event.timestamp
        event.trackSwipeEvent(options: [.lockDirection], dampenAmountThresholdMin: 0, max: 1) { [weak self] amount, phase, _, _ in
            if phase == .ended, amount > 0 { self?.onBack?() }
        }
    }

    /// True when the view under the pointer sits in a scroll view that is scrolled away from its leading edge:
    /// the swipe then belongs to that scroll view.
    private static func canScrollBack(at location: NSPoint, in window: NSWindow) -> Bool {
        var view = window.contentView?.hitTest(location)
        while let current = view {
            if let scroll = current as? NSScrollView, scroll.contentView.bounds.minX > 0.5 { return true }
            view = current.superview
        }
        return false
    }
}
