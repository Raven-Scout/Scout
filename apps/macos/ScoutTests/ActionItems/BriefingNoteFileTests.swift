import Foundation
import Testing
@testable import Scout

@Suite("Briefing note file")
struct BriefingNoteFileTests {
    private func vault() throws -> URL {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        return root
    }

    @Test func readsMarkdownWithAliasHeadingAndOptionalSuffix() throws {
        let root = try vault()
        defer { try? FileManager.default.removeItem(at: root) }
        let url = root.appendingPathComponent("XI7391.md")
        try "Waiting on Sam".write(to: url, atomically: true, encoding: .utf8)
        let modified = Date(timeIntervalSince1970: 1_796_688_000)
        try FileManager.default.setAttributes([.modificationDate: modified], ofItemAtPath: url.path)
        for target in ["XI7391", "XI7391.md", "XI7391#Context|why", "XI7391.md|why"] {
            #expect(BriefingNoteFile.read(target: target, scoutDirectory: root)
                    == .found(.init(path: "XI7391.md", text: "Waiting on Sam", modified: modified)))
        }
    }

    @Test func missingNoteSaysNotFound() throws {
        let root = try vault()
        defer { try? FileManager.default.removeItem(at: root) }
        #expect(BriefingNoteFile.read(target: "missing", scoutDirectory: root) == .missing)
        #expect(BriefingNoteFile.readWithPath(target: "missing", scoutDirectory: root).path == "missing.md")
    }

    @Test func existingUnreadableNoteIsNotMissing() throws {
        let root = try vault()
        defer { try? FileManager.default.removeItem(at: root) }
        try Data([0xff, 0xfe, 0xff]).write(to: root.appendingPathComponent("XI7391.md"))
        #expect(BriefingNoteFile.read(target: "XI7391", scoutDirectory: root) == .unreadable)
    }

    @Test func escapingPathsAreRefused() throws {
        let parent = try vault()
        defer { try? FileManager.default.removeItem(at: parent) }
        let root = parent.appendingPathComponent("vault")
        let sibling = parent.appendingPathComponent("vault-other")
        for directory in [root, sibling] {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        }
        let outside = sibling.appendingPathComponent("outside.md")
        try "Private text".write(to: outside, atomically: true, encoding: .utf8)
        try FileManager.default.createSymbolicLink(at: root.appendingPathComponent("XI7391.md"),
                                                  withDestinationURL: outside)
        for target in ["../outside.md", outside.path, "XI7391", "safe/../XI7391"] {
            #expect(BriefingNoteFile.read(target: target, scoutDirectory: root) == .refused)
        }
    }

    @Test func requiresRegularMarkdownAndAllowsResolvedVaultRoot() throws {
        let parent = try vault()
        defer { try? FileManager.default.removeItem(at: parent) }
        let root = parent.appendingPathComponent("vault")
        try FileManager.default.createDirectory(at: root.appendingPathComponent("directory.md"),
                                                withIntermediateDirectories: true)
        try "Sam".write(to: root.appendingPathComponent("XI7391.md"), atomically: true, encoding: .utf8)
        try "Sam".write(to: root.appendingPathComponent("note.txt"), atomically: true, encoding: .utf8)
        let link = parent.appendingPathComponent("linked-vault")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: root)
        #expect(BriefingNoteFile.read(target: "directory.md", scoutDirectory: root) == .refused)
        #expect(BriefingNoteFile.read(target: "note.txt", scoutDirectory: root) == .refused)
        guard case .found(let file) = BriefingNoteFile.read(target: "XI7391", scoutDirectory: link) else {
            Issue.record("a symlinked vault root did not resolve")
            return
        }
        #expect(file.text == "Sam")
    }
}
