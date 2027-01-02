//
//  ContractFixturesTests.swift
//  ScoutTests
//
//  The engine's contract fixtures (`plugin/engine/tests/fixtures/contract/`)
//  are the only copies. The test target bundles that folder through its
//  ContractFixtures group, so `Bundle(for: FixtureAnchor.self)` finds them by
//  name and there is nothing under `ScoutTests/Fixtures/` to copy or re-pin
//  when a contract changes (#944).
//

import Testing
import Foundation

@Suite("Contract fixtures come from the engine's canonical folder")
struct ContractFixturesTests {
    /// Every contract fixture the app's tests read. Before #944 each had a byte
    /// copy under ScoutTests/Fixtures/; keep this list in step with the tests.
    static let appReads = [
        "changes-digest.json", "changes.json", "claude-auth.json", "connector-alerts.json",
        "delegate-status.json", "doctor-run-health.json", "engagement.json", "first-look.json", "inbox-review.json",
        "kb-undo.json", "lab-list-detached.json", "lab-list.json", "lab-thread.json", "parser-corpus.json",
        "protection-status.json", "research-review.json", "resolve-prompt.json", "run-ledger.json",
        "run-progress.alive", "telemetry-status.json", "topic-board-files.json",
        "usage-summary.json",
    ]

    /// `plugin/engine/tests/fixtures/contract/` in the checkout this test was built from.
    static let canonicalFolder = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent()  // ScoutTests
        .deletingLastPathComponent()  // apps/macos
        .deletingLastPathComponent()  // apps
        .deletingLastPathComponent()  // repo root
        .appendingPathComponent("plugin/engine/tests/fixtures/contract", isDirectory: true)

    static func bundled(_ name: String) -> URL? {
        let file = name as NSString
        return Bundle(for: FixtureAnchor.self).url(forResource: file.deletingPathExtension, withExtension: file.pathExtension)
    }

    @Test("the bundled fixture is the canonical file, byte for byte", arguments: appReads)
    func bundledFixtureIsCanonical(_ name: String) throws {
        let bundled = try #require(Self.bundled(name), "\(name) is not in the test bundle")
        let canonical = Self.canonicalFolder.appendingPathComponent(name)
        #expect(try Data(contentsOf: bundled) == Data(contentsOf: canonical), "\(name) differs from \(canonical.path)")
    }

    @Test("every canonical fixture is bundled, so a new one needs no project edit")
    func everyCanonicalFixtureIsBundled() throws {
        let names = try FileManager.default.contentsOfDirectory(atPath: Self.canonicalFolder.path)
            .filter { !$0.hasPrefix(".") }
        #expect(Set(Self.appReads).isSubset(of: names), "a fixture the app reads left the canonical folder")
        for name in names {
            #expect(Self.bundled(name) != nil, "\(name) is in the canonical folder but not in the test bundle")
        }
    }
}
