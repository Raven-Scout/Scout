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
    /// Gregorian in the machine's zone: the day files are named in it (`ActionItemsDay`).
    private static let calendar: Calendar = {
        var c = Calendar(identifier: .gregorian)
        c.timeZone = .current
        return c
    }()
    private static let replyToPriya = ActionItemKey(tag: "XI7391", subject: "Reply to Priya", place: 0)

    private func vault(_ text: String = day, alsoYesterday: Bool = false) async throws -> SmokeVault {
        let vault = try SmokeVault()
        let today = ActionItemsDay.today()
        var days = [today]
        if alsoYesterday { days.append(Self.yesterday) }
        for day in days {
            try text.write(to: vault.state.actionItemsDirectory
                .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: day)).md"),
                           atomically: true, encoding: .utf8)
        }
        await vault.state.actionItemsDocumentService.load(date: today)
        return vault
    }

    private func view(_ vault: SmokeVault, route: BriefingRoute?, writes: ActionItemWrites? = nil,
                      startingOn: Date? = nil, now: Date? = nil) -> some View {
        ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                        actionItemsDirectory: vault.state.actionItemsDirectory,
                        startingOn: startingOn, startingRoute: route, writes: writes,
                        now: { now ?? ActionItemsDay.today() })
            .environment(\.locale, Locale(identifier: "en_US"))
            .environment(\.calendar, Self.calendar)
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(vault.state.actionItemsWriterBox)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
    }

    private func nodes(_ vault: SmokeVault, route: BriefingRoute?, startingOn: Date? = nil,
                       now: Date? = nil) async -> [AccessibilityTree.Node] {
        await AccessibilityTree.nodes(of: view(vault, route: route, startingOn: startingOn, now: now),
                                      size: CGSize(width: 1280, height: 860))
    }

    // MARK: The action item page

    /// Today's file with one open action item that has a context note, and one done.
    private static let pageDay =
        "# Day\n\n## 🔴 Urgent\n- [ ] [#XI7391] Reply to Priya\n\n## ✅ Done\n- [x] [#IOTA] Book the room\n"
    private static let bookTheRoom = ActionItemKey(tag: "IOTA", subject: "Book the room", place: 0)
    private static let yesterday = Calendar.current.date(byAdding: .day, value: -1, to: ActionItemsDay.today())!

    private func pageVault(alsoYesterday: Bool = false) async throws -> SmokeVault {
        let vault = try await vault(Self.pageDay, alsoYesterday: alsoYesterday)
        let context = vault.root.appendingPathComponent("action-items/context")
        try FileManager.default.createDirectory(at: context, withIntermediateDirectories: true)
        try "---\nupdated: 2026-12-08\n---\nWaiting on [[people/sam]] for the numbers.\n"
            .write(to: context.appendingPathComponent("XI7391.md"), atomically: true, encoding: .utf8)
        return vault
    }

    /// A button by its title: the label is the title, or starts with it and a keycap.
    private func button(_ title: String, in nodes: [AccessibilityTree.Node]) -> AccessibilityTree.Node? {
        nodes.first { $0.role == "AXButton" && ($0.label == title || $0.label.hasPrefix(title + " ")) }
    }

    @Test func todaysItemPageCanBeActedOn() async throws {
        let vault = try await pageVault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .item(Self.replyToPriya))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(button("Done", in: nodes)?.isEnabled == true, "\(dump)")
        for title in ["Snooze", "Start an agent session"] {
            #expect(button(title, in: nodes) != nil, "\(title) missing:\n\(dump)")
        }
        #expect(nodes.contains { $0.role == "AXButton" && $0.label.contains("Copy") }, "\(dump)")
        for text in ["Context note", "action-items/context/XI7391.md", "updated December 8, 2026", "Waiting on",
                     "Linked notes", "sam", "linked in the context note", "Details", "Priority"] {
            #expect(nodes.shows(text), "\(text) missing:\n\(dump)")
        }
        #expect(!nodes.shows("Read only"), "\(dump)")
    }

    @Test func anEarlierDaysItemPageIsReadOnly() async throws {
        let vault = try await pageVault(alsoYesterday: true); defer { vault.tearDown() }
        await vault.state.actionItemsDocumentService.load(date: Self.yesterday)
        let nodes = await nodes(vault, route: .item(Self.replyToPriya), startingOn: Self.yesterday)
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("Read only: this is "), "\(dump)")
        #expect(button("Open on today", in: nodes) != nil, "\(dump)")
        #expect(button("Done", in: nodes) == nil, "an earlier day offers Done:\n\(dump)")
        #expect(button("Snooze", in: nodes) == nil, "an earlier day offers Snooze:\n\(dump)")
    }

    @Test func aDoneItemPageOffersReopen() async throws {
        let vault = try await pageVault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .item(Self.bookTheRoom))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(button("Reopen", in: nodes)?.isEnabled == true, "\(dump)")
        #expect(button("Done", in: nodes) == nil, "\(dump)")
    }

    @Test func noContextNoteSaysSo() async throws {
        let vault = try await pageVault(); defer { vault.tearDown() }
        let nodes = await nodes(vault, route: .item(Self.bookTheRoom))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("This action item has no context note yet."), "\(dump)")
        #expect(!nodes.shows("Linked notes"), "\(dump)")
    }

    /// The day rule is read at render time from the clock the view is given: the same page on the same
    /// day is read only once the clock says it is the next day (review focus 2).
    @Test func theBarFollowsTheClock() async throws {
        let vault = try await pageVault(); defer { vault.tearDown() }
        let today = ActionItemsDay.today()
        let tomorrow = Calendar.current.date(byAdding: .day, value: 1, to: today)!
        let now = await nodes(vault, route: .item(Self.replyToPriya), startingOn: today, now: today)
        #expect(button("Done", in: now) != nil, "\(now.map(\.description).joined(separator: "\n"))")
        let later = await nodes(vault, route: .item(Self.replyToPriya), startingOn: today, now: tomorrow)
        let dump = later.map(\.description).joined(separator: "\n")
        #expect(later.shows("Read only: this is "), "\(dump)")
        #expect(button("Done", in: later) == nil, "\(dump)")
    }

    // MARK: The breadcrumb in a narrow window

    /// About the narrowest page the window allows (`MainWindowSize.minWidth`) beside the sidebar.
    private static let narrowWidth: CGFloat = 850
    private static let longTitle = Array(repeating: "Walk Sam through the rollout checklist", count: 6)
        .joined(separator: " and ")

    private func frameNodes(_ crumbs: [BriefingBreadcrumb.Crumb], pager: BriefingPager.Position?) async
        -> [AccessibilityTree.Node] {
        let frame = BriefingPageFrame(crumbs: crumbs, pager: pager, onBack: {}, onCrumb: { _ in },
                                      onPage: { _ in }) { Text("Body") }
        return await AccessibilityTree.nodes(of: frame, size: CGSize(width: Self.narrowWidth, height: 400))
    }

    /// The page's right edge, from Back's frame and the row's 32 pt inset.
    private func rightEdge(_ nodes: [AccessibilityTree.Node]) throws -> CGFloat {
        let back = try #require(nodes.first { $0.role == "AXButton" && $0.label == "Back" })
        try #require(back.frame != .zero, "no frames in this read")
        return back.frame.minX - 32 + Self.narrowWidth
    }

    @Test func aLongTitleTruncatesBeforeThePager() async throws {
        let crumbs = [BriefingBreadcrumb.Crumb(label: "Daily Briefing", target: .list),
                      .init(label: "Urgent", target: nil), .init(label: Self.longTitle, target: nil)]
        let pager = BriefingPager.Position(index: 0, count: 2, previous: nil, next: UUID())
        let nodes = await frameNodes(crumbs, pager: pager)
        let dump = nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
        let edge = try rightEdge(nodes)
        let next = try #require(nodes.first { $0.label == "Next action item" }, "\(dump)")
        #expect(next.frame.maxX <= edge + 1, "the pager is pushed past the window's edge:\n\(dump)")
    }

    /// An action item, then a note, then another note: two long link crumbs ask for more than the row has.
    @Test func longLinkCrumbsTruncateBeforeTheCurrentPage() async throws {
        let crumbs = [BriefingBreadcrumb.Crumb(label: "Daily Briefing", target: .list),
                      .init(label: "Urgent", target: nil), .init(label: Self.longTitle, target: .depth(0)),
                      .init(label: "Rollout " + Self.longTitle, target: .depth(1)),
                      .init(label: "sam", target: nil)]
        let nodes = await frameNodes(crumbs, pager: nil)
        let dump = nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
        let edge = try rightEdge(nodes)
        let sam = try #require(nodes.first { $0.label == "sam" || $0.value == "sam" }, "\(dump)")
        #expect(sam.frame.width > 0 && sam.frame.maxX <= edge + 1, "the current page is pushed off:\n\(dump)")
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
        #expect(nodes.shows("#NTX is not in today's file."), "\(dump)")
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
