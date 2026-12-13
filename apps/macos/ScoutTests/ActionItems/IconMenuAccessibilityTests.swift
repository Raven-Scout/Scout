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
        let view = TaskActionsView(
            task: SmokeFixtures.task(), kind: .urgent, displayedDate: SmokeFixtures.day,
            scoutDirectory: URL(fileURLWithPath: "/tmp/scout"), onOp: { _ in })
        let nodes = await AccessibilityTree.nodes(of: view, size: CGSize(width: 700, height: 120))
        // A menu button on macOS 26 and 27, a pop-up button on macOS 15.
        let menus = nodes.filter { ["AXMenuButton", "AXPopUpButton"].contains($0.role) }.map(\.label)
        #expect(menus.contains("More ways to launch in Claude"), "\(nodes)")
        #expect(menus.contains("Copy format"), "\(nodes)")
        #expect(!menus.contains { $0.localizedCaseInsensitiveContains("down") }, "\(nodes)")
    }
}
