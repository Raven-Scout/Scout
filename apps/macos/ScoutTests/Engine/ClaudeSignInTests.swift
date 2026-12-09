import Foundation
import Testing
@testable import Scout

/// "Sign in with Claude" for scheduled runs (#894): the `scoutctl auth … --json` contract, the service
/// that runs it, where the button shows up, and what the app never does with the sign-in.
///
/// `claude-auth.json` is a byte copy of the engine's generated
/// `plugin/engine/tests/fixtures/contract/claude-auth.json` (root CLAUDE.md). When it is regenerated,
/// update the pins in `decodesTheSharedFixture`. No real `scoutctl` or `claude` runs here: a rule-based
/// runner and a scripted line process stand in, and nothing touches a keychain.
@Suite("Claude sign-in for scheduled runs")
@MainActor
struct ClaudeSignInTests {
    private final class FixtureAnchor {}

    static func fixture() throws -> [String: Any] {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "claude-auth", withExtension: "json"))
        return try #require(try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
    }

    static func document(_ name: String) throws -> Data {
        let doc = try #require(try fixture()[name])
        return try JSONSerialization.data(withJSONObject: doc)
    }

    static func eventLines() throws -> [String] {
        let events = try #require(try fixture()["sign_in_events"] as? [Any])
        return try events.map { String(decoding: try JSONSerialization.data(withJSONObject: $0), as: UTF8.self) }
            + [String(decoding: try document("sign_in_ok"), as: UTF8.self)]
    }

    private static let scoutctl = URL(fileURLWithPath: "/opt/fake/bin/scoutctl")

    // MARK: - The contract

    @Test func decodesTheSharedFixture() throws {
        let login = try #require(ClaudeSignIn.parseStatus(try Self.document("status_login")))
        #expect(login.mode == .login && login.createdAt == nil && login.expiresAt == nil && !login.expiring)
        let token = try #require(ClaudeSignIn.parseStatus(try Self.document("status_token")))
        #expect(token.mode == .token && token.daysLeft == 355 && !token.expiring)
        #expect(token.expiresAt == ISO8601DateFormatter().date(from: "2027-11-27T09:00:00Z"))
        let expiring = try #require(ClaudeSignIn.parseStatus(try Self.document("status_expiring")))
        #expect(expiring.daysLeft == 20 && expiring.expiring && !expiring.isExpired)

        let events = try Self.eventLines().compactMap { ClaudeSignIn.parseEvent(Data($0.utf8)) }
        let page = URL(string: "https://claude.ai/oauth/authorize?code=true&client_id=fake-client&state=fake-state")
        #expect(events.dropLast() == [.started, .waitingForBrowser(url: nil), .waitingForBrowser(url: page),
                                      .codePrompt, .verifying])
        guard case .done(let ok)? = events.last else { Issue.record("no done line"); return }
        #expect(ok.ok && ok.reason == "ok" && ok.status?.mode == .token)

        let rejected = try #require(ClaudeSignIn.parseEvent(try Self.document("sign_in_rejected")))
        guard case .done(let r) = rejected else { Issue.record("not done"); return }
        #expect(!r.ok && r.reason == "verify_rejected" && r.status?.mode == .token)
        let cancelled = try #require(ClaudeSignIn.parseEvent(try Self.document("sign_in_cancelled")))
        guard case .done(let c) = cancelled else { Issue.record("not done"); return }
        #expect(!c.ok && c.reason == "cancelled")

        let check = try #require(ClaudeSignIn.parseCheck(try Self.document("verify_ok")))
        #expect(check.ok && check.reason == "ok")
        // The token check counts the claude.ai connectors it loaded: none. The login's check doesn't count them.
        let none = ClaudeSignIn.Connectors(loaded: false, servers: 0, tools: 0)
        #expect(check.connectors == none && ok.connectors == none)
        let loginCheck = try #require(ClaudeSignIn.parseCheck(try Self.document("verify_login_ok")))
        #expect(loginCheck.ok && loginCheck.connectors == nil)
        let refused = try #require(ClaudeSignIn.parseCheck(try Self.document("verify_rejected")))
        #expect(!refused.ok && refused.reason == "rejected")
        #expect(refused.connectors == nil && r.connectors == nil)
        let clear = try #require(ClaudeSignIn.parseSignOut(try Self.document("clear")))
        #expect(clear.removed && clear.error == nil && clear.status?.mode == .login && !clear.busy)
        let clearBusy = try #require(ClaudeSignIn.parseSignOut(try Self.document("clear_busy")))
        #expect(clearBusy.busy && !clearBusy.removed)

        guard case .done(let offline)? = ClaudeSignIn.parseEvent(try Self.document("sign_in_offline")),
              case .done(let busy)? = ClaudeSignIn.parseEvent(try Self.document("sign_in_busy"))
        else { Issue.record("not done lines"); return }
        #expect(offline.reason == "verify_failed" && offline.checkReason == "network")
        #expect(r.checkReason == "rejected")
        #expect(busy.reason == "busy" && !busy.ok)

        guard case .done(let lockFailed)? = ClaudeSignIn.parseEvent(try Self.document("sign_in_lock_failed"))
        else { Issue.record("not a done line"); return }
        #expect(lockFailed.reason == "lock_failed" && !lockFailed.ok)
        #expect(lockFailed.message.contains("claude-sign-in.lock"))
        let clearLock = try #require(ClaudeSignIn.parseSignOut(try Self.document("clear_lock_failed")))
        #expect(clearLock.lockFailed && !clearLock.busy && !clearLock.removed)
        #expect(clearLock.error?.contains("claude-sign-in.lock") == true)
        #expect(!clearBusy.lockFailed && !clear.lockFailed)
        guard case .done(let stuck)? = ClaudeSignIn.parseEvent(try Self.document("sign_in_stuck"))
        else { Issue.record("not a done line"); return }
        #expect(stuck.reason == "cli_stuck" && !stuck.ok)
    }

    /// The sheet and the result line say that runs on the long-lived sign-in get no claude.ai connectors.
    @Test func saysRunsOnTheTokenGetNoClaudeAIConnectors() {
        #expect(ClaudeSignIn.connectorsWarning.contains("none of your claude.ai connectors"))
        let none = ClaudeSignIn.Connectors(loaded: false, servers: 0, tools: 0)
        #expect(ClaudeSignInPanel.successText(.signedIn, connectors: none).contains("none of your claude.ai connectors"))
        #expect(ClaudeSignInPanel.successText(.checked, connectors: none).contains("none of your claude.ai connectors"))
        let some = ClaudeSignIn.Connectors(loaded: true, servers: 13, tools: 338)
        #expect(!ClaudeSignInPanel.successText(.checked, connectors: some).contains("claude.ai"))
        #expect(!ClaudeSignInPanel.successText(.signedIn).contains("claude.ai"))
    }

    /// A lock file Scout can't use fails every try the same way, so the copy points at the file instead
    /// of "try again" or the keychain (review of #901). The engine's sentence, which names it, is the
    /// details; the fix stays in plain words.
    @Test func aLockInTheWayIsNamed() throws {
        let text = ClaudeSignIn.failureText("lock_failed")
        #expect(text.title == "A file is in the way of the sign-in")
        #expect(text.fix.contains(".config/scout") && text.fix.contains("details"))
        #expect(!text.fix.contains("keychain") && text.fix.hasPrefix("Nothing changed."))
        #expect(!text.fix.contains("lock") && !text.fix.contains("symlink"))
        #expect(ClaudeSignIn.failureText("cli_stuck").title == "Claude Code didn't stop")
    }

    @Test func aSignInOrSignOutBlockedByTheLockSaysWhichFile() async throws {
        let launcher = ScriptedLauncher(lines: [String(decoding: try Self.document("sign_in_lock_failed"), as: UTF8.self)])
        let svc = service(RuleBasedRunner(), launcher: launcher)
        await svc.signIn()
        guard case .failed(let signing)? = svc.result else { Issue.record("not failed"); return }
        #expect(signing.title == "A file is in the way of the sign-in")
        #expect(signing.details?.contains("claude-sign-in.lock") == true)
        #expect(signing.fix?.contains("claude-sign-in.lock") == false)

        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["auth", "clear", "--json"],
                  stdout: String(decoding: try Self.document("clear_lock_failed"), as: UTF8.self), exit: 2)
        let other = service(runner)
        await other.signOut()
        guard case .failed(let clearing)? = other.result else { Issue.record("not failed"); return }
        #expect(clearing.title == "A file is in the way of the sign-in")
        #expect(clearing.details?.contains("claude-sign-in.lock") == true)
        #expect(clearing.fix?.contains("claude-sign-in.lock") == false)
        #expect(clearing.fix?.contains("keychain") == false)
    }

    @Test func aFailedCheckSaysWhyItFailed() {
        let offline = ClaudeSignIn.failureText("verify_failed", checkReason: "network")
        #expect(offline.fix.contains("internet connection"))
        let other = ClaudeSignIn.failureText("verify_failed", checkReason: "failed")
        #expect(!other.fix.contains("internet"))
        #expect(!ClaudeSignIn.failureText("verify_failed").fix.contains("internet"))
        #expect(ClaudeSignIn.failureText("verify_failed", checkReason: "no_claude").title == "Scout couldn't find Claude Code")
        #expect(ClaudeSignIn.failureText("busy").title == "Another sign-in is already under way")
    }

    @Test func refusesANewerSchemaAndOtherDocuments() {
        #expect(ClaudeSignIn.parseStatus(Data(#"{"schema_version":2,"mode":"token"}"#.utf8)) == nil)
        // The status an engine from before #894 printed: no schema_version.
        #expect(ClaudeSignIn.parseStatus(Data(#"{"mode":"login","store":"keychain"}"#.utf8)) == nil)
        #expect(ClaudeSignIn.parseEvent(Data(#"{"schema_version":2,"event":"started"}"#.utf8)) == nil)
        #expect(ClaudeSignIn.parseEvent(Data(#"{"schema_version":1,"event":"something_new"}"#.utf8)) == nil)
        #expect(ClaudeSignIn.parseEvent(Data("Checking the new sign-in…".utf8)) == nil)
    }

    @Test func onlyClaudesOwnSignInPageIsOffered() {
        #expect(ClaudeSignIn.signInPage("https://claude.ai/oauth/authorize?x=1") != nil)
        #expect(ClaudeSignIn.signInPage("https://console.anthropic.com/oauth/authorize") != nil)
        #expect(ClaudeSignIn.signInPage("https://claude.ai.evil.example/oauth") == nil)
        #expect(ClaudeSignIn.signInPage("http://claude.ai/oauth") == nil)
        #expect(ClaudeSignIn.signInPage("file:///etc/passwd") == nil)
    }

    /// Addresses whose text ends in a trusted name but whose host is someone else's (review of #901);
    /// the engine's `is_sign_in_url` refuses the same list (`LOOKALIKE_URLS` in test_claude_sign_in.py).
    @Test(arguments: [
        #"https://evil.example#.claude.ai/oauth/authorize"#,
        #"https://evil.example?.claude.ai/oauth/authorize"#,
        #"https://evil.example\.claude.ai/oauth/authorize"#,
        #"https://evil.example%2f.claude.ai/oauth/authorize"#,
        #"https://claude.ai@evil.example/oauth/authorize"#,
        #"https://claude.ai.evil.example/oauth/authorize"#,
        #"http://claude.ai/oauth/authorize"#,
        #"https://user:pw@claude.ai/oauth/authorize"#,
        #"https://:pw@claude.ai/oauth/authorize"#,
        #"https://@claude.ai/oauth/authorize"#,
        #"https://claude.ai:notaport/oauth/authorize"#,
    ])
    func lookalikeSignInPagesAreRefused(_ raw: String) {
        #expect(ClaudeSignIn.signInPage(raw) == nil, "\(raw)")
        let line = try? JSONSerialization.data(withJSONObject: ["schema_version": 1, "event": "waiting_for_browser",
                                                                 "url": raw] as [String: Any])
        #expect(ClaudeSignIn.parseEvent(line ?? Data()) == .waitingForBrowser(url: nil), "\(raw)")
    }

    @Test func theFixtureCarriesNoSecret() throws {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "claude-auth", withExtension: "json"))
        let text = try String(contentsOf: url, encoding: .utf8)
        #expect(!text.contains("sk-ant-"))
    }

    // MARK: - Which failures it fixes

    private func entry(_ failureClass: String?, outcome: String = "failed", at seconds: TimeInterval) -> RunLedgerEntry {
        let t = Date(timeIntervalSince1970: seconds)
        return RunLedgerEntry(slot: "briefing", startedAt: t, finishedAt: t, exitCode: outcome == "ok" ? 0 : 1,
                              outcome: outcome, failureClass: failureClass)
    }

    private func finding(_ id: String, severity: String = "red") -> RunHealth.Finding {
        RunHealth.Finding(id: id, severity: severity, since: nil, summary: "The engine's sentence.",
                          fix: "Open Terminal and run: scoutctl auth setup-token", source: "ledger",
                          detail: "Invalid authentication credentials")
    }

    private func redHealth(_ findings: [RunHealth.Finding]) -> RunHealth {
        RunHealth(severity: .red, evaluatedAt: "2026-12-07T09:00:00Z", lastOkAt: nil, findings: findings, slots: [])
    }

    @Test func signInFailureClassesAndFindings() {
        #expect(ClaudeSignIn.isSignInFailure("auth_race"))
        #expect(ClaudeSignIn.isSignInFailure("oauth_expired"))
        #expect(!ClaudeSignIn.isSignInFailure("rate_limited") && !ClaudeSignIn.isSignInFailure(nil))
        for id in ["auth.expired", "auth.token_expiring", "auth.token_unreadable"] {
            #expect(ClaudeSignIn.isSignInFinding(finding(id)))
        }
        // runs.failing names no class: the newest failed run decides.
        let raced = [entry("rate_limited", at: 100), entry("auth_race", at: 200), entry("ok", outcome: "ok", at: 50)]
        #expect(ClaudeSignIn.isSignInFinding(finding("runs.failing"), runs: raced))
        let limited = [entry("auth_race", at: 100), entry("rate_limited", at: 200)]
        #expect(!ClaudeSignIn.isSignInFinding(finding("runs.failing"), runs: limited))
        #expect(!ClaudeSignIn.isSignInFinding(finding("scheduler.stalled")))
    }

    @Test func theBannerSaysItAndOffersTheButtonFirst() throws {
        let health = redHealth([finding("auth.expired")])
        let banner = try #require(RunOutcomeDisplay.banner(health))
        #expect(banner.offersSignIn)
        #expect(banner.problem.title == "Scheduled runs can't sign in to Claude")
        #expect(banner.problem.details?.contains("scoutctl auth setup-token") == true)   // the engine's words stay in Details
        #expect(!(banner.problem.fix ?? "").contains("scoutctl"))
        let signIn = StableAction { (_: Void) in }
        let actions = RunHealthBanner.actions(offersSignIn: true, signIn: signIn, openHealth: {})
        #expect(actions.map(\.title) == ["Sign in with Claude", "Open Health"])
        #expect(RunHealthBanner.actions(offersSignIn: false, signIn: signIn, openHealth: {}).map(\.title) == ["Open Health"])
        // Without the environment action (a preview, a test host) the banner keeps only Open Health.
        #expect(RunHealthBanner.actions(offersSignIn: true, signIn: nil, openHealth: {}).map(\.title) == ["Open Health"])

        let raced = redHealth([finding("runs.failing")])
        #expect(RunOutcomeDisplay.banner(raced, runs: [entry("auth_race", at: 1)])?.offersSignIn == true)
        #expect(RunOutcomeDisplay.banner(raced, runs: [entry("timeout", at: 1)])?.offersSignIn == false)
    }

    @Test func aRunThatCouldntSignInSaysSoInItsRow() {
        for fc in ["auth_race", "oauth_expired"] {
            let problem = Problem(failureClass: fc)
            #expect(problem.impact?.hasPrefix("Scheduled runs can't sign in to Claude") == true)
            #expect(problem.fix?.contains("Sign in with Claude") == true)
            #expect(!(problem.fix ?? "").contains("Terminal"))
        }
    }

    @Test func renewalBannerWords() throws {
        let expiring = try #require(ClaudeSignIn.parseStatus(try Self.document("status_expiring")))
        let problem = ClaudeSignInRenewalBanner.problem(expiring)
        #expect(problem.title == "Scheduled runs' Claude sign-in expires in 20 days")
        #expect(problem.severity == .warning)
    }

    // MARK: - The service

    private func service(_ runner: RuleBasedRunner, launcher: ScriptedLauncher = ScriptedLauncher(lines: []),
                         claude: String? = "/opt/fake/bin/claude") -> ClaudeSignInService {
        ClaudeSignInService(runner: runner, launcher: launcher, environment: ["SCOUT_DATA_DIR": "/tmp/vault"],
                            scoutctl: { Self.scoutctl }, claudePath: { claude })
    }

    @Test func refreshReadsTheStatusEvenOnExitOne() async throws {
        let runner = RuleBasedRunner()
        let doc = String(decoding: try Self.document("status_expiring"), as: UTF8.self)
        runner.on(tool: "scoutctl", prefix: ["auth", "status", "--json"], stdout: doc, exit: 1)
        let svc = service(runner)
        await svc.refresh()
        #expect(svc.status?.expiring == true && svc.needsRenewal && svc.readError == nil)
    }

    @Test func refreshExplainsAnEngineTooOld() async {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["auth", "status"], stdout: #"{"mode":"login"}"#)
        let svc = service(runner)
        await svc.refresh()
        #expect(svc.status == nil)
        #expect(svc.readError?.contains("too old") == true)
    }

    @Test func signInStreamsProgressAndEndsSignedIn() async throws {
        let launcher = ScriptedLauncher(lines: try Self.eventLines())
        let svc = service(RuleBasedRunner(), launcher: launcher)
        await svc.signIn()
        #expect(svc.result == .signedIn)
        #expect(svc.status?.usesOwnSignIn == true)
        #expect(svc.signInPage?.host == "claude.ai")
        #expect(svc.phase == .idle && !svc.asksForCode)
        #expect(launcher.launched?.arguments == ["auth", "sign-in", "--json", "--claude-bin", "/opt/fake/bin/claude"])
        #expect(launcher.launched?.environment["SCOUT_DATA_DIR"] == "/tmp/vault")
    }

    @Test func aFailedSignInIsExplainedInPlainWords() async throws {
        let launcher = ScriptedLauncher(lines: [String(decoding: try Self.document("sign_in_rejected"), as: UTF8.self)])
        let svc = service(RuleBasedRunner(), launcher: launcher)
        await svc.signIn()
        guard case .failed(let problem)? = svc.result else { Issue.record("not failed"); return }
        #expect(problem.title == "Claude didn't accept the new sign-in")
        #expect(problem.details?.contains("Invalid authentication credentials") == true)
    }

    @Test func aSignInThatEndsWithoutAResultSaysSo() async {
        let svc = service(RuleBasedRunner(), launcher: ScriptedLauncher(lines: ["not json"], exit: 2))
        await svc.signIn()
        guard case .failed(let problem)? = svc.result else { Issue.record("not failed"); return }
        #expect(problem.title == "Sign-in didn't finish")
    }

    @Test func theCodeGoesToTheEngineAndCancelStopsIt() async throws {
        let launcher = ScriptedLauncher(lines: [], holdOpen: true)
        let svc = service(RuleBasedRunner(), launcher: launcher, claude: nil)
        let task = Task { await svc.signIn() }
        while launcher.process == nil { await Task.yield() }
        #expect(svc.isSigningIn)
        svc.submitCode("  FAKE-CODE \n")
        svc.cancel()
        await task.value
        #expect(launcher.process?.sent == ["FAKE-CODE"])
        #expect(launcher.process?.terminated == true)
        #expect(launcher.launched?.arguments == ["auth", "sign-in", "--json"])
    }

    /// Closing the sheet cancels the task that started the sign-in. The engine is told to stop, and its
    /// last line still decides: a stop after the check passed stored the new sign-in.
    @Test func closingTheSheetStopsTheEngineAndReportsWhatItSaid() async throws {
        let ok = String(decoding: try Self.document("sign_in_ok"), as: UTF8.self)
        let launcher = ScriptedLauncher(lines: [], holdOpen: true, onTerminate: [ok])
        let svc = service(RuleBasedRunner(), launcher: launcher)
        let task = Task { await svc.signIn() }
        while launcher.process == nil { await Task.yield() }
        task.cancel()
        await task.value
        #expect(launcher.process?.terminated == true)
        #expect(svc.result == .signedIn && svc.status?.usesOwnSignIn == true)
        #expect(svc.phase == .idle)
    }

    /// A Cancel (or a closed sheet) while Scout is still looking for Claude Code is kept: the engine is
    /// never started.
    @Test(arguments: [false, true])
    func aStopBeforeTheEngineStartsIsKept(closeTheSheet: Bool) async throws {
        final class Looking { var started = false }
        let looking = Looking()
        let (gate, release) = AsyncStream<Void>.makeStream()
        let launcher = ScriptedLauncher(lines: try Self.eventLines())
        let svc = ClaudeSignInService(runner: RuleBasedRunner(), launcher: launcher, environment: [:],
                                      scoutctl: { Self.scoutctl },
                                      claudePath: {
                                          looking.started = true
                                          for await _ in gate { break }
                                          return "/opt/fake/bin/claude"
                                      })
        let task = Task { await svc.signIn() }
        while !looking.started { await Task.yield() }
        if closeTheSheet { task.cancel() } else { svc.cancel() }
        release.yield(())
        release.finish()
        await task.value
        #expect(launcher.launched == nil)
        guard case .failed(let problem)? = svc.result else { Issue.record("no result"); return }
        #expect(problem.title == "Sign-in cancelled" && problem.severity == .info)
        #expect(svc.phase == .idle)
    }

    @Test func aStopTheEngineDidntAnswerReadsAsCancelled() async throws {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["auth", "status", "--json"],
                  stdout: String(decoding: try Self.document("status_login"), as: UTF8.self))
        let launcher = ScriptedLauncher(lines: [], holdOpen: true, onTerminate: [])
        let svc = service(runner, launcher: launcher)
        let task = Task { await svc.signIn() }
        while launcher.process == nil { await Task.yield() }
        task.cancel()
        await task.value
        guard case .failed(let problem)? = svc.result else { Issue.record("no result"); return }
        #expect(problem.title == "Sign-in cancelled" && problem.severity == .info)
        #expect(!problem.title.contains("didn't finish"))
        #expect(runner.calls(to: "scoutctl") == [["auth", "status", "--json"]])  // re-read what is stored
        #expect(svc.status?.mode == .login && svc.phase == .idle)
    }

    @Test func aNewRequestStartsClean() async throws {
        let svc = service(RuleBasedRunner(), launcher: ScriptedLauncher(lines: try Self.eventLines()))
        await svc.signIn()
        #expect(svc.result == .signedIn)
        svc.clearResult()
        #expect(svc.result == nil)
    }

    @Test func signOutWhileASignInRunsOrWithALeftoverRecord() async throws {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["auth", "clear", "--json"],
                  stdout: String(decoding: try Self.document("clear_busy"), as: UTF8.self), exit: 2)
        let svc = service(runner)
        await svc.signOut()
        guard case .failed(let problem)? = svc.result else { Issue.record("not failed"); return }
        #expect(problem.title == "A sign-in is under way")

        let leftover = RuleBasedRunner()
        leftover.on(tool: "scoutctl", prefix: ["auth", "clear", "--json"], stdout: #"{"schema_version":1,"removed":true,"error":"The token was removed, but its record couldn't be.","status":{"schema_version":1,"mode":"login","store":"keychain","location":"x","created_at":null,"expires_at":null,"days_left":null,"expiring":false,"problems":[]}}"#)
        let other = service(leftover)
        await other.signOut()
        #expect(other.result == .signedOut)
    }

    @Test func checkAndSignOutRunOnlyTheirCommands() async throws {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["auth", "verify", "--json"],
                  stdout: String(decoding: try Self.document("verify_rejected"), as: UTF8.self), exit: 1)
        runner.on(tool: "scoutctl", prefix: ["auth", "clear", "--json"],
                  stdout: String(decoding: try Self.document("clear"), as: UTF8.self))
        let svc = service(runner)
        await svc.check()
        guard case .failed(let problem)? = svc.result else { Issue.record("not failed"); return }
        #expect(problem.title == "Claude didn't accept the sign-in scheduled runs use")
        await svc.signOut()
        #expect(svc.result == .signedOut && svc.status?.mode == .login)
        #expect(runner.calls(to: "scoutctl") == [["auth", "verify", "--json", "--claude-bin", "/opt/fake/bin/claude"],
                                                 ["auth", "clear", "--json"]])
    }

    @Test func noEngineNoCommand() async {
        let runner = RuleBasedRunner()
        let svc = ClaudeSignInService(runner: runner, launcher: ScriptedLauncher(lines: []), environment: [:],
                                      scoutctl: { nil })
        await svc.refresh()
        await svc.signIn()
        #expect(runner.calls.isEmpty)
        #expect(svc.readError == "Scout's engine isn't set up yet.")
    }

    // MARK: - What the app never does

    /// Every `scoutctl auth` command goes through `ClaudeSignInService.Command` (status, sign-in, verify, clear):
    /// an `"auth"` literal anywhere else fails, apart from `ClaudeCodeCLI`'s own `claude auth status`. And no app
    /// source reads or writes the keychain: the engine stores the sign-in, and the app never holds it.
    @Test func theAppRunsOnlyItsAuthCommandsAndNeverTouchesTheKeychain() throws {
        #expect(ClaudeSignInService.Command.allCases.map(\.rawValue) == ["status", "sign-in", "verify", "clear"])
        let source = URL(fileURLWithPath: #filePath)   // …/apps/macos/ScoutTests/Engine/ClaudeSignInTests.swift
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("Scout")
        let files = try #require(FileManager.default.enumerator(at: source, includingPropertiesForKeys: nil))
            .compactMap { $0 as? URL }.filter { $0.pathExtension == "swift" }
        #expect(files.count > 20)
        for file in files {
            let text = try String(contentsOf: file, encoding: .utf8)
            let auth = text.components(separatedBy: #""auth""#).count - 1
            switch file.lastPathComponent {
            case "ClaudeSignInService.swift", "ClaudeCodeCLI.swift": #expect(auth == 1, "\(file.lastPathComponent)")
            default: #expect(auth == 0, "\(file.lastPathComponent) has an \"auth\" literal outside ClaudeSignInService")
            }
            for banned in ["SecItemCopyMatching", "SecItemAdd", "kSecClassGenericPassword", "find-generic-password",
                           "CLAUDE_CODE_OAUTH_TOKEN", "NSPasteboard.general.setString"] where file.lastPathComponent.hasPrefix("ClaudeSignIn") {
                #expect(!text.contains(banned), "\(file.lastPathComponent) mentions \(banned)")
            }
            #expect(!text.contains("scout-claude-oauth-token"), "\(file.lastPathComponent) names the keychain item")
        }
    }

    /// The words the user reads say "sign in", never the engine's terms.
    @Test func plainWords() {
        var lines = [ClaudeSignIn.explanation(nil), ClaudeSignIn.cannotSignInTitle,
                     ClaudeSignIn.cannotSignInProblem(details: nil).fix ?? "",
                     ClaudeSignIn.cannotSignInProblem(details: nil, renew: true).title]
        for reason in ["cancelled", "timed_out", "no_claude", "cli_failed", "verify_rejected", "verify_failed",
                       "store_failed", "busy", "lock_failed", "cli_stuck", "something_new"] {
            let text = ClaudeSignIn.failureText(reason)
            lines += [text.title, text.fix]
        }
        for line in lines {
            for word in ["token", "scoutctl", "setup-token", "OAuth", "CLI", "_"] {
                #expect(!line.contains(word), "\"\(line)\" says \(word)")
            }
        }
    }
}

// MARK: - Doubles

/// A `LineProcessLaunching` that hands back one scripted process and records the launch.
@MainActor
final class ScriptedLauncher: LineProcessLaunching {
    let lines: [String]
    let exit: Int32
    let holdOpen: Bool
    let onTerminate: [String]?
    private(set) var launched: (arguments: [String], environment: [String: String])?
    private(set) var process: ScriptedLineProcess?

    /// `onTerminate`: what the engine prints when stopped; nil means its usual "cancelled" line.
    nonisolated init(lines: [String], exit: Int32 = 0, holdOpen: Bool = false, onTerminate: [String]? = nil) {
        self.lines = lines; self.exit = exit; self.holdOpen = holdOpen; self.onTerminate = onTerminate
    }

    func launch(executable: URL, arguments: [String], environment: [String: String]) throws -> any LineProcess {
        launched = (arguments, environment)
        let p = ScriptedLineProcess(lines: lines, exit: exit, holdOpen: holdOpen, onTerminate: onTerminate)
        process = p
        return p
    }
}

nonisolated final class ScriptedLineProcess: LineProcess, @unchecked Sendable {
    let lines: AsyncStream<String>
    private let continuation: AsyncStream<String>.Continuation
    private let exit: Int32
    private let onTerminate: [String]
    private let lock = NSLock()
    private var _sent: [String] = []
    private var _terminated = false

    var sent: [String] { lock.withLock { _sent } }
    var terminated: Bool { lock.withLock { _terminated } }

    init(lines: [String], exit: Int32, holdOpen: Bool, onTerminate: [String]? = nil) {
        var c: AsyncStream<String>.Continuation!
        self.lines = AsyncStream { c = $0 }
        continuation = c
        self.exit = exit
        self.onTerminate = onTerminate ?? [Self.cancelledLine]
        for line in lines { continuation.yield(line) }
        if !holdOpen { continuation.finish() }
    }

    func send(_ line: String) { lock.withLock { _sent.append(line) } }

    static let cancelledLine = #"{"schema_version":1,"event":"done","ok":false,"reason":"cancelled","message":"The sign-in was cancelled; nothing changed."}"#

    func terminate() {
        lock.withLock { _terminated = true }
        for line in onTerminate { continuation.yield(line) }
        continuation.finish()
    }

    func exitCode() async -> Int32 { terminated ? 1 : exit }
}
