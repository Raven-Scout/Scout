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
}
