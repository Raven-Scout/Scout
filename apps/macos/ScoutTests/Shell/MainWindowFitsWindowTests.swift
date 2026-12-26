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
/// window buttons, the status bar off the bottom (seen twice, on the Lab and
/// Sessions pages; the saved split view frames read 1249 and 1653 pt in a
/// 950 pt window). The "Scout X is ready" banner above every page is such
/// text, and so are some pages' header and footer lines. `MainWindowView`
/// gives the whole detail column, banner included, no minimum height of its
/// own (`pageFitsWindowHeight`), so it lays out at the column's real width,
/// where its text wraps as it should.
@Suite("Main window fits its window", .serialized)
@MainActor
struct MainWindowFitsWindowTests {
    /// A 13" laptop's 1512 × 982 pt screen less the menu bar, filled.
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

    /// A sidebar with the same shape: a line held to its full height outside
    /// the list. The real sidebar has none today; this stands in for one.
    struct TallAtZeroWidthSidebar: View {
        var body: some View {
            VStack(alignment: .leading, spacing: 0) {
                List {
                    Section("Scout") { ForEach(SidebarItem.allCases, id: \.self) { Text($0.title) } }
                    Section("App") { Text("Settings…") }
                }
                .listStyle(.sidebar)
                Text("Scout's engine needs your attention. Open Settings to fix it.")
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    /// The real sidebar's shape: a plain list, nothing outside it.
    struct ListSidebar: View {
        var body: some View {
            List {
                Section("Scout") { ForEach(SidebarItem.allCases, id: \.self) { Text($0.title) } }
                Section("App") { Text("Settings…") }
            }
            .listStyle(.sidebar)
        }
    }

    /// The window's own split view, as `MainWindowView` builds it.
    private struct Window<Page: View, Sidebar: View>: View {
        let page: Page
        let fitted: Bool
        let sidebar: Sidebar
        var body: some View {
            NavigationSplitView {
                sidebar.navigationSplitViewColumnWidth(min: 200, ideal: 220, max: 240)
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
        for _ in 0..<8 {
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
        let measured = splitHeight(Window(page: TallAtZeroWidthPage(), fitted: false, sidebar: ListSidebar()))
        #expect(measured.split > measured.content + 1)
    }

    /// Why only the detail column is fitted: the same tall line in the
    /// sidebar, unfitted, does not make the split view outgrow the window (the
    /// sidebar column doesn't hand its minimum height up as the detail column
    /// does), so `MainWindowView` needs no guard there. If AppKit ever starts
    /// to, this fails, and the sidebar wants `pageFitsWindowHeight` too.
    @Test func aTallSidebarStaysInsideTheWindowUnfitted() {
        let measured = splitHeight(Window(page: TallAtZeroWidthPage(), fitted: true,
                                          sidebar: TallAtZeroWidthSidebar()))
        #expect(abs(measured.content - Self.window.height) <= 1)
        #expect(measured.split <= measured.content + 1)
    }

    /// The fix: the split view is exactly the window's height, so the title
    /// bar's inset sits above the page and the sidebar.
    @Test func aFittedPageKeepsTheSplitViewInsideTheWindow() {
        let measured = splitHeight(Window(page: TallAtZeroWidthPage(), fitted: true, sidebar: ListSidebar()))
        #expect(abs(measured.content - Self.window.height) <= 1)
        #expect(abs(measured.split - measured.content) <= 1)
    }

    /// The real window, as the app builds it, on a full vault with
    /// "Scout X is ready" above the page: the banner is held to its full
    /// height, so it is the trigger every page shares while an update waits.
    @Test("the real window stays inside its frame with the update banner up",
          arguments: SidebarItem.allCases)
    func theRealWindowFitsWithTheUpdateBanner(_ item: SidebarItem) async throws {
        let vault = try await PageLayoutTests.loadedVault(); defer { vault.tearDown() }
        vault.updates.applyAppEvent(.found(version: "99.0.0"))
        #expect(vault.updates.showsAppUpdateBanner)
        let measured = splitHeight(PageLayoutTests.window(item, in: vault))
        #expect(abs(measured.content - Self.window.height) <= 1,
                "\(item): the window was pushed to \(measured.content) pt")
        #expect(abs(measured.split - measured.content) <= 1,
                "\(item): split view \(measured.split) pt in a \(measured.content) pt window")
    }

    /// And without the banner, the ordinary case.
    @Test func theRealWindowFitsWithoutTheBanner() async throws {
        let vault = try await PageLayoutTests.loadedVault(); defer { vault.tearDown() }
        #expect(!vault.updates.showsAppUpdateBanner)
        let measured = splitHeight(PageLayoutTests.window(.sessions, in: vault))
        #expect(abs(measured.content - Self.window.height) <= 1)
        #expect(abs(measured.split - measured.content) <= 1)
    }
}
