import AppKit
import Combine
import SwiftUI
import Testing
@testable import Scout

/// A page over the Daily Briefing list, read from the rendered tree: its breadcrumb and pager, the list
/// hidden from VoiceOver under it, and an action item that has left the day file.
@MainActor
@Suite("Briefing pages render", .serialized)
struct BriefingPageRenderTests {
    private static let day = "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n- [ ] [#IOTA] Book the room\n"
    private static let replyToPriya = ActionItemKey(tag: "XI7391", subject: "Reply to Priya", place: 0)

    private func vault() async throws -> SmokeVault {
        let vault = try SmokeVault()
        let today = ActionItemsDay.today()
        try Self.day.write(to: vault.state.actionItemsDirectory
            .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: today)).md"),
                           atomically: true, encoding: .utf8)
        await vault.state.actionItemsDocumentService.load(date: today)
        return vault
    }

    private func view(_ vault: SmokeVault, route: BriefingRoute?, writes: ActionItemWrites? = nil) -> some View {
        ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                        actionItemsDirectory: vault.state.actionItemsDirectory,
                        startingRoute: route, writes: writes)
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(vault.state.actionItemsWriterBox)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
    }

    private func nodes(_ vault: SmokeVault, route: BriefingRoute?) async -> [AccessibilityTree.Node] {
        await AccessibilityTree.nodes(of: view(vault, route: route), size: CGSize(width: 1280, height: 860))
    }

    @Test func anItemPageShowsItsBreadcrumb() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .item(Self.replyToPriya))
        let dump = nodes.map(\.description).joined(separator: "\n")
        for text in ["Back", "Daily Briefing", "Urgent", "Reply to Priya", "1 of 2"] {
            #expect(nodes.shows(text), "\(text) missing:\n\(dump)")
        }
        #expect(nodes.first { $0.label == "Previous action item" }?.isEnabled == false, "\(dump)")
        #expect(nodes.first { $0.label == "Next action item" }?.isEnabled == true, "\(dump)")
    }

    @Test func aPageHidesTheListFromVoiceOver() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let listed = await nodes(vault, route: nil)
        let listedDump = listed.map(\.description).joined(separator: "\n")
        // The list alone shows both, so their absence under a page is the page's doing.
        #expect(listed.shows("Book the room"), "\(listedDump)")
        #expect(listed.contains { $0.role == "AXTextField" }, "\(listedDump)")

        let nodes = await nodes(vault, route: .item(Self.replyToPriya))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(!nodes.shows("Book the room"), "the list under the page reached VoiceOver:\n\(dump)")
        #expect(!nodes.contains { $0.role == "AXTextField" }, "the header's search reached VoiceOver:\n\(dump)")
    }

    @Test func aGoneActionItemSaysSo() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let gone = ActionItemKey(tag: "NTX", subject: "Ship the demo", place: 0)
        let nodes = await nodes(vault, route: .item(gone))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("This action item is no longer in this day's file."), "\(dump)")
        #expect(nodes.shows("Back"), "\(dump)")
        #expect(!nodes.shows("of 2"), "a gone action item has no place in the list:\n\(dump)")
    }

    /// The write path's context holds closures that read the page's state. Once the page is gone, nothing
    /// may keep the write path alive (review of Task 2: a closure capturing the view holds the `@State`
    /// box that holds the write path).
    @Test func theWritePathGoesWithItsPage() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        weak var watched: ActionItemWrites?
        do {
            let writes = ActionItemWrites()
            watched = writes
            let host = NSHostingView(rootView: view(vault, route: nil, writes: writes))
            host.frame = CGRect(x: 0, y: 0, width: 1280, height: 860)
            let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
            window.isReleasedWhenClosed = false
            window.contentView = host
            host.layoutSubtreeIfNeeded()
            try await Task.sleep(for: .milliseconds(400))
            #expect(writes.context != nil, "the page never wired its write path")
            window.contentView = nil
            window.close()
        }
        for _ in 0..<20 where watched != nil {
            try await Task.sleep(for: .milliseconds(100))
        }
        #expect(watched == nil, "the write path outlived its page")
    }

    /// What the window bumps when something asks for the Daily Briefing.
    @MainActor
    private final class Home: ObservableObject {
        @Published var request = 0
    }

    /// The Daily Briefing with its home request driven from outside, as `MainWindowView` passes it.
    private struct HomeProbe<Page: View>: View {
        @ObservedObject var home: Home
        let page: (Int) -> Page
        var body: some View { page(home.request) }
    }

    @Test func aHomeRequestClosesThePages() async throws {
        let vault = try await vault(); defer { vault.tearDown() }
        let home = Home()
        let probe = HomeProbe(home: home) { request in
            ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                            actionItemsDirectory: vault.state.actionItemsDirectory,
                            startingRoute: .item(Self.replyToPriya), homeRequest: request)
                .environmentObject(vault.state.actionItemsDocumentService)
                .environmentObject(vault.state.actionItemsWriterBox)
                .environmentObject(vault.state.actionItemsEnvState)
                .environmentObject(vault.state.displayProfileService)
                .environmentObject(vault.state.vaultUndo)
        }
        let live = await LiveAccessibilityTree(probe)
        defer { live.close() }
        let onPage = await live.nodes { $0.shows("1 of 2") }
        try #require(onPage.shows("1 of 2") && !onPage.shows("Book the room"),
                     "the page never showed:\n\(onPage.map(\.description).joined(separator: "\n"))")
        home.request += 1
        let listed = await live.nodes { $0.shows("Book the room") }
        let dump = listed.map(\.description).joined(separator: "\n")
        #expect(listed.shows("Book the room"), "the list never came back:\n\(dump)")
        #expect(!listed.contains { $0.label == "Previous action item" }, "the page is still up:\n\(dump)")
    }
}
