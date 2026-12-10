import SwiftUI

extension View {
    /// The main window's detail column: the page and the update banner above
    /// it ask for no minimum height of their own, and fill the column, top
    /// first. `MainWindowView` applies it after the banner's inset.
    ///
    /// `NavigationSplitView` hosts each column in its own hosting view, which
    /// tells AppKit the column's minimum size by laying it out at zero width.
    /// There, a line of text held to its full height
    /// (`.fixedSize(horizontal: false, vertical: true)`) outside a scroll
    /// view wraps one glyph to a line, and the column's minimum height runs
    /// to thousands of points. The "Scout X is ready" banner is such text
    /// (`DSBanner` holds its title and message to full height), on every
    /// page while an update waits, and so are some pages' header and footer
    /// lines. The window can't be that tall, so the split view grew past it
    /// and SwiftUI centred it: the page title slid under the window's
    /// "Scout", the sidebar's first rows under its buttons, and the status
    /// bar off the bottom (`MainWindowFitsWindowTests`).
    ///
    /// With no minimum here the column is laid out at its real width, where
    /// its lines wrap as they should. A page still taller than the column at
    /// that width runs off the bottom, never the top.
    func pageFitsWindowHeight() -> some View {
        frame(minHeight: 0, maxHeight: .infinity, alignment: .top)
    }
}
