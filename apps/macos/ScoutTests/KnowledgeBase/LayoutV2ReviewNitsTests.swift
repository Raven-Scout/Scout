import Foundation
import Testing
@testable import Scout

/// The four nits of the review of #1002 (2026-12-10): the app's layout v2 support keyed on what it found on
/// disk where the layout version or the space registry says more.
struct LayoutV2ReviewNitsTests {
    private static func vault(_ files: [String: String], dirs: [String] = []) throws -> URL {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent("LayoutV2Nits-\(UUID().uuidString)")
        for dir in dirs {
            try FileManager.default.createDirectory(at: root.appendingPathComponent(dir), withIntermediateDirectories: true)
        }
        for (file, text) in files {
            let url = root.appendingPathComponent(file)
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
            try text.write(to: url, atomically: true, encoding: .utf8)
        }
        return root
    }

    @Test("a fresh v2 vault with no space folder yet is still grouped as v2")
    func aV2VaultWithoutSpacesIsV2() {
        #expect(KBTreeGrouping.recordsTitle(spaces: [], v2: true) == KBTreeGrouping.scoutWideTitle)
        #expect(KBTreeGrouping.recordsTitle(spaces: [], v2: false) == KBTreeGrouping.recordsTitle)
        #expect(KBTreeGrouping.order(ofFolder: "knowledge-base/organizations", spaces: [], v2: true) == 12)
        #expect(KBTreeGrouping.order(ofFolder: "knowledge-base/organizations", spaces: [], v2: false) == nil)
        // Callers with only the spaces keep the old reading.
        #expect(KBTreeGrouping.recordsTitle(spaces: ["work"]) == KBTreeGrouping.scoutWideTitle)
        #expect(KBTreeGrouping.recordsTitle(spaces: []) == KBTreeGrouping.recordsTitle)
    }

    @Test("an unregistered folder that looks like a space isn't one when the registry is readable")
    func registeredSpacesWin() throws {
        let config = """
        user:
          name: Alex
        spaces:
          - key: work
            default: true
          - key: personal  # mine
            visibility: private
        privacy: {}
        """
        let v2 = try Self.vault(
            ["scout-config.yaml": config, "scout/brain/SKILL.md": "x",
             "knowledge-base/work/projects/the-demo/the-demo.md": "x",
             "knowledge-base/archive/projects/old.md": "x"],
            dirs: ["knowledge-base/personal"])
        defer { try? FileManager.default.removeItem(at: v2) }
        #expect(VaultLayout.registeredSpaces(of: v2) == ["work", "personal"])
        // personal is registered though it holds no per-space folder yet; archive isn't registered.
        #expect(VaultLayout.spaces(of: v2) == ["work", "personal"])
    }

    @Test("without a readable registry the spaces are still found on disk")
    func diskFallback() throws {
        let v2 = try Self.vault(
            ["scout-config.yaml": "spaces: [{key: work, default: true}]\n", "scout/brain/SKILL.md": "x",
             "knowledge-base/work/projects/p.md": "x", "knowledge-base/notes/a.md": "x"])
        defer { try? FileManager.default.removeItem(at: v2) }
        #expect(VaultLayout.registeredSpaces(of: v2) == nil)
        #expect(VaultLayout.spaces(of: v2) == ["work"])
    }

    @Test("on layout v1 a hub resolves by its name first, as before layout v2")
    func v1QuickLinksAreStemFirst() {
        // A v1 vault with a projects index at the default space's v2 path by chance, and the real hub elsewhere.
        let present: Set<String> = ["knowledge-base/work/projects/projects.md", "knowledge-base/projects/projects.md"]
        let byStem = ["projects": "knowledge-base/projects/projects.md"]
        let v1 = KBOverviewView.presentQuickLinks(present: present, v2: false, resolve: { byStem[$0] })
        #expect(v1.map(\.path) == ["knowledge-base/projects/projects.md"])
        let v2 = KBOverviewView.presentQuickLinks(present: present, v2: true, resolve: { byStem[$0] })
        #expect(v2.map(\.path) == ["knowledge-base/work/projects/projects.md"])
    }
}
