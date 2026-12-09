import SwiftUI

extension View {
    /// The main window's detail column: the page asks for no minimum height
    /// of its own and fills the column, top first.
    ///
    /// `NavigationSplitView` hosts each column in its own hosting view, which
    /// tells AppKit the column's minimum size by laying the page out at zero
    /// width. There, a line of text held to its full height
    /// (`.fixedSize(horizontal: false, vertical: true)`) outside a scroll
    /// view wraps one glyph to a line, and the page's minimum height runs to
    /// thousands of points. The window can't be that tall, so the split view
    /// grew past it and SwiftUI centred it: the page title slid under the
    /// window's "Scout", the sidebar's first rows under its buttons, and the
    /// status bar off the bottom (`MainWindowFitsWindowTests`).
    ///
    /// With no minimum here the page is laid out at the column's real width,
    /// where its lines wrap as they should. A page still taller than the
    /// column at that width runs off the bottom, never the top.
    func pageFitsWindowHeight() -> some View {
        frame(minHeight: 0, maxHeight: .infinity, alignment: .top)
    }
}
