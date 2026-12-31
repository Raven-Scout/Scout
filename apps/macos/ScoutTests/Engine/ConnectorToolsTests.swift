import Foundation
import Testing
@testable import Scout

/// Settings ▸ General ▸ Tools: the `scoutctl connectors tools --json` contract and the commands the card runs.
/// `connector-tools.json` is the engine's generated fixture, bundled (root CLAUDE.md).
@Suite("Connector tools")
@MainActor
struct ConnectorToolsTests {
    private final class FixtureAnchor {}

    private static func fixture(_ part: String) throws -> Data {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "connector-tools", withExtension: "json"))
        let doc = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        return try JSONSerialization.data(withJSONObject: try #require(doc[part]))
    }

    private actor Runner: ProcessRunner {
        private(set) var calls: [[String]] = []
        let change: Data
        let tools: Data
        init(change: Data = Data(), tools: Data) { self.change = change; self.tools = tools }
        func run(executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?) async throws -> ProcessResult {
            calls.append(arguments)
            return ProcessResult(exitCode: 0, stdout: arguments[1] == "tools" ? tools : change, stderr: Data())
        }
    }

    private func service(_ runner: Runner) -> ConnectorToolsService {
        ConnectorToolsService(runner: runner, environment: [:], scoutctl: { URL(fileURLWithPath: "/tmp/scoutctl") })
    }

    @Test func decodesTheSharedFixture() throws {
        let tools = try #require(ConnectorTools.parse(try Self.fixture("tools")))
        let slack = try #require(tools.tools.first { $0.key == "slack" })
        #expect(slack.on && slack.status == .needsAuth && slack.inputs == ["user_slack_id": "U0123456789"])
        #expect(slack.help == "On, but Scout can't read it: needs you to sign in to it again.")
        #expect(tools.tools.first { $0.key == "email" }?.help == "Connected to Claude. Scout doesn't read it.")
        // GitHub isn't signed in and Telegram wasn't found: neither is a row somebody could act on here.
        #expect(tools.rows.map(\.name) == ["Claude Code sessions", "Fathom", "Gmail", "Google Calendar", "Google Drive",
                                           "Granola", "Linear", "Slack"])
    }

    @Test func aChangeSaysOnlyWhatTheSwitchDoesnt() throws {
        #expect(try #require(ConnectorChange.parse(try Self.fixture("applied"))).note == nil)
        let refused = try #require(ConnectorChange.parse(try Self.fixture("invalid")).flatMap(\.note))
        #expect(refused.hasPrefix("Nothing was changed. not a connector Scout ships with"))
    }

    @Test func turningOnPassesTheInputsAndReadsAgain() async throws {
        let runner = Runner(change: try Self.fixture("applied"), tools: try Self.fixture("tools"))
        let service = service(runner)
        let slack = ConnectorTools.Tool(key: "slack", on: false, status: .connected, inputs: ["user_slack_id": ""])
        await service.set(slack, on: true, inputs: ["user_slack_id": " U0123456789 "])
        #expect(await runner.calls == [
            ["connectors", "enable", "slack", "--no-wait", "--json", "--input", "user_slack_id=U0123456789"],
            ["connectors", "tools", "--json"],
        ])
        #expect(service.tools != nil && service.note == nil && service.work == nil)
    }

    @Test func aRunInProgressIsSaidAndTurningOffPassesNoInput() async throws {
        let busy = Data(#"{"status": "busy", "message": "", "issues": []}"#.utf8)
        let runner = Runner(change: busy, tools: try Self.fixture("tools"))
        let service = service(runner)
        await service.set(ConnectorTools.Tool(key: "slack", on: true, status: .connected), on: false,
                          inputs: ["user_slack_id": "U0123456789"])
        #expect(await runner.calls.first == ["connectors", "disable", "slack", "--no-wait", "--json"])
        #expect(service.note?.contains("in the middle of a run") == true)
    }

    @Test func anOlderEngineIsNamed() {
        let old = ProcessResult(exitCode: 2, stdout: Data(), stderr: Data("No such command 'tools'.".utf8))
        #expect(ConnectorToolsService.explain(old).contains("too old"))
    }
}
