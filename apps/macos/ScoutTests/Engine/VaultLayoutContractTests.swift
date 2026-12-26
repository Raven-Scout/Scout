import Foundation
import Testing
@testable import Scout

/// Layout v2 (ADR 0011): every vault path the app hardcodes (`VaultLayout`) equals what the engine publishes in
/// `scoutctl vault layout --json`. The app doesn't call the command yet; this keeps its constants from drifting.
///
/// `vault-layout.json` is a byte copy of the engine's generated
/// `plugin/engine/tests/fixtures/contract/vault-layout.json` (root CLAUDE.md). When it is regenerated, check the
/// pins below still hold.
@Suite("Vault layout contract")
struct VaultLayoutContractTests {
    private final class FixtureAnchor {}

    private static func fixture() throws -> [String: Any] {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "vault-layout", withExtension: "json"))
        let object = try JSONSerialization.jsonObject(with: Data(contentsOf: url))
        return try #require(object as? [String: Any])
    }

    private static func paths() throws -> [String: String] {
        try #require(try fixture()["paths"] as? [String: String])
    }

    @Test func theFixtureIsLayoutVersionTwo() throws {
        let doc = try Self.fixture()
        #expect(doc["schema_version"] as? Int == 1)
        #expect(doc["layout_version"] as? Int == 2)
    }

    @Test func everyHardcodedPathMatchesTheEngine() throws {
        let p = try Self.paths()
        #expect(p["brain_dir"] == VaultLayout.brainDir)
        #expect(p["scripts_dir"] == VaultLayout.scriptsDir)
        #expect(p["records_dir"] == VaultLayout.recordsDir)
        #expect(p["wishlist_dir"] == VaultLayout.wishlistDir)
        #expect(p["mistake_audit"] == VaultLayout.mistakeAudit)
        #expect(p["knowledge_base"] == VaultLayout.knowledgeBase)
        #expect(p["people_index"] == VaultLayout.peopleIndex)
        #expect(p["meetings_registry"] == VaultLayout.meetingsRegistry)
        #expect(p["review_queue"] == VaultLayout.reviewQueue)
        #expect(p["lab_dir"] == VaultLayout.labDir)
        #expect(p["action_items_dir"] == VaultLayout.actionItemsDir)
        #expect(p["action_items_archive_dir"] == VaultLayout.actionItemsArchiveDir)
        #expect(p["context_notes_dir"] == VaultLayout.contextNotesDir)
        #expect(p["inbox"] == VaultLayout.inbox)
        #expect(p["answers_inbox"] == VaultLayout.answersInbox)
        #expect(p["inbox_dir"] == VaultLayout.inboxDir)
    }

    @Test func theSpaceFoldersAndReservedNamesMatchTheEngine() throws {
        let doc = try Self.fixture()
        let spacePaths = try #require(doc["space_paths"] as? [String: String])
        #expect(Set(spacePaths.keys).subtracting(["root"]) == VaultLayout.spaceKinds)
        for kind in VaultLayout.spaceKinds {
            #expect(spacePaths[kind] == "\(VaultLayout.knowledgeBase)/{space}/\(kind)")
        }
        let reserved = try #require(doc["reserved_space_keys"] as? [String])
        #expect(Set(reserved) == VaultLayout.reservedSpaceKeys)
        // The Lab is Scout-wide, and no registered space is a reserved name.
        #expect(VaultLayout.reservedSpaceKeys.contains((VaultLayout.labDir as NSString).lastPathComponent))
        let spaces = try #require(doc["spaces"] as? [[String: Any]])
        #expect(spaces.allSatisfy { !VaultLayout.reservedSpaceKeys.contains($0["key"] as? String ?? "") })
    }

    // MARK: - What a vault has on disk

    private static func vault(_ files: [String], dirs: [String] = []) throws -> URL {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("VaultLayout-\(UUID().uuidString)")
        for dir in dirs {
            try FileManager.default.createDirectory(at: root.appendingPathComponent(dir), withIntermediateDirectories: true)
        }
        for file in files {
            let url = root.appendingPathComponent(file)
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try "x".write(to: url, atomically: true, encoding: .utf8)
        }
        return root
    }

    /// The engine's `layout_version` rule (`test_detection_is_from_disk`).
    @Test func theLayoutVersionIsReadFromDisk() throws {
        let fm = FileManager.default
        let v1 = try Self.vault(["SKILL.md", "knowledge-base/projects/the-demo.md"])
        let v2 = try Self.vault(["scout/brain/SKILL.md"])
        let fresh = try Self.vault([], dirs: ["scout/brain"])
        let stray = try Self.vault(["scout/brain/SKILL.md", "SKILL.md"])
        let halfMoved = try Self.vault(["SKILL.md"], dirs: ["scout/brain"])
        let linked = try Self.vault(["scout/brain/SKILL.md"])
        try fm.createSymbolicLink(atPath: linked.appendingPathComponent("SKILL.md").path,
                                  withDestinationPath: "scout/brain/SKILL.md")
        defer { for v in [v1, v2, fresh, stray, halfMoved, linked] { try? fm.removeItem(at: v) } }
        #expect(VaultLayout.version(of: v1) == 1)
        #expect(VaultLayout.version(of: v2) == 2)
        #expect(VaultLayout.version(of: fresh) == 2)
        // A real root SKILL.md beside a real one in scout/brain is a stray; without one in scout/brain it is v1.
        #expect(VaultLayout.version(of: stray) == 2)
        #expect(VaultLayout.version(of: halfMoved) == 1)
        // A compatibility link at the root is not a root SKILL.md.
        #expect(VaultLayout.version(of: linked) == 2)
        #expect(VaultLayout.version(of: fm.temporaryDirectory.appendingPathComponent("no-such-vault-\(UUID().uuidString)")) == 1)
    }

    @Test func theSpacesAreTheUnreservedFoldersHoldingAPerSpaceFolder() throws {
        let v2 = try Self.vault(
            ["scout/brain/SKILL.md", "knowledge-base/people/alex.md", "knowledge-base/lab/projects/lab.md",
             "knowledge-base/Work/projects/the-demo/the-demo.md", "knowledge-base/personal/topics/a-topic.md",
             "knowledge-base/field-notes/a-note.md", "knowledge-base/work.md"],
            dirs: ["knowledge-base/home/meetings", "knowledge-base/.hidden/projects"])
        let v1 = try Self.vault(["SKILL.md", "knowledge-base/archive/projects/old-demo.md"])
        defer { try? FileManager.default.removeItem(at: v2); try? FileManager.default.removeItem(at: v1) }
        // Lowercased; the Lab and people are Scout-wide whatever is inside them; a folder with no per-space
        // folder is not a space.
        #expect(VaultLayout.spaces(of: v2) == ["work", "personal", "home"])
        // Layout v1 has no spaces, whatever its folders look like.
        #expect(VaultLayout.spaces(of: v1).isEmpty)
    }

    @Test func theDefaultSpaceAndItsProjectsIndexMatchTheEngine() throws {
        let doc = try Self.fixture()
        let spaces = try #require(doc["spaces"] as? [[String: Any]])
        let def = try #require(spaces.first { $0["default"] as? Bool == true })
        #expect(def["key"] as? String == VaultLayout.defaultSpace)
        let spacePaths = try #require(doc["space_paths"] as? [String: String])
        let projects = try #require(spacePaths["projects"]).replacingOccurrences(of: "{space}", with: VaultLayout.defaultSpace)
        #expect(VaultLayout.defaultProjectsIndex == projects + "/projects.md")
        #expect(spacePaths["meetings"] == VaultLayout.spaceMeetingsDir)
    }
}
