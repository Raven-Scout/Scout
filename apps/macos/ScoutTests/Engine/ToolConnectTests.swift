import Foundation
import Testing
@testable import Scout

/// "Your other tools" (#321): reads the engine's own documents from `connector-connect.json`, and adds exactly what
/// the owner was shown.
@Suite("Add any connected tool")
@MainActor
struct ToolConnectTests {
    private let suite = "claude.ai Example Suite"
    private let microsoft = "claude.ai Microsoft 365"

    static func document(_ name: String) throws -> Data {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "connector-connect", withExtension: "json"))
        let all = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        return try JSONSerialization.data(withJSONObject: try #require(all[name]))
    }

    private static func text(_ name: String) throws -> String { String(decoding: try document(name), as: UTF8.self) }

    private func service(_ runner: RuleBasedRunner, engine: Bool = true) -> ToolConnectService {
        ToolConnectService(runner: runner, environment: { ["SCOUT_DATA_DIR": "/Users/alex/Scout"] },
                           scoutctl: { engine ? URL(fileURLWithPath: "/opt/scout/bin/scoutctl") : nil },
                           claudePath: { "/opt/claude/bin/claude" })
    }

    /// The engine as the fixture has it, with `added` answering each `custom add`.
    private func engine(dryRun: String, added: @escaping (String) -> String) throws -> (RuleBasedRunner, Sent) {
        let runner = RuleBasedRunner(), sent = Sent()
        runner.on(tool: "scoutctl", prefix: ["connectors", "uncovered"], stdout: try Self.text("uncovered"))
        runner.on(tool: "scoutctl", prefix: ["connectors", "custom", "connect"], stdout: try Self.text(dryRun))
        runner.on({ _, args in args.starts(with: ["connectors", "custom", "add"]) }) { _, args, _ in
            let data = try Data(contentsOf: URL(fileURLWithPath: args[4]))
            let key = (try JSONSerialization.jsonObject(with: data) as? [String: Any])?["key"] as? String ?? ""
            sent.add(data, path: args[4])
            return ProcessResult(exitCode: 0, stdout: Data(added(key).utf8), stderr: Data())
        }
        return (runner, sent)
    }

    private final class Sent: @unchecked Sendable {
        private(set) var definitions: [Data] = []
        private(set) var paths: [String] = []
        func add(_ data: Data, path: String) { definitions.append(data); paths.append(path) }
    }

    private static func applied(_ key: String) -> String { #"{"status": "applied", "key": "\#(key)", "message": "", "issues": []}"# }

    // MARK: the engine's documents

    @Test func readsWhatIsConnectedAndNotRead() throws {
        let answer = try #require(ToolConnect.uncovered(try Self.document("uncovered")))
        #expect(answer.error == nil)
        #expect(answer.servers.map(\.title) == ["Example Notes", "Example Suite", "Microsoft 365"])
        #expect(answer.servers.map(\.canLook) == [false, true, true])
        #expect(answer.servers[2].readyMade == ["Outlook mail", "Outlook calendar", "Microsoft Teams", "SharePoint and OneDrive"])
        #expect(answer.servers[1].readyMade.isEmpty)
    }

    @Test func readsAReadyMadeOffer() throws {
        guard case .offers(let offers, let skipped)? = ToolConnect.look(try Self.document("ready_made"), server: microsoft)
        else { Issue.record("no offer"); return }
        #expect(offers.map(\.key) == ["outlook_mail", "outlook_calendar", "sharepoint"])
        #expect(offers.allSatisfy { $0.restricts && !$0.scans.isEmpty && !$0.tools.isEmpty })
        #expect(offers[0].tools == ["mcp__claude_ai_Microsoft_365__outlook_email_search", "mcp__claude_ai_Microsoft_365__read_resource"])
        #expect(skipped.map(\.text) == ["Microsoft Teams: your account doesn't have it."])
    }

    @Test func readsADraftThatNeedsAValue() throws {
        guard case .offers(let offers, _)? = ToolConnect.look(try Self.document("drafted"), server: suite)
        else { Issue.record("no offer"); return }
        #expect(offers.map(\.name) == ["CRM"])
        #expect(offers[0].needs == ["workspace_id"] && !offers[0].restricts)
        #expect(offers[0].looksUp == "a customer you mention")
        #expect(offers[0].tools.contains("mcp__claude_ai_Example_Suite__list_accounts"))   // the probe counts too
    }

    @Test func readsTheAnswersWithNothingToAdd() throws {
        guard case .nothing(_, isProblem: true)? = ToolConnect.look(try Self.document("needs_auth"), server: microsoft)
        else { Issue.record("needs_auth"); return }
        guard case .nothing(_, isProblem: false)? = ToolConnect.look(try Self.document("unchanged"), server: suite)
        else { Issue.record("unchanged"); return }
        #expect(ToolConnect.added(try Self.document("added"), key: "crm") == .live)
    }

    @Test func refusesAnAnswerAboutSomethingElse() throws {
        #expect(ToolConnect.look(try Self.document("drafted"), server: microsoft) == nil)
        #expect(ToolConnect.added(try Self.document("added"), key: "other") == nil)
        #expect(ToolConnect.uncovered(Data(#"{"schema_version": 2, "servers": []}"#.utf8)) == nil)
        // One part that can't be shown spoils the whole offer: the owner would agree to less than there is.
        let odd = #"{"schema_version": 1, "server": "x", "status": "dry-run", "definitions": [{"key": "a", "display_name": "A"}, {"key": "b"}]}"#
        #expect(ToolConnect.look(Data(odd.utf8), server: "x") == nil)
    }

    // MARK: the steps

    @Test func addsExactlyTheDefinitionItShowed() async throws {
        let (runner, sent) = try engine(dryRun: "drafted", added: Self.applied)
        let service = service(runner)
        await service.check()
        let server = try #require(service.servers?.first { $0.name == suite })
        await service.look(at: server)
        await service.add(["crm"], inputs: ["crm": ["workspace_id": " W1 "]])

        let shown = try #require(try JSONSerialization.jsonObject(with: Self.document("drafted")) as? [String: Any])
        let definition = try #require((shown["definitions"] as? [NSDictionary])?.first)
        let first = try #require(sent.definitions.first)
        let got = try #require(try JSONSerialization.jsonObject(with: first) as? NSDictionary)
        #expect(got == definition)
        #expect(!service.failed && service.looked == nil)
        #expect(service.message == "Added CRM. The next scheduled run reads it.")
        #expect(sent.paths.allSatisfy { !FileManager.default.fileExists(atPath: $0) })

        let calls = runner.calls(to: "scoutctl")
        #expect(calls[1] == ["connectors", "custom", "connect", "--server=\(suite)", "--dry-run", "--claude-bin", "/opt/claude/bin/claude"])
        #expect(Array(calls[2].suffix(2)) == ["--input=workspace_id=W1", "--no-wait"])
        // Without --dry-run it would ask Claude for a second draft nobody saw.
        #expect(calls.filter { $0.contains("connect") }.allSatisfy { $0.contains("--dry-run") })
        #expect(runner.calls.allSatisfy { $0.environment["SCOUT_DATA_DIR"] == "/Users/alex/Scout" })
    }

    @Test func addsOnlyTheTickedParts() async throws {
        let (runner, sent) = try engine(dryRun: "ready_made", added: Self.applied)
        let service = service(runner)
        await service.look(at: .init(name: microsoft, status: .connected, readyMade: []))
        await service.add(["outlook_mail", "sharepoint", "nope"])
        #expect(sent.definitions.count == 2)
        #expect(service.message == "Added Outlook mail, SharePoint and OneDrive. The next scheduled run reads them.")
    }

    @Test func aValueNobodyGaveStopsEverything() async throws {
        let (runner, sent) = try engine(dryRun: "drafted", added: Self.applied)
        let service = service(runner)
        await service.look(at: .init(name: suite, status: .connected, readyMade: []))
        await service.add(["crm"], inputs: ["crm": ["workspace_id": "  "]])
        #expect(service.failed && sent.definitions.isEmpty)
        #expect(service.message == "CRM needs a value for workspace id first. Nothing was added.")
    }

    @Test func aRunInTheWayKeepsWhatIsLeft() async throws {
        let (runner, sent) = try engine(dryRun: "ready_made") { key in
            key == "outlook_mail" ? Self.applied(key) : #"{"status": "busy", "key": "\#(key)", "message": "held"}"#
        }
        let service = service(runner)
        await service.look(at: .init(name: microsoft, status: .connected, readyMade: []))
        await service.add(["outlook_mail", "outlook_calendar", "sharepoint"])
        #expect(sent.definitions.count == 2)   // stopped at the busy one
        #expect(service.failed)
        #expect(service.message?.hasPrefix("Added Outlook mail.") == true)
        guard case .offers(let left, _)? = service.looked?.look else { Issue.record("closed"); return }
        #expect(left.map(\.key) == ["outlook_calendar", "sharepoint"])
    }

    @Test func savedForLaterIsNotCalledAdded() async throws {
        let (runner, _) = try engine(dryRun: "drafted") { #"{"status": "conflict", "key": "\#($0)", "message": "SKILL.md waits for a review."}"# }
        let service = service(runner)
        await service.look(at: .init(name: suite, status: .connected, readyMade: []))
        await service.add(["crm"], inputs: ["crm": ["workspace_id": "W1"]])
        #expect(service.message == "Saved CRM, but not in use yet. SKILL.md waits for a review.")
    }

    @Test func saysWhatIsWrongWithoutAnEngineOrWithAnOldOne() async {
        let none = service(RuleBasedRunner(), engine: false)
        await none.check()
        #expect(none.failed && none.servers == nil)

        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", stderr: "No such command 'connect'.", exit: 2)
        let old = service(runner)
        await old.look(at: .init(name: suite, status: .connected, readyMade: []))
        #expect(old.message?.contains("too old") == true)
    }

    @Test func aToolThatNeedsASignInIsNeverLookedAt() async {
        let runner = RuleBasedRunner()
        await service(runner).look(at: .init(name: "claude.ai Example Notes", status: .needsAuth, readyMade: []))
        #expect(runner.calls.isEmpty)
    }
}
