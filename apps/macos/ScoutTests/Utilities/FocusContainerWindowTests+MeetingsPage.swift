import AppKit
import SwiftUI
import Testing
@testable import Scout

/// The Meetings page's list with real keys in one in-process window: a row opens its meeting page on the page's
/// own stack, and Esc brings the list back with the keys and the cursor on that row. A temporary vault only.
extension FocusContainerWindowTests {
    private func listDump(_ nodes: [AccessibilityTree.Node]) -> String {
        nodes.map { "\($0.description) \($0.frame)" }.joined(separator: "\n")
    }

    @Test("a Meetings row opens its meeting page, and Esc returns to the list with the cursor on that row")
    func aRowOpensItsMeetingAndEscReturns() async throws {
        try await KeyWindowGate.run {
            let now = ActionItemsDay.today()
            let today = ActionItemsDay.stem(for: now)
            let vault = try SmokeVault()
            defer { vault.tearDown() }
            let path = "knowledge-base/work/meetings/platform-standup/\(today).md"
            let url = vault.root.appendingPathComponent(path)
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try Data(MeetingFileTests.template.utf8).write(to: url)
            await vault.state.knowledgeBaseService.reparseAndWait()
            let view = MeetingsView(scoutDirectory: vault.state.scoutDirectory, homeRequest: 0, now: { now })
                .environmentObject(vault.state.actionItemsDocumentService)
                .environmentObject(vault.state.vaultUndo)
                .environmentObject(vault.state.knowledgeBaseService)
                .environmentObject(vault.state.knowledgeBaseWriterBox)
            let window = try await open(view, width: 1100, height: 700)
            defer { window.close() }
            let host = try #require(window.contentView)
            let rowID = MeetingsView.rowIdentifier(.today, path: path)
            func read(until condition: ([AccessibilityTree.Node]) -> Bool) async throws -> [AccessibilityTree.Node] {
                var nodes: [AccessibilityTree.Node] = []
                for _ in 0..<30 {
                    nodes = await AccessibilityTree.nodes(in: host)
                    if condition(nodes) { break }
                    try await settle(100)
                }
                return nodes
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
            #expect(window.firstResponder is DSFocusSinkView,
                    "the keys are on \(window.firstResponder.map { String(describing: type(of: $0)) } ?? "nothing")")
            #expect(row.isSelected, "the row is not the cursor row:\n\(listDump(settled))")
        }
    }
}
