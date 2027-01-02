import Foundation
import SwiftUI
import Testing
@testable import Scout

/// Setup's optional first look: the `scoutctl try --json` contract, and the
/// two yeses it waits for (a tick before reading, a button before Claude).
///
/// `first-look.json` is the engine's generated fixture (root CLAUDE.md), one
/// document per answer. When it is regenerated, update the pins below.
@MainActor
@Suite("Onboarding — first look", .serialized)
struct FirstLookTests {
    private final class FixtureAnchor {}

    static func document(_ name: String) throws -> Data {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "first-look", withExtension: "json"))
        let docs = try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        return try JSONSerialization.data(withJSONObject: try #require(docs[name]))
    }

    static func look(_ name: String) throws -> FirstLook { try #require(FirstLook.parse(try document(name))) }

    /// What the engine was asked, with the saved look it was handed (read while the call runs: it is deleted after).
    private final class Asked: @unchecked Sendable {
        private let lock = NSLock()
        private var calls: [(arguments: [String], look: Data?, mode: Int?)] = []
        func note(_ arguments: [String]) {
            let path = arguments.firstIndex(of: "--look").map { arguments[$0 + 1] }
            let mode = path.flatMap { try? FileManager.default.attributesOfItem(atPath: $0)[.posixPermissions] as? NSNumber }?.intValue
            lock.withLock { calls.append((arguments, path.flatMap { FileManager.default.contents(atPath: $0) }, mode)) }
        }
        var all: [(arguments: [String], look: Data?, mode: Int?)] { lock.withLock { calls } }
        var looks: [String] { all.compactMap { c in c.arguments.firstIndex(of: "--look").map { c.arguments[$0 + 1] } } }
    }

    /// Answers `try`: the dry run, the ask, and the keep, each with a fixture document.
    private func script(_ runner: RuleBasedRunner, found: String = "found", asked: String = "by_claude", kept: String = "kept") throws -> Asked {
        let log = Asked()
        let found = try Self.document(found), answered = try Self.document(asked), kept = try Self.document(kept)
        runner.on({ url, args in url.lastPathComponent == "scoutctl" && args.first == "try" }) { _, args, _ in
            log.note(args)
            let out = args.contains("--dry-run") ? found : args.contains("--no-write") ? answered : kept
            return ProcessResult(exitCode: 0, stdout: out, stderr: Data())
        }
        return log
    }

    private let support = OnboardingViewModelTests()
    private let release = EngineRelease(schemaVersion: 2, version: "0.10.0", engine: .init(version: "0.10.0"), uv: .init(version: "0.12.1", sha256: [:]))

    private func model(_ runner: RuleBasedRunner) -> OnboardingViewModel {
        let m = support.model(release: release, runner: runner)
        m.prerequisites = support.ready
        m.step = .firstLook
        return m
    }

    // MARK: the contract

    @Test func parsesWhatWasFound() throws {
        let look = try Self.look("found")
        #expect(look.top.map(\.project) == ["example-org/app", "notes"])
        #expect(look.top.first?.items.map(\.text).first == "finish the retry loop")
        #expect(look.snippets.count == 5)
        #expect(look.snippets.first == FirstLook.Snippet(id: "s1", project: "example-org/app", kind: "session_open", text: "finish the retry loop", age: "2h"))
        #expect(look.briefing == nil && look.saved != nil)
        #expect(look.foundLine == "3 Claude Code sessions · 1 git project · 2 notes")
        #expect(look.missedLines == ["Scout couldn't read ~/Documents/Notes. macOS may be blocking it."])
    }

    @Test func parsesTheOtherAnswers() throws {
        let nothing = try Self.look("nothing")
        #expect(nothing.top.isEmpty && nothing.snippets.isEmpty)
        let byClaude = try Self.look("by_claude")
        #expect(byClaude.briefing?.focus.first?.title == "Finish the retry loop")
        #expect(byClaude.briefing?.focus.first?.refs == [#"session "finish the retry loop""#, "branch fix-retry"])
        let failed = try Self.look("claude_failed")
        #expect(failed.briefing == nil, "the engine's local fallback isn't Claude's")
        #expect(failed.claudeSkipped == "Claude took longer than 120 s")
        let kept = try Self.look("kept")
        #expect(kept.writeRefused == nil && kept.writeError == nil)
        #expect(try Self.look("in_the_way").writeRefused == "foreign")
    }

    @Test func anotherSchemaOrNoJSONIsNotALook() throws {
        var doc = try #require(try JSONSerialization.jsonObject(with: Self.document("found")) as? [String: Any])
        doc["schema_version"] = 2
        #expect(FirstLook.parse(try JSONSerialization.data(withJSONObject: doc)) == nil)
        #expect(FirstLook.parse(Data("Usage: scoutctl".utf8)) == nil)
    }

    @Test func anItemSaysWhereItCameFromAndHowOldItIs() throws {
        let now = try #require(ISO8601DateFormatter().date(from: "2026-12-18T12:00:00Z"))
        let items = try Self.look("found").top.flatMap(\.items)
        let origins = Dictionary(uniqueKeysWithValues: items.map { ($0.id, FirstLook.origin(of: $0, now: now)) })
        #expect(origins["s1"] == "Claude Code session · 2 h ago")
        #expect(origins["n1"] == "notes/today.md:4 · 20 h ago")
        #expect(origins["n2"] == "notes/old.md:9 · 12 d ago")
        #expect(FirstLook.age(of: "2026-12-18T09:30:00.123456+00:00", now: now) == "2 h ago")
        #expect(FirstLook.age(of: "2026-12-18T13:00:00+00:00", now: now) == "1 h ago")
        #expect(FirstLook.age(of: "soon", now: now) == nil)
    }

    // MARK: the first yes: reading

    @Test func nothingIsReadUntilTheUserTicksIt() async throws {
        let runner = RuleBasedRunner()
        let asked = try script(runner)
        let m = model(runner)
        #expect(!m.firstLookAllowed && !m.canRunFirstLook)
        #expect(m.canContinue, "the step can be skipped")
        await m.runFirstLook()
        await m.askClaudeForBriefing()
        #expect(asked.all.isEmpty)

        m.allowFirstLook(true)
        #expect(asked.all.isEmpty, "the tick alone reads nothing")
        await m.runFirstLook()
        #expect(asked.all.map(\.arguments) == [["try", "--json", "--vault", "/Users/alex/Scout", "--dry-run"]])
        #expect(m.firstLook?.top.count == 2)
        #expect(m.firstLookActivity == .idle && m.firstLookProblem == nil)
    }

    @Test func untickingForgetsTheList() async throws {
        let runner = RuleBasedRunner()
        _ = try script(runner)
        let m = model(runner)
        m.allowFirstLook(true)
        await m.runFirstLook()
        m.allowFirstLook(false)
        #expect(m.firstLook == nil && !m.canAskClaudeForBriefing)
    }

    @Test(.timeLimit(.minutes(1))) func anAnswerAfterTheTickIsGoneIsDropped() async throws {
        let runner = RuleBasedRunner()
        let found = try Self.document("found")
        let (started, start) = AsyncStream.makeStream(of: Void.self)
        let (released, release) = AsyncStream.makeStream(of: Void.self)
        runner.on({ _, args in args.first == "try" }) { _, _, _ in
            start.finish()
            for await _ in released {}
            return ProcessResult(exitCode: 0, stdout: found, stderr: Data())
        }
        let m = model(runner)
        m.allowFirstLook(true)
        let looking = Task { await m.runFirstLook() }
        for await _ in started {}
        #expect(m.firstLookActivity == .looking && !m.canRunFirstLook)
        #expect(m.canContinue, "a slow look doesn't hold setup up")
        m.allowFirstLook(false)
        release.finish()
        await looking.value
        #expect(m.firstLook == nil && m.firstLookActivity == .idle)
    }

    @Test func aFailedLookSaysSoAndSetupGoesOn() async {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["try"], stderr: "Traceback: boom", exit: 1)
        let m = model(runner)
        m.allowFirstLook(true)
        await m.runFirstLook()
        #expect(m.firstLook == nil)
        #expect(m.firstLookProblem?.contains("boom") == true)
        #expect(m.canContinue && m.lastError == nil)
    }

    // MARK: the second yes: Claude

    @Test func claudeGetsTheLookThatWasShown() async throws {
        let runner = RuleBasedRunner()
        let asked = try script(runner)
        let m = model(runner)
        m.allowFirstLook(true)
        await m.runFirstLook()
        #expect(m.canAskClaudeForBriefing)
        let shown = try #require(m.firstLook)
        await m.askClaudeForBriefing()

        let call = try #require(asked.all.last)
        #expect(asked.all.count == 2)
        #expect(Array(call.arguments.prefix(7)) == ["try", "--json", "--vault", "/Users/alex/Scout", "--no-write", "--claude-bin", "/c"])
        #expect(call.look == shown.saved)
        #expect(call.mode == 0o600)
        #expect(asked.looks.allSatisfy { !FileManager.default.fileExists(atPath: $0) }, "the file is gone once the call returns")
        #expect(m.firstLook?.briefing?.focus.count == 1)
        #expect(m.firstLook?.snippets == shown.snippets)
        #expect(!m.canAskClaudeForBriefing, "it has been asked")
        #expect(m.askedClaudeForBriefing)
    }

    @Test func claudeIsNotAskedWhileSignedOutOrWithNothingToSend() async throws {
        let runner = RuleBasedRunner()
        let asked = try script(runner, found: "nothing")
        let m = model(runner)
        m.allowFirstLook(true)
        await m.runFirstLook()
        #expect(!m.canAskClaudeForBriefing)

        let other = RuleBasedRunner()
        _ = try script(other)
        let signedOut = model(other)
        signedOut.prerequisites = Prerequisites(claude: support.ready.claude, auth: .signedOut, git: support.ready.git, uv: .missing)
        signedOut.allowFirstLook(true)
        await signedOut.runFirstLook()
        #expect(signedOut.firstLook != nil && !signedOut.canAskClaudeForBriefing)
        await m.askClaudeForBriefing()
        await signedOut.askClaudeForBriefing()
        #expect(asked.all.count == 1 && other.calls.count == 1)
    }

    @Test func aFailedBriefingKeepsTheListAndCanBeTriedAgain() async throws {
        let runner = RuleBasedRunner()
        _ = try script(runner, asked: "claude_failed")
        let m = model(runner)
        m.allowFirstLook(true)
        await m.runFirstLook()
        let shown = m.firstLook
        await m.askClaudeForBriefing()
        #expect(m.firstLook == shown)
        #expect(m.firstLookProblem?.contains("Claude took longer than 120 s") == true)
        #expect(m.canAskClaudeForBriefing)
        #expect(m.askedClaudeForBriefing && !m.keepsFirstLook)
        m.allowFirstLook(false)
        #expect(m.askedClaudeForBriefing, "what went to Claude can't be called back")
    }

    @Test func nothingHasBeenSentIsSaidOnlyBeforeTheFirstTry() {
        let before = FirstLook.sendingWords(count: 5, asking: false, askedBefore: false)
        #expect(before.contains("Nothing has been sent yet.") && before.contains("5 short snippets"))
        let during = FirstLook.sendingWords(count: 1, asking: true, askedBefore: true)
        #expect(during == "Sending 1 short snippet to Claude through your own Claude account.")
        let after = FirstLook.sendingWords(count: 5, asking: false, askedBefore: true)
        #expect(!after.contains("Nothing has been sent") && after.contains("An earlier try may already have sent some of this."))
    }

    // MARK: keeping it

    /// Scout's runs send the folder to Claude, so a list that never went there is kept only when the user says so.
    @Test func keepingStartsTickedOnlyOnceClaudeWroteFromTheList() async throws {
        let runner = RuleBasedRunner()
        _ = try script(runner)
        let m = model(runner)
        #expect(!m.keepsFirstLook)
        m.allowFirstLook(true)
        await m.runFirstLook()
        #expect(!m.keepsFirstLook)
        await m.askClaudeForBriefing()
        #expect(m.keepsFirstLook)
        m.keepsFirstLook = false
        #expect(!m.keepsFirstLook, "the user's own choice wins")
        m.allowFirstLook(false)
        m.allowFirstLook(true)
        await m.runFirstLook()
        #expect(!m.keepsFirstLook)
        m.keepsFirstLook = true
        #expect(m.keepsFirstLook)
        #expect(FirstLook.keepWords.contains("Claude gets the list at the first run"))
    }

    private func vaultModel(_ f: OnboardingViewModelTests.VaultFixture) -> OnboardingViewModel {
        let layout = f.layout, runner = f.runner, release = self.release
        struct NoDownloads: FileDownloader {
            func download(_ url: URL) async throws -> URL { throw URLError(.notConnectedToInternet) }
        }
        let m = support.model(layout: layout, release: release, runner: runner, makeInstaller: { sink in
            EngineInstaller(layout: layout, release: release, tarballURL: nil, runner: runner,
                            uv: UvInstaller(release: release.uv, layout: layout, downloader: NoDownloads(), runner: runner, systemCandidates: []),
                            claude: URL(fileURLWithPath: "/c"), progress: sink)
        })
        m.prerequisites = support.ready
        m.vaultPath = f.vault.path
        m.identity.userName = "Alex"; m.identity.userEmail = "alex@example.com"
        return m
    }

    @Test func theListGoesInTheFolderBeforeSetupFinishesItAndNeverToClaude() async throws {
        let f = try support.vaultFixture()
        defer { try? FileManager.default.removeItem(at: f.home) }
        let asked = try script(f.runner)
        let m = vaultModel(f)
        m.allowFirstLook(true)
        await m.runFirstLook()
        let shown = try #require(m.firstLook)
        m.keepsFirstLook = true
        await m.createVault()
        #expect(m.lastError == nil)
        let kept = try #require(asked.all.last)
        #expect(Array(kept.arguments.prefix(5)) == ["try", "--json", "--vault", f.vault.path, "--local-only"])
        #expect(kept.look == shown.saved)
        let order = f.runner.calls(to: "scoutctl").compactMap(\.first)
        #expect(try #require(order.lastIndex(of: "try")) < #require(order.firstIndex(of: "bootstrap")))

        await m.createVault()
        #expect(asked.all.count == 2, "a second go doesn't add it again")
    }

    @Test(arguments: [true, false]) func nothingIsKeptWithoutAListOrTheTick(looked: Bool) async throws {
        let f = try support.vaultFixture()
        defer { try? FileManager.default.removeItem(at: f.home) }
        let asked = try script(f.runner)
        let m = vaultModel(f)
        if looked {
            m.allowFirstLook(true)
            await m.runFirstLook()
        }
        await m.createVault()
        #expect(!asked.all.contains { $0.arguments.contains("--local-only") })
        #expect(m.lastError == nil)
    }

    @Test func aListThatCannotBeKeptIsReportedAndSetupStillFinishes() async throws {
        let f = try support.vaultFixture()
        defer { try? FileManager.default.removeItem(at: f.home) }
        _ = try script(f.runner, kept: "in_the_way")
        let m = vaultModel(f)
        m.step = .vault
        m.allowFirstLook(true)
        await m.runFirstLook()
        m.keepsFirstLook = true
        await m.createVault()
        #expect(m.lastError?.contains("Your first look wasn't added") == true)
        #expect(m.canContinue && !m.canRetry)
    }

    @Test(arguments: [true, false]) func aFolderThatCouldNotBeFinishedSaysTheListIsStillInIt(kept: Bool) async throws {
        let f = try support.vaultFixture(bootstrapOK: false)
        defer { try? FileManager.default.removeItem(at: f.home) }
        _ = try script(f.runner)
        if kept { try Data("{}".utf8).write(to: f.vault.appending(path: ".scout-try.json")) }
        let m = vaultModel(f)
        await m.createVault()
        #expect(m.lastError?.contains(OnboardingViewModel.changeVaultHint) == true)
        #expect(m.lastError?.contains("Your first look is already saved in \(f.vault.path).") == kept)
    }

    // MARK: who gets the step

    @Test func onlyANewScoutFolderGetsTheStep() async throws {
        let f = try support.vaultFixture()
        defer { try? FileManager.default.removeItem(at: f.home) }
        let m = vaultModel(f)
        #expect(m.offersFirstLook)
        try Data().write(to: f.vault.appendingPathComponent("scout-config.yaml"))
        #expect(m.offersFirstLook, "creating the folder doesn't change the step count")
        let runner = f.runner
        runner.on({ _, _ in true }) { _, _, _ in ProcessResult(exitCode: 1, stdout: Data(), stderr: Data()) }
        await m.start()
        m.step = .welcome
        await m.continueTapped()
        #expect(!m.offersFirstLook, "that folder already has Scout in it")
        #expect(!m.steps.contains(.firstLook))
        let repair = support.model(engineState: .broken(nil, reason: "x"))
        #expect(!repair.offersFirstLook)
    }

    // MARK: the screen

    @Test("renders each answer without trapping", arguments: ["found", "by_claude", "nothing"])
    func renders(_ name: String) async throws {
        let runner = RuleBasedRunner()
        _ = try script(runner, found: name == "nothing" ? "nothing" : "found")
        let m = model(runner)
        m.allowFirstLook(true)
        await m.runFirstLook()
        if name == "by_claude" { await m.askClaudeForBriefing() }
        #expect(m.firstLook != nil)
        ViewHost.render(OnboardingView(model: m), size: CGSize(width: 720, height: 1200))
    }
}
