import AppKit
import SwiftUI

/// A `ScrollView` whose scroll bar is always the thin overlay one, as the prototype draws it: no track,
/// shown while scrolling or under the pointer, hidden at rest. With "Show scroll bars: Always" in System
/// Settings (or a mouse attached) AppKit otherwise gives every scroll view the wide legacy bar with a
/// track, which takes a column of the page for itself.
struct ThinScrollView<Content: View>: View {
    private let axes: Axis.Set
    private let content: Content

    init(_ axes: Axis.Set = .vertical, @ViewBuilder content: () -> Content) {
        self.axes = axes
        self.content = content()
    }

    var body: some View {
        ScrollView(axes) {
            content.background(OverlayScrollerInstaller().accessibilityHidden(true))
        }
    }
}

/// Sits in the scrolled content, so `enclosingScrollView` is the scroll view to restyle. AppKit sets the
/// style back when the system preference changes, so it is applied again then.
private struct OverlayScrollerInstaller: NSViewRepresentable {
    func makeNSView(context: Context) -> InstallerView { InstallerView() }
    func updateNSView(_ view: InstallerView, context: Context) { view.apply() }

    final class InstallerView: NSView {
        nonisolated(unsafe) private var observer: NSObjectProtocol?

        override func hitTest(_ point: NSPoint) -> NSView? { nil }
        override func isAccessibilityElement() -> Bool { false }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if let observer { NotificationCenter.default.removeObserver(observer) }
            observer = nil
            guard window != nil else { return }
            apply()
            observer = NotificationCenter.default.addObserver(
                forName: NSScroller.preferredScrollerStyleDidChangeNotification, object: nil, queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated { self?.apply() }
            }
        }

        deinit { if let observer { NotificationCenter.default.removeObserver(observer) } }

        func apply() {
            guard let scroll = enclosingScrollView, scroll.scrollerStyle != .overlay else { return }
            scroll.scrollerStyle = .overlay
        }
    }
}
