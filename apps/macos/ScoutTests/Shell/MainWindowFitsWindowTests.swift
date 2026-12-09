import AppKit
import SwiftUI
import Testing
@testable import Scout

/// A page must never make the main window's split view taller than the window.
///
/// The split view hosts each column in its own hosting view, and that view
/// tells AppKit its minimum size by laying the column out at zero width. A
/// line of text that may wrap, held to its full height with
/// `.fixedSize(horizontal: false, vertical: true)` and not inside a scroll
/// view, then wraps one glyph to a line, and the column's minimum height runs
/// to well over a screen's. The window can't be that tall, so the split view
/// outgrew it, SwiftUI centred it, and the top of both columns slid under the
/// title bar: the page title under "Scout", the sidebar's rows under the
/// window buttons, the status bar off the bottom (2026-12-08 on the Lab page,
/// 2026-12-09 on the Sessions page; the saved split view frames read 1249 and
/// 1653 pt in a 950 pt window). `MainWindowView` gives the detail column no
/// minimum height of its own (`pageFitsWindowHeight`), so a page lays out at
/// the column's real width, where its text wraps as it should.
@Suite("Main window fits its window", .serialized)
@MainActor
struct MainWindowFitsWindowTests {
    /// Jordan's window: a 1512 × 982 pt screen less the menu bar, filled.
    static let window = CGSize(width: 1512, height: 950)

    /// The shape that broke it: a header line and a footer line held to
    /// their full height, outside the page's scroll view.
    struct TallAtZeroWidthPage: View {
        var body: some View {
            VStack(alignment: .leading, spacing: 0) {
                Text("Sessions").font(.largeTitle)
                Text("2 need you · 3 working · 2 waiting on GitHub · read 4 minutes ago")
                    .fixedSize(horizontal: false, vertical: true)
                ScrollView {
                    VStack(alignment: .leading, spacing: 12) {
                        ForEach(0..<12, id: \.self) { Text("Session \($0)") }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                Text("Scout couldn't check 2 pull requests on GitHub, so a row may be missing or out of date.")
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// The window's own split view, as `MainWindowView` builds it.
    private struct Window<Page: View>: View {
        let page: Page
        let fitted: Bool
        var body: some View {
            NavigationSplitView {
                List {
                    Section("Scout") { ForEach(SidebarItem.allCases, id: \.self) { Text($0.title) } }
                    Section("App") { Text("Settings…") }
                }
                .listStyle(.sidebar)
                .navigationSplitViewColumnWidth(min: 200, ideal: 220, max: 240)
            } detail: {
                if fitted { page.pageFitsWindowHeight() } else { page }
            }
            .safeAreaInset(edge: .bottom, spacing: 0) { Text("status").frame(maxWidth: .infinity) }
            .frame(minWidth: MainWindowSize.minWidth, minHeight: MainWindowSize.minHeight)
        }
    }

    /// Hosts `view` in a titled, full-size-content window of `Self.window`
    /// and returns the split view's height and the window content's height.
    private func splitHeight<V: View>(_ view: V) -> (split: CGFloat, content: CGFloat) {
        let controller = NSHostingController(rootView: view)
        let window = NSWindow(contentRect: CGRect(origin: .zero, size: Self.window),
                              styleMask: [.titled, .closable, .resizable, .fullSizeContentView],
                              backing: .buffered, defer: false)
        // ARC owns it: AppKit releasing it again on close crashes the runner.
        window.isReleasedWhenClosed = false
        window.contentViewController = controller
        window.setContentSize(Self.window)
        defer { window.close() }
        for _ in 0..<3 {
            window.layoutIfNeeded()
            RunLoop.main.run(until: Date().addingTimeInterval(0.05))
        }
        let content = window.contentView?.bounds.height ?? 0
        let split = Self.splitView(in: window.contentView)?.frame.height ?? 0
        return (split, content)
    }

    private static func splitView(in view: NSView?) -> NSSplitView? {
        guard let view else { return nil }
        if let split = view as? NSSplitView { return split }
        for sub in view.subviews { if let found = splitView(in: sub) { return found } }
        return nil
    }

    /// The hazard is real: measured at zero width, as the column's hosting
    /// view measures it, the page asks for far more than any window.
    @Test func theTestPageIsTallerThanAWindowAtZeroWidth() {
        let minimum = LayoutHarness.size(of: TallAtZeroWidthPage(), proposing: .zero)
        #expect(minimum.height > Self.window.height)
    }

    /// Fitted, the page asks for no height of its own.
    @Test func aFittedPageAsksForNoMinimumHeight() {
        let minimum = LayoutHarness.size(of: TallAtZeroWidthPage().pageFitsWindowHeight(), proposing: .zero)
        #expect(minimum.height <= MainWindowSize.minHeight)
    }

    /// The bug, reproduced: without the fit the split view outgrows the window.
    @Test func anUnfittedPageMakesTheSplitViewOutgrowTheWindow() {
        let measured = splitHeight(Window(page: TallAtZeroWidthPage(), fitted: false))
        #expect(measured.split > measured.content + 1)
    }

    /// The fix: the split view is exactly the window's height, so the title
    /// bar's inset sits above the page and the sidebar.
    @Test func aFittedPageKeepsTheSplitViewInsideTheWindow() {
        let measured = splitHeight(Window(page: TallAtZeroWidthPage(), fitted: true))
        #expect(measured.content > 0)
        #expect(abs(measured.split - measured.content) <= 1)
    }

    /// `MainWindowView` fits the detail column itself, not one page at a time.
    @Test func theMainWindowFitsItsDetailColumn() throws {
        let source = try String(contentsOf: Self.mainWindowSource, encoding: .utf8)
        #expect(source.contains(".pageFitsWindowHeight()"))
    }

    private static var mainWindowSource: URL {
        URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Scout/Shell/MainWindowView.swift")
    }
}
