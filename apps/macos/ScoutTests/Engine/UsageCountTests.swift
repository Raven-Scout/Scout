import Foundation
import Testing
@testable import Scout

/// The optional weekly usage count: the `scoutctl telemetry status --json` contract, the commands the app runs, and
/// that nothing but the owner's click turns it on.
///
/// `telemetry-status.json` is the engine's generated `plugin/engine/tests/fixtures/contract/telemetry-status.json`,
/// bundled (root CLAUDE.md): one example of each state, by name.
@Suite("Usage count")
@MainActor
struct UsageCountTests {
    private final class FixtureAnchor {}

    static func example(_ name: String) throws -> String {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "telemetry-status", withExtension: "json"))
        let all = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        return String(decoding: try JSONSerialization.data(withJSONObject: try #require(all[name])), as: UTF8.self)
    }

    static func status(_ name: String) throws -> UsageCount {
        try #require(UsageCount.parse(Data(try example(name).utf8)))
    }

    static func service(_ runner: RuleBasedRunner, scoutctl: URL? = URL(fileURLWithPath: "/engine/scoutctl")) -> UsageCountService {
        UsageCountService(runner: runner, environment: [:], scoutctl: { scoutctl })
    }

    /// Answers `status` with one example, and `on` and `off` with success.
    static func runner(_ name: String) throws -> RuleBasedRunner {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["telemetry", "status", "--json"], stdout: try example(name))
        runner.on(tool: "scoutctl", prefix: ["telemetry", "on"])
        runner.on(tool: "scoutctl", prefix: ["telemetry", "off"])
        return runner
    }

    @Test func decodesEveryState() throws {
        #expect(try Self.status("unanswered").mayAsk)
        for name in ["do_not_track", "said_no", "on", "on_and_sent"] {
            #expect(try !Self.status(name).mayAsk, "\(name) must not be asked")
        }
        #expect(try !Self.status("unanswered").enabled)
        #expect(try !Self.status("said_no").enabled)
        #expect(try Self.status("on").enabled)
        #expect(try Self.status("on").lastSent == nil)
        #expect(try Self.status("on_and_sent").lastSent == "2026-12-07T09:00:00Z")
        #expect(try Self.status("on").message.contains("scout_active_week"))
        #expect(try Self.status("on").url.hasPrefix("https://us.i.posthog.com/"))
    }

    @Test func theHelpSaysWhenItWasLastSent() throws {
        #expect(try Self.status("said_no").switchHelp == UsageCount.help)
        #expect(try Self.status("on").switchHelp.hasSuffix("Not sent yet."))
        #expect(try Self.status("on_and_sent").switchHelp.hasSuffix("Last sent 2026-12-07."))
    }

    @Test func aNewerSchemaIsRefused() throws {
        let newer = try Self.example("on").replacingOccurrences(of: "\"schema_version\":1", with: "\"schema_version\":2")
        #expect(newer.contains("\"schema_version\":2"))
        #expect(UsageCount.parse(Data(newer.utf8)) == nil)
    }

    @Test func readingTheChoiceChangesNothing() async throws {
        let runner = try Self.runner("unanswered")
        let svc = Self.service(runner)
        await svc.refresh()
        #expect(runner.calls(to: "scoutctl") == [["telemetry", "status", "--json"]])
        #expect(svc.offered)
        #expect(svc.lastError == nil && !svc.working)
    }

    @Test(arguments: [(true, "on"), (false, "off")])
    func anAnswerIsStoredByTheEngineAndReadBack(_ share: Bool, _ command: String) async throws {
        let runner = try Self.runner(share ? "on" : "said_no")
        let svc = Self.service(runner)
        await svc.set(share)
        #expect(runner.calls(to: "scoutctl") == [["telemetry", command], ["telemetry", "status", "--json"]])
        #expect(svc.status?.enabled == share)
        #expect(!svc.offered)
    }

    @Test func aRefusedChangeSaysWhy() async throws {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["telemetry", "on"], stderr: "DO_NOT_TRACK is set here.", exit: 1)
        runner.on(tool: "scoutctl", prefix: ["telemetry", "status"], stdout: try Self.example("do_not_track"))
        let svc = Self.service(runner)
        await svc.set(true)
        #expect(svc.status?.enabled == false)
        #expect(svc.lastError == "Couldn't save that: DO_NOT_TRACK is set here.")
    }

    @Test func anOldEngineIsNeverAsked() async {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["telemetry"], stderr: "Error: No such command 'telemetry'.", exit: 2)
        let svc = Self.service(runner)
        await svc.refresh()
        #expect(svc.status == nil && !svc.offered)
        #expect(svc.lastError == "This engine is too old for the usage count, so nothing is sent. Update the engine to see it.")
    }

    @Test func noEngineRunsNothing() async {
        let runner = RuleBasedRunner()
        let svc = Self.service(runner, scoutctl: nil)
        await svc.refresh()
        #expect(runner.calls.isEmpty && svc.status == nil)
    }

    // MARK: - Setup's last step

    private func setup(_ runner: RuleBasedRunner, onFinished: @escaping () -> Void) -> OnboardingViewModel {
        let layout = EngineLayout(home: URL(fileURLWithPath: "/Users/alex"))
        let install = EngineInstall(root: URL(fileURLWithPath: "/e"), scoutctl: URL(fileURLWithPath: "/e/venv/bin/scoutctl"),
                                    python: nil, version: "0.20.0", vault: URL(fileURLWithPath: "/Users/alex/Scout"))
        return OnboardingViewModel(
            engineState: .managed(install, vaultBootstrapped: true), layout: layout, release: nil, runner: runner,
            prerequisites: PrerequisiteChecker(runner: runner, layout: layout, resolveClaude: { _ in nil }, gitCandidates: [], uvCandidates: []),
            makeInstaller: { _ in nil }, handoff: { _ in }, onFinished: onFinished)
    }

    /// The switch was on screen and left alone: that's a no, stored before the app opens so Today doesn't ask again.
    @Test(.timeLimit(.minutes(1))) func finishingSetupWithoutTouchingTheSwitchStoresANo() async throws {
        let runner = try Self.runner("unanswered")
        await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
            let model = setup(runner) { done.resume() }
            Task {
                await model.usageCount.refresh()
                model.finish()
                model.finish()   // a second click stores and finishes nothing more
            }
        }
        #expect(runner.calls(to: "scoutctl").filter { $0 == ["telemetry", "off"] }.count == 1)
        #expect(!runner.calls(to: "scoutctl").contains(["telemetry", "on"]))
    }

    @Test(arguments: ["on", "said_no", "do_not_track"])
    func finishingSetupWithNothingToAnswerStoresNothing(_ name: String) async throws {
        let runner = try Self.runner(name)
        var finished = 0
        let model = setup(runner) { finished += 1 }
        await model.usageCount.refresh()
        model.finish()
        #expect(finished == 1)
        #expect(runner.calls(to: "scoutctl") == [["telemetry", "status", "--json"]])
    }
}
