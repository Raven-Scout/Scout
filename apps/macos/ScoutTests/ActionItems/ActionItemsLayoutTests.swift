import Foundation
import SwiftUI
import Testing
@testable import Scout

@MainActor
@Suite("Action Items layout")
struct ActionItemsLayoutTests {
    @Test func aBindingWritesThroughUpdate() throws {
        let vault = FileManager.default.temporaryDirectory.appendingPathComponent("bind-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: vault, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: vault) }
        let service = DisplayProfileService(scoutDirectory: vault, fileEvents: InjectableFS())
        service.binding(\.fields.comments).wrappedValue = true
        #expect(service.profile.actionItems.fields.comments)
        #expect(FileManager.default.fileExists(atPath: service.fileURL.path))
    }

    /// The View menu shows only what applies in the current mode
    /// (Raven-Scout/Scout#347 §2.3). Topics has its own order, grouping and
    /// fixed-height rows, and doesn't read the card fields yet, so it gets none.
    @Test(arguments: [
        (ActionItemsViewMode.list, [ActionItemsDisplayMenu.Option.sort, .group, .density, .fields]),
        (.board, [.sort, .density, .fields]),
        (.topics, []),
    ])
    func theViewMenuFollowsTheMode(_ mode: ActionItemsViewMode, _ options: [ActionItemsDisplayMenu.Option]) {
        #expect(ActionItemsDisplayMenu.options(for: mode) == options)
    }
}
