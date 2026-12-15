import AppKit
import Combine
import SwiftUI
import Testing
@testable import Scout

/// What asks the Meetings page to close its pages, as the sidebar does: `request` bumps its `homeRequest`.
@MainActor
private final class HomeRequests: ObservableObject {
    @Published var request = 0
}

/// The Meetings page with its `homeRequest` from `requests`: the same view, its stack kept, as the request moves.
private struct MeetingsHost: View {
    @ObservedObject var requests: HomeRequests
    let scoutDirectory: URL
    let route: BriefingRoute?
    let now: Date

    var body: some View {
        MeetingsView(scoutDirectory: scoutDirectory, startingRoute: route, homeRequest: requests.request,
                     now: { [now] in now })
    }
}

/// The Meetings page's list with real keys in one in-process window: a row opens its meeting page on the page's
/// own stack, and Esc brings the list back with the keys and the cursor on that row. A temporary vault only.
extension FocusContainerWindowTests {
    private func listDump(_ nodes: [AccessibilityTree.Node]) -> String {
        nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
    }

    /// A temporary vault with today's platform-standup meeting file; its path.
    private func meetingsVault(today: String) async throws -> (SmokeVault, String) {
        let vault = try SmokeVault()
        let path = "knowledge-base/work/meetings/platform-standup/\(today).md"
        let url = vault.root.appendingPathComponent(path)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(MeetingFileTests.template.utf8).write(to: url)
        await vault.state.knowledgeBaseService.reparseAndWait()
        return (vault, path)
    }

    /// The window's nodes, read until `condition` holds (3 s at most).
    private func read(_ host: NSView, until condition: ([AccessibilityTree.Node]) -> Bool) async throws
        -> [AccessibilityTree.Node] {
        var nodes: [AccessibilityTree.Node] = []
        for _ in 0..<30 {
            nodes = await AccessibilityTree.nodes(in: host)
            if condition(nodes) { break }
            try await settle(100)
        }
        return nodes
    }

    @Test("a Meetings row opens its meeting page, and Esc returns to the list with the cursor on that row")
    func aRowOpensItsMeetingAndEscReturns() async throws {
        try await KeyWindowGate.run {
            let now = ActionItemsDay.today()
            let today = ActionItemsDay.stem(for: now)
            let (vault, path) = try await meetingsVault(today: today)
            defer { vault.tearDown() }
            let view = MeetingsView(scoutDirectory: vault.state.scoutDirectory, homeRequest: 0, now: { now })
                .environmentObject(vault.state.vaultUndo)
                .environmentObject(vault.state.knowledgeBaseService)
                .environmentObject(vault.state.knowledgeBaseWriterBox)
            let window = try await open(view, width: 1100, height: 700)
            defer { window.close() }
            let host = try #require(window.contentView)
            let rowID = MeetingsView.rowIdentifier(.today, path: path)
            func read(until condition: ([AccessibilityTree.Node]) -> Bool) async throws -> [AccessibilityTree.Node] {
                try await self.read(host, until: condition)
            }
            let list = try await read { $0.element(rowID) != nil }
            try #require(list.element(rowID) != nil, "no row:\n\(listDump(list))")
            let pressed = await AccessibilityTree.press(rowID, in: host)
            try #require(pressed, "the row offered no press")
            let page = try await read { $0.shows("Suggested Talking Points") }
            #expect(page.shows("Suggested Talking Points"), "the meeting page did not open:\n\(listDump(page))")
            #expect(page.contains { $0.role == "AXButton" && $0.label == "Meetings" }, "\(listDump(page))")
            #expect(page.element(rowID) == nil, "the list shows under the page:\n\(listDump(page))")
            // The page takes the keys a turn after it appears; then Esc goes Back.
            try await settle(400)
            WindowEvents.press(Self.escape, in: window)
            let back = try await read { $0.element(rowID) != nil }
            try #require(back.element(rowID) != nil, "the list did not come back:\n\(listDump(back))")
            #expect(!back.shows("Suggested Talking Points"), "the page is still up:\n\(listDump(back))")
            let settled = try await read { $0.element(rowID)?.isSelected == true }
            let row = try #require(settled.element(rowID))
            // The list's own sink holds the keys: the sink behind the list's scroll area, which holds the row
            // and not the page's header above it.
            let sink = try #require(window.firstResponder as? DSFocusSinkView,
                                    "the keys are on \(window.firstResponder.map { String(describing: type(of: $0)) } ?? "nothing")")
            #expect(sink.window === window, "the keys are on a sink that left the window")
            let area = window.convertToScreen(sink.convert(sink.bounds, to: nil))
            #expect(area.contains(CGPoint(x: row.frame.midX, y: row.frame.midY)),
                    "the sink \(area) is not the list's, around the row \(row.frame)")
            let heading = try #require(settled.first { $0.role == "AXHeading" && $0.label == "Meetings" },
                                       "\(listDump(settled))")
            #expect(!area.contains(CGPoint(x: heading.frame.midX, y: heading.frame.midY)),
                    "the sink \(area) spans the page header \(heading.frame)")
            #expect(row.isSelected, "the row is not the cursor row:\n\(listDump(settled))")
        }
    }

    @Test("asking for Meetings again closes its open meeting page back to the list")
    func aHomeRequestClosesTheMeetingPage() async throws {
        try await KeyWindowGate.run {
            let now = ActionItemsDay.today()
            let today = ActionItemsDay.stem(for: now)
            let (vault, path) = try await meetingsVault(today: today)
            defer { vault.tearDown() }
            let requests = HomeRequests()
            let ref = MeetingRef(target: path, name: "Platform standup", time: nil, status: nil)
            let view = MeetingsHost(requests: requests, scoutDirectory: vault.state.scoutDirectory,
                                    route: .meeting(ref), now: now)
                .environmentObject(vault.state.vaultUndo)
                .environmentObject(vault.state.knowledgeBaseService)
                .environmentObject(vault.state.knowledgeBaseWriterBox)
            let window = try await open(view, width: 1100, height: 700)
            defer { window.close() }
            let host = try #require(window.contentView)
            let rowID = MeetingsView.rowIdentifier(.today, path: path)
            let page = try await read(host) { $0.shows("Suggested Talking Points") }
            try #require(page.shows("Suggested Talking Points"), "the meeting page did not open:\n\(listDump(page))")
            requests.request += 1
            let list = try await read(host) { $0.element(rowID) != nil && !$0.shows("Suggested Talking Points") }
            #expect(list.element(rowID) != nil, "the list did not come back:\n\(listDump(list))")
            #expect(!list.shows("Suggested Talking Points"), "the page is still up:\n\(listDump(list))")
        }
    }
}
