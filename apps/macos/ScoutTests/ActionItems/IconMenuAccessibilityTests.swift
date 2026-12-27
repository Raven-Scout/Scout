import SwiftUI
import Testing
@testable import Scout

/// An icon-only menu is named by its icon-only `Label`'s title, which a menu
/// button reports as its `AXTitle`. On macOS 27 an `.accessibilityLabel` on
/// such a menu left it reading its symbol's own name ("More", "Go down")
/// (#1024), so these menus no longer use the modifier.
@MainActor
@Suite("Icon-only menus: what VoiceOver reads", .serialized)
struct IconMenuAccessibilityTests {

    @Test("an action item's launch and copy-format menus are named, not read by their chevrons")
    func taskActionMenusAreNamed() async {
        // The action item page's actions hold the copy-format menu; the launch menu is the split control
        // a Board card and a Health card show.
        let view = VStack {
            TaskActionsView(
                task: SmokeFixtures.task(), kind: .urgent, displayedDate: SmokeFixtures.day,
                scoutDirectory: URL(fileURLWithPath: "/tmp/scout"), onOp: { _ in }, snoozeShown: .constant(false))
            LaunchClaudeMenu(task: SmokeFixtures.task(), scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                             launchError: .constant(nil))
        }
        let nodes = await AccessibilityTree.nodes(of: view, size: CGSize(width: 700, height: 200))
        // A menu button on macOS 26 and 27, a pop-up button on macOS 15.
        let menus = nodes.filter { ["AXMenuButton", "AXPopUpButton"].contains($0.role) }.map(\.label)
        #expect(menus.contains("More ways to launch in Claude"), "\(nodes)")
        #expect(menus.contains("Copy format"), "\(nodes)")
        #expect(!menus.contains { $0.localizedCaseInsensitiveContains("down") }, "\(nodes)")
    }

    @Test("a Lab thread's ⋯ menu is named for its thread, not read as its symbol")
    func labThreadMenuIsNamed() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "lab-thread", withExtension: "json"))
        var doc = try LabDecode.thread(Data(contentsOf: url))
        // An active thread's pause and close sit in the ⋯ menu.
        doc.status = "active"
        let lab = LabService(scoutctl: { URL(fileURLWithPath: "/usr/bin/false") }, argumentsPrefix: [],
                             runner: StubRunner(result: ProcessResult(exitCode: 1, stdout: Data(), stderr: Data())),
                             vault: vault.root, fileEvents: NoopFS())
        let view = LabThreadView(slug: doc.slug, initialPhase: .loaded(doc))
            .environmentObject(lab).environmentObject(vault.state)
        let nodes = await AccessibilityTree.nodes(of: view)
        let menus = nodes.filter { ["AXMenuButton", "AXPopUpButton"].contains($0.role) }.map(\.label)
        #expect(menus.contains("\(LabThreadCopy.more) for \(doc.title)"), "\(nodes)")
        #expect(!menus.contains { $0.localizedCaseInsensitiveContains("ellipsis") }, "\(nodes)")
    }
}
