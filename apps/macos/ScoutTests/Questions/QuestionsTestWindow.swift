import AppKit

/// A Questions test's host window: its top-left corner at the top of the visible screen, so the rows a
/// test presses are on screen. An assistive press goes through the AXUIElement API, and an element above
/// the screen's top edge (a 1600-point window placed at the screen's origin) may not take it.
func questionsTestWindow(for host: NSView) -> NSWindow {
    let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
    window.isReleasedWhenClosed = false
    window.contentView = host
    if let visible = (NSScreen.main ?? NSScreen.screens.first)?.visibleFrame {
        window.setFrameTopLeftPoint(NSPoint(x: visible.minX, y: visible.maxY))
    }
    return window
}
