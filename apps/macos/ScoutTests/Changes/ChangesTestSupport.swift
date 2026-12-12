import Foundation
@testable import Scout

/// A `ChangesService` already loaded with the three contract fixtures, for view tests.
@MainActor
enum LoadedChangesService {
    /// `changesJSON` replaces the changes fixture (for a variant of it).
    static func make(changesJSON: String? = nil) async throws -> ChangesService {
        let runner = RuleBasedRunner()
        func fixture(_ name: String) throws -> String {
            String(decoding: try ChangesContractTests.data(name), as: UTF8.self)
        }
        let changes = try changesJSON ?? fixture("changes")
        runner.on(tool: "scoutctl", prefix: ["changes", "snapshot"],
                  stdout: try snapshotJSON(changes: changes, engagement: fixture("engagement"), digest: fixture("changes-digest")))
        let service = ChangesService(
            scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, runner: runner,
            logsDirectory: URL(fileURLWithPath: "/tmp/nonexistent-\(UUID().uuidString)"),
            pendingDirectory: URL(fileURLWithPath: "/tmp/nonexistent-\(UUID().uuidString)"),
            fileEvents: NoopFS(), clock: FixedClock(date: Date(timeIntervalSince1970: 1_800_000_000)))
        await service.refresh()
        return service
    }

    /// `scoutctl changes snapshot --json` as the engine writes it: the three documents under one object.
    nonisolated static func snapshotJSON(changes: String, engagement: String, digest: String, schema: Int = 1) -> String {
        #"{"schema_version": \#(schema), "changes": \#(changes), "engagement": \#(engagement), "digest": \#(digest)}"#
    }

    /// An engine from before `changes snapshot`: Click's usage error, so the service reads the three documents.
    nonisolated static func oldEngine(_ runner: RuleBasedRunner) {
        runner.on(tool: "scoutctl", prefix: ["changes", "snapshot"], stderr: "Error: No such command 'snapshot'.", exit: 2)
    }

    /// A decisions object that runs nothing (no engine).
    static func decisions() -> ChangesDecisions {
        ChangesDecisions(runner: RuleBasedRunner(), scoutctl: { nil })
    }
}
