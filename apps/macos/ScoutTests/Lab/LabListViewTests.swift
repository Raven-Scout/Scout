import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Scout

private func labFixture(_ name: String) throws -> Data {
    let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: name, withExtension: "json"))
    return try Data(contentsOf: url)
}

private let emptyLabList = Data(#"{"schema_version":1,"threads":[],"needs_you":{"proposals":0,"close_proposals":0}}"#.utf8)

@MainActor
@Suite("Lab list", .serialized)
struct LabListViewTests {

    @Test func copyIsPlain() {
        #expect(LabListCopy.subtitle == "Scout's research")
        #expect(LabListCopy.empty == "No research threads yet. Scout proposes some in its next research run.")
        #expect(LabListCopy.engineTooOld == "The Lab needs a newer Scout engine. Update Scout to see research threads.")
        #expect(LabListCopy.engineUnavailable == "The Lab appears once the Scout engine is ready.")
        #expect(LabListCopy.failed("lab lock busy") == "Couldn't read the lab: lab lock busy")
    }

    /// What the engine answers `lab list` with, and the availability that leaves.
    enum Answer: String, CaseIterable, CustomTestStringConvertible {
        case fixture, empty, engineTooOld, failed

        var testDescription: String { rawValue }

        func result() throws -> ProcessResult {
            switch self {
            case .fixture:
                return ProcessResult(exitCode: 0, stdout: try labFixture("lab-list"), stderr: Data())
            case .empty:
                return ProcessResult(exitCode: 0, stdout: emptyLabList, stderr: Data())
            case .engineTooOld:
                return ProcessResult(exitCode: 2, stdout: Data(),
                                     stderr: Data("Usage: scoutctl [OPTIONS] COMMAND\nError: No such command 'lab'.".utf8))
            case .failed:
                return ProcessResult(exitCode: 1, stdout: Data(), stderr: Data("Error: lab lock busy\n".utf8))
            }
        }

        var availability: LabAvailability {
            switch self {
            case .fixture, .empty: return .ready
            case .engineTooOld: return .engineTooOld
            case .failed: return .failed("Error: lab lock busy")
            }
        }
    }

    @Test("renders each availability", arguments: Answer.allCases)
    func rendersEachAvailability(_ answer: Answer) async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let lab = LabService(scoutctl: { URL(fileURLWithPath: "/usr/bin/scoutctl") }, argumentsPrefix: [],
                             runner: StubRunner(result: try answer.result()), vault: vault.root, fileEvents: NoopFS())
        await lab.refresh()
        #expect(lab.availability == answer.availability)
        for selection in [nil, "summary-drift"] as [String?] {
            ViewHost.render(
                LabListView(initialSelection: selection)
                    .environmentObject(lab)
                    .environmentObject(vault.state)
                    .environmentObject(vault.state.vaultUndo))
        }
    }

    @Test("renders while the engine is unavailable")
    func rendersUnavailable() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let lab = LabService(scoutctl: { nil }, argumentsPrefix: [],
                             runner: StubRunner(result: ProcessResult(exitCode: 0, stdout: emptyLabList, stderr: Data())),
                             vault: vault.root, fileEvents: NoopFS())
        await lab.refresh()
        #expect(lab.availability == .engineUnavailable)
        ViewHost.render(LabListView().environmentObject(lab).environmentObject(vault.state)
            .environmentObject(vault.state.vaultUndo))
    }

    @Test func closedAndRejectedStartsCollapsed() {
        for group in LabGroup.allCases {
            #expect(LabListView.startsCollapsed(group) == (group == .closedAndRejected), "\(group)")
        }
    }

    @Test func lastRunReadsAsADate() {
        #expect(LabListView.lastRunText("2026-11-21T01:11") == "Last run Nov 21")
        #expect(LabListView.lastRunText("2026-11-21 01:11") == "Last run Nov 21")
        #expect(LabListView.lastRunText(nil) == "No runs yet")
        // Something the app can't read is shown as written, never dropped.
        #expect(LabListView.lastRunText("soon") == "Last run soon")
    }

    /// The sidebar badge follows the list, and opening a thread clears its replies.
    @Test func appStateBadgeFollowsTheListAndSeenReplies() async throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent("lab-badge-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let runner = RuleBasedRunner()
        runner.on(tool: "false", prefix: ["lab", "list", "--json"],
                  stdout: String(decoding: try labFixture("lab-list"), as: UTF8.self))
        let suite = "scout.tests.lab-badge.\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let state = AppState(configuration: .testing(scoutDirectory: root, runner: runner, defaults: defaults))
        #expect(state.labBadge == 0)

        await state.labService.refresh()
        #expect(state.labService.availability == .ready)
        // The fixture thread has two Scout replies the owner hasn't seen, and nothing else waiting.
        #expect(try await waitUntil { state.labBadge == 2 })

        state.markLabSeen("summary-drift", newest: "2026-11-21 01:11")
        #expect(state.labBadge == 0)
        #expect(state.labSeen.newestSeen("summary-drift") == "2026-11-21 01:11")
    }

    private func waitUntil(_ condition: () -> Bool) async throws -> Bool {
        for _ in 0..<400 {
            if condition() { return true }
            try await Task.sleep(for: .milliseconds(25))
        }
        return condition()
    }
}
