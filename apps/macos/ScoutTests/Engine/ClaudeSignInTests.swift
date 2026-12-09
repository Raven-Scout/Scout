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

    /// The interactive login's block (`auth status`) and `auth login`'s documents (Sign in to Claude again).
    @Test func decodesTheLoginBlockAndLoginDocuments() throws {
        let status = try #require(ClaudeSignIn.parseStatus(try Self.document("status_with_login")))
        let login = try #require(status.login)
        #expect(login.isClaudeLogin && login.isKnown && login.daysLeft == 5 && login.email == "alex@example.com")
        #expect(login.endsAt == ISO8601DateFormatter().date(from: "2026-12-12T09:00:00Z"))
        let unknown = try #require(ClaudeSignIn.parseStatus(try Self.document("status_login_unknown"))?.login)
        #expect(!unknown.isKnown && unknown.problem == "status_timeout" && unknown.endsAt == nil)
        let out = try #require(ClaudeSignIn.parseStatus(try Self.document("status_signed_out"))?.login)
        #expect(out.isKnown && !out.isClaudeLogin)

        guard case .done(let ok)? = ClaudeSignIn.parseEvent(try Self.document("login_ok")),
              case .done(let changed)? = ClaudeSignIn.parseEvent(try Self.document("login_account_changed")),
              case .done(let stored)? = ClaudeSignIn.parseEvent(try Self.document("login_token_stored")),
              case .done(let failed)? = ClaudeSignIn.parseEvent(try Self.document("login_cli_failed"))
        else { Issue.record("not done lines"); return }
        #expect(ok.ok && ok.login?.daysLeft == 33 && !ok.accountChanged && !ok.tokenStored && ok.runsOrgDiffers == nil)
        #expect(ok.status?.login?.isClaudeLogin == true)
        #expect(changed.accountChanged && stored.tokenStored && stored.status?.mode == .token)
        #expect(!failed.ok && failed.reason == "cli_failed" && failed.login?.isClaudeLogin == false)
    }

    /// An engine from before the login block, or a status that never read it, says "couldn't check".
    @Test func aStatusWithoutLoginIsUnknown() throws {
        let status = try #require(ClaudeSignIn.parseStatus(try Self.document("status_login")))
        #expect(status.login == nil)
        #expect(ClaudeSignIn.loginSummary(nil) == "Couldn't check")
        let now = try #require(ISO8601DateFormatter().date(from: "2026-12-07T09:00:00Z"))
        let login = try #require(ClaudeSignIn.parseStatus(try Self.document("status_with_login"))?.login)
        #expect(ClaudeSignIn.loginSummary(login, now: now).hasPrefix("Ends "))
        #expect(ClaudeSignIn.loginSummary(login, now: now.addingTimeInterval(30 * 86_400)).hasPrefix("Ended "))
        let out = try #require(ClaudeSignIn.parseStatus(try Self.document("status_signed_out"))?.login)
        #expect(ClaudeSignIn.loginSummary(out) == "Signed out")
    }

    /// A failed "Sign in to Claude again" says what the engine read back, never "nothing changed" when the
    /// login is gone.
    @Test func loginFailureWordsTellTheTruth() throws {
        guard case .done(let cancelled)? = ClaudeSignIn.parseEvent(try Self.document("login_cancelled")),
              case .done(let declined)? = ClaudeSignIn.parseEvent(try Self.document("login_cli_failed")),
              case .done(let notIn)? = ClaudeSignIn.parseEvent(try Self.document("login_not_signed_in")),
              case .done(let busy)? = ClaudeSignIn.parseEvent(try Self.document("login_busy"))
        else { Issue.record("not done lines"); return }
        let kept = ClaudeSignIn.loginFailureText(cancelled)
        #expect(kept.title == "Sign-in cancelled" && kept.fix.hasPrefix("Nothing changed: your login still ends"))
        let gone = ClaudeSignIn.loginFailureText(declined)
        #expect(gone.fix.hasPrefix("You're signed out of Claude now") && !gone.fix.contains("Nothing changed"))
        #expect(ClaudeSignIn.loginFailureText(notIn).title == "Claude isn't signed in")
        #expect(ClaudeSignIn.loginFailureText(busy).title == "Another sign-in is already under way")
        let problem = ClaudeSignInService.loginProblem(declined)
        #expect(problem.details?.contains("claude auth login") == true)   // Terminal is named in Details only
        #expect(!(problem.fix ?? "").contains("Terminal"))
        #expect(ClaudeSignInService.loginProblem(cancelled).severity == .info)
        #expect(ClaudeSignInService.loginProblem(cancelled).details?.contains("Terminal") == false)
        #expect(cancelled.renewed == false)
    }

    /// "Login successful" with the login ending as before is "nothing changed", not "signed in"; a sign-in
    /// stopped after the browser step that renewed the login says it was renewed.
    @Test func renewedDecidesWhatChanged() throws {
        guard case .done(let ok)? = ClaudeSignIn.parseEvent(try Self.document("login_ok")),
              case .done(let unchanged)? = ClaudeSignIn.parseEvent(try Self.document("login_unchanged")),
              case .done(let late)? = ClaudeSignIn.parseEvent(try Self.document("login_cancelled_renewed"))
        else { Issue.record("not done lines"); return }
        #expect(ok.renewed == true)
        #expect(!unchanged.ok && unchanged.reason == "unchanged" && unchanged.renewed == false)
        let same = ClaudeSignIn.loginFailureText(unchanged)
        #expect(same.title == "Your login wasn't renewed" && same.fix.hasPrefix("Nothing changed: your login still ends"))
        #expect(late.reason == "cancelled" && late.renewed == true)
        #expect(ClaudeSignIn.renewedLogin(ok) && ClaudeSignIn.renewedLogin(late) && !ClaudeSignIn.renewedLogin(unchanged))
        // An older engine without the field: nothing is claimed either way.
        let old = ClaudeSignIn.Outcome(ok: false, reason: "cancelled", message: "", status: nil,
                                       login: unchanged.login)
        #expect(old.renewed == nil && ClaudeSignIn.loginFailureText(old).fix.hasPrefix("Your login ends"))
    }

    @Test func loginSuccessSaysWhatChanged() throws {
        guard case .done(let ok)? = ClaudeSignIn.parseEvent(try Self.document("login_ok")),
              case .done(let changed)? = ClaudeSignIn.parseEvent(try Self.document("login_account_changed")),
              case .done(let stored)? = ClaudeSignIn.parseEvent(try Self.document("login_token_stored"))
        else { Issue.record("not done lines"); return }
        #expect(ClaudeSignIn.loginSuccessText(ok).hasPrefix("Signed in. Runs can use your Claude login until "))
        #expect(!ClaudeSignIn.loginSuccessText(ok).contains("organization"))
        #expect(ClaudeSignIn.loginSuccessText(changed).contains("different Claude organization"))
        #expect(ClaudeSignIn.loginSuccessText(stored).contains("fallback sign-in"))
        #expect(!ClaudeSignIn.loginSuccessText(ok).contains("alex@example.com"))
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

    @Test func signInFailureClassesAreWordedAsSignIn() {
        #expect(ClaudeSignIn.isSignInFailure("auth_race"))
        #expect(ClaudeSignIn.isSignInFailure("oauth_expired"))
        #expect(!ClaudeSignIn.isSignInFailure("rate_limited") && !ClaudeSignIn.isSignInFailure(nil))
    }

    /// Spec §6.2: which sign-in each finding offers, by how runs sign in now. An unknown id offers nothing.
    @Test(arguments: [
        ("auth.login_ending", nil, ClaudeSignIn.Flow.login),
        ("auth.login_ending", .token, .login),
        ("connectors.unavailable", .login, .login),
        ("auth.expired", nil, .login),
        ("auth.expired", .login, .login),
        ("auth.expired", .token, .token),
        ("auth.token_expiring", .token, .token),
        ("auth.token_unreadable", .token, .token),
    ] as [(String, ClaudeSignIn.Status.Mode?, ClaudeSignIn.Flow)])
    func signInFlowTable(_ id: String, _ mode: ClaudeSignIn.Status.Mode?, _ flow: ClaudeSignIn.Flow) {
        #expect(ClaudeSignIn.signInFlow(for: finding(id), mode: mode) == flow, "\(id) \(String(describing: mode))")
    }

    /// Runs that lose their connectors to the fallback sign-in are fixed by dropping it, not by signing in
    /// again: "Use my Claude login instead" while Scout keeps the fallback, plain words (no button) when it
    /// comes from where runs start. No engine command or variable name shows next to a button.
    @Test func connectorsOffByTokenOffersTheLoginInstead() throws {
        let off = finding("connectors.off_by_token")
        #expect(ClaudeSignIn.signInFlow(for: off, mode: .token) == nil)
        #expect(ClaudeSignIn.signInFlow(for: off, mode: .login) == nil)
        #expect(ClaudeSignIn.offersLoginInstead(off, mode: .token))
        #expect(!ClaudeSignIn.offersLoginInstead(off, mode: .login) && !ClaudeSignIn.offersLoginInstead(off, mode: nil))
        #expect(!ClaudeSignIn.offersLoginInstead(finding("connectors.unavailable"), mode: .token))

        let stored = try #require(RunOutcomeDisplay.connectorProblem(off, mode: .token))
        #expect(stored.title == "Scheduled runs don't get your claude.ai connectors")
        #expect(stored.fix?.contains(ClaudeSignIn.signOutTitle) == true)
        let inherited = try #require(RunOutcomeDisplay.connectorProblem(off, mode: .login))
        #expect(inherited.fix?.contains(ClaudeSignIn.signOutTitle) == false && inherited.fix?.contains("Details") == true)
        let unavailable = try #require(RunOutcomeDisplay.connectorProblem(finding("connectors.unavailable"), mode: .login))
        #expect(unavailable.fix?.contains(ClaudeSignIn.loginButtonTitle) == true)
        for problem in [stored, inherited, unavailable] {
            let shown = [problem.title, problem.impact ?? "", problem.fix ?? ""].joined(separator: " ")
            for word in ["scoutctl", "claude auth", "CLAUDE_CODE_OAUTH_TOKEN", "Terminal"] {
                #expect(!shown.contains(word), "\(word) in \(shown)")
            }
            #expect(problem.details?.contains("scoutctl auth setup-token") == true)   // the engine's words, in Details
        }
        #expect(RunOutcomeDisplay.connectorProblem(finding("auth.expired"), mode: .login) == nil)

        let banner = try #require(RunOutcomeDisplay.banner(redHealth([off]), mode: .token))
        #expect(banner.signIn == nil && banner.useLogin)
        #expect(banner.problem.title == stored.title && banner.problem.fix == stored.fix)
        let signIn = StableAction { (_: ClaudeSignIn.Flow) in }
        let useLogin = StableAction { (_: Void) in }
        #expect(RunHealthBanner.actions(flow: nil, useLogin: true, signIn: signIn, useClaudeLogin: useLogin,
                                        openHealth: {}).map(\.title) == [ClaudeSignIn.signOutTitle, "Open Health"])
        #expect(RunHealthBanner.actions(flow: nil, useLogin: true, signIn: signIn, useClaudeLogin: nil,
                                        openHealth: {}).map(\.title) == ["Open Health"])
        let env = try #require(RunOutcomeDisplay.banner(redHealth([off]), mode: .login))
        #expect(!env.useLogin && env.signIn == nil)
        let gone = try #require(RunOutcomeDisplay.banner(redHealth([finding("connectors.unavailable")]), mode: .login))
        #expect(gone.signIn == .login && gone.problem.title == unavailable.title)
    }

    @Test func runsFailingFollowsTheNewestFailureAndAuthRaceOffersNothing() {
        let expired = [entry("rate_limited", at: 100), entry("oauth_expired", at: 200), entry("ok", outcome: "ok", at: 50)]
        #expect(ClaudeSignIn.signInFlow(for: finding("runs.failing"), runs: expired) == .login)
        #expect(ClaudeSignIn.signInFlow(for: finding("runs.failing"), runs: expired, mode: .token) == .token)
        let raced = [entry("rate_limited", at: 100), entry("auth_race", at: 200)]
        #expect(ClaudeSignIn.signInFlow(for: finding("runs.failing"), runs: raced) == nil)
        #expect(ClaudeSignIn.signInFlow(for: finding("runs.failing"), runs: raced, mode: .token) == nil)
        let limited = [entry("oauth_expired", at: 100), entry("rate_limited", at: 200)]
        #expect(ClaudeSignIn.signInFlow(for: finding("runs.failing"), runs: limited) == nil)
        for id in ["scheduler.stalled", "org_settings", "something.new"] {
            #expect(ClaudeSignIn.signInFlow(for: finding(id)) == nil)
        }
        #expect(ClaudeSignIn.signInFlow(failureClass: "auth_race", mode: .login) == nil)
        #expect(ClaudeSignIn.signInFlow(failureClass: "oauth_expired", mode: .login) == .login)
        #expect(ClaudeSignIn.signInFlow(failureClass: "oauth_expired", mode: .token) == .token)
        #expect(ClaudeSignIn.signInFlow(failureClass: nil, mode: nil) == nil)
    }

    @Test func theBannerOffersSignInAgainForLoginEnding() throws {
        let banner = try #require(RunOutcomeDisplay.banner(redHealth([finding("auth.login_ending")]), mode: .login))
        #expect(banner.signIn == .login)
        #expect(banner.problem.title == "Scheduled runs can't sign in to Claude")   // red: the day itself
        #expect(banner.problem.fix?.contains("Sign in to Claude again") == true)
        let signIn = StableAction { (_: ClaudeSignIn.Flow) in }
        let actions = RunHealthBanner.actions(flow: banner.signIn, signIn: signIn, openHealth: {})
        #expect(actions.map(\.title) == ["Sign in to Claude again", "Open Health"])
        let soon = RunOutcomeDisplay.signInProblem(finding("auth.login_ending", severity: "yellow"), flow: .login)
        #expect(soon.title == "Your Claude login for scheduled runs ends soon" && soon.severity == .warning)

        let expired = try #require(RunOutcomeDisplay.banner(redHealth([finding("auth.expired")]), mode: .login))
        #expect(expired.signIn == .login && expired.problem.fix?.contains("Sign in to Claude again") == true)
        #expect(expired.problem.details?.contains("scoutctl auth setup-token") == true)   // the engine's words stay in Details
        #expect(!(expired.problem.fix ?? "").contains("scoutctl"))
    }

    @Test func theBannerOffersTheFallbackForATokenExpiring() throws {
        let banner = try #require(RunOutcomeDisplay.banner(redHealth([finding("auth.token_expiring")]), mode: .token))
        #expect(banner.signIn == .token)
        let signIn = StableAction { (_: ClaudeSignIn.Flow) in }
        #expect(RunHealthBanner.actions(flow: banner.signIn, signIn: signIn, openHealth: {}).map(\.title)
                == ["Set up the fallback sign-in", "Open Health"])
        #expect(RunHealthBanner.actions(flow: nil, signIn: signIn, openHealth: {}).map(\.title) == ["Open Health"])
        // Without the environment action (a preview, a test host) the banner keeps only Open Health.
        #expect(RunHealthBanner.actions(flow: .login, signIn: nil, openHealth: {}).map(\.title) == ["Open Health"])

        // Review Focus 5: a streak whose newest failure is auth_race offers no sign-in.
        let raced = redHealth([finding("runs.failing")])
        #expect(RunOutcomeDisplay.banner(raced, runs: [entry("auth_race", at: 1)])?.signIn == nil)
        #expect(RunOutcomeDisplay.banner(raced, runs: [entry("auth_race", at: 1)], mode: .token)?.signIn == nil)
        #expect(RunOutcomeDisplay.banner(raced, runs: [entry("timeout", at: 1)])?.signIn == nil)
        #expect(RunOutcomeDisplay.banner(raced, runs: [entry("oauth_expired", at: 1)])?.signIn == .login)
    }

    /// Review of this PR: an auth_race streak used to fall back to the engine's own fix ("store a long-lived
    /// token … scoutctl auth setup-token"), which is the advice §6.2 dropped. The words now say signing in
    /// again doesn't fix it; the engine's sentence stays under Details.
    @Test func anAuthRaceStreakSaysSigningInDoesntFixIt() throws {
        let streak = RunHealth.Finding(id: "runs.failing", severity: "red", since: nil, summary: "3 runs failed.",
                                       fix: "or store a long-lived token for scheduled runs: scoutctl auth setup-token",
                                       source: "ledger", detail: nil)
        let banner = try #require(RunOutcomeDisplay.banner(redHealth([streak]), runs: [entry("auth_race", at: 1)]))
        #expect(banner.signIn == nil)
        #expect(banner.problem.title == "Scheduled runs can't sign in to Claude")
        let fix = banner.problem.fix ?? ""
        #expect(fix.contains("doesn't fix this one"))
        for word in ["token", "scoutctl", "Sign in to Claude again"] { #expect(!fix.contains(word), "\(word)") }
        #expect(banner.problem.details?.contains("scoutctl auth setup-token") == true)
        let row = try #require(RunOutcomeDisplay.raceProblem(streak, runs: [entry("auth_race", at: 1)]))
        #expect(row.fix == banner.problem.fix)
        #expect(RunOutcomeDisplay.raceProblem(streak, runs: [entry("timeout", at: 1)]) == nil)
    }

    @Test func aRunThatCouldntSignInSaysSoInItsRow() {
        let expired = Problem(failureClass: "oauth_expired")
        #expect(expired.impact?.hasPrefix("Scheduled runs can't sign in to Claude") == true)
        #expect(expired.fix?.contains("Sign in to Claude again") == true)
        let raced = Problem(failureClass: "auth_race")
        #expect(raced.impact?.hasPrefix("Scheduled runs can't sign in to Claude") == true)
        #expect(raced.fix?.contains("doesn't fix this one") == true)
        #expect(!(raced.fix ?? "").contains("Sign in"))
        for problem in [expired, raced] { #expect(!(problem.fix ?? "").contains("Terminal")) }
        // The run's row offers the button only for an expired login.
        let line = HealthPanelModel.line(RunLedgerEntry(slot: "briefing", startedAt: Date(), finishedAt: Date(),
                                                        exitCode: 1, outcome: "failed", failureClass: "auth_race"))
        #expect(line.failureClass == "auth_race")
        #expect(ClaudeSignIn.signInFlow(failureClass: line.failureClass, mode: .login) == nil)
    }

    @Test func theLoginSheetNamesTheAccountAndDate() throws {
        let now = try #require(ISO8601DateFormatter().date(from: "2026-12-07T09:00:00Z"))
        let login = try #require(ClaudeSignIn.parseStatus(try Self.document("status_with_login"))?.login)
        let intro = ClaudeSignInSheet.loginIntro(login, now: now)
        #expect(intro.hasPrefix("Scout's scheduled runs use your Claude login, which ends "))
        #expect(intro.hasSuffix("Your browser will open to sign in as alex@example.com."))
        #expect(ClaudeSignInSheet.loginIntro(nil) == "Scout's scheduled runs use your Claude login. Your browser will open to sign in.")
        #expect(ClaudeSignInPanel.successText(.signedInAgain(ClaudeSignIn.Outcome(ok: true, reason: "ok", message: "",
                                                                                 status: nil, login: login)))
                .hasPrefix("Signed in. Runs can use your Claude login until "))
        #expect(ClaudeLoginPanel.urgent(login))   // 5 days left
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
        #expect(svc.result == .signedIn && svc.flow == .token)
        #expect(svc.status?.usesOwnSignIn == true)
        #expect(svc.signInPage?.host == "claude.ai")
        #expect(svc.phase == .idle && !svc.asksForCode)
        #expect(launcher.launched?.arguments == ["auth", "sign-in", "--json", "--claude-bin", "/opt/fake/bin/claude"])
        #expect(launcher.launched?.environment["SCOUT_DATA_DIR"] == "/tmp/vault")
    }

    static func loginLines(_ done: String = "login_ok") throws -> [String] {
        let events = try #require(try fixture()["login_events"] as? [Any])
        return try events.map { String(decoding: try JSONSerialization.data(withJSONObject: $0), as: UTF8.self) }
            + [String(decoding: try document(done), as: UTF8.self)]
    }

    @Test func signInAgainRunsAuthLoginAndEndsSignedInAgain() async throws {
        let launcher = ScriptedLauncher(lines: try Self.loginLines())
        let svc = service(RuleBasedRunner(), launcher: launcher)
        await svc.signIn(.login)
        guard case .signedInAgain(let outcome)? = svc.result else { Issue.record("not signed in again"); return }
        #expect(outcome.login?.daysLeft == 33)
        #expect(svc.flow == .login)
        #expect(svc.status?.login?.daysLeft == 33 && svc.status?.mode == .login)
        #expect(svc.signInPage?.host == "claude.ai" && svc.phase == .idle)
        #expect(launcher.launched?.arguments == ["auth", "login", "--json", "--claude-bin", "/opt/fake/bin/claude"])

        let failing = ScriptedLauncher(lines: try Self.loginLines("login_cli_failed"))
        let other = service(RuleBasedRunner(), launcher: failing)
        await other.signIn(.login)
        guard case .failed(let problem)? = other.result else { Issue.record("not failed"); return }
        #expect(problem.title == "Sign-in didn't finish" && problem.fix?.hasPrefix("You're signed out") == true)
        #expect(other.status?.login?.isClaudeLogin == false)

        // Stopped after the browser step, yet the login moved: that is a sign-in, not a failure.
        let late = service(RuleBasedRunner(), launcher: ScriptedLauncher(lines: try Self.loginLines("login_cancelled_renewed")))
        await late.signIn(.login)
        guard case .signedInAgain? = late.result else { Issue.record("a renewed login read as failed"); return }
        let same = service(RuleBasedRunner(), launcher: ScriptedLauncher(lines: try Self.loginLines("login_unchanged")))
        await same.signIn(.login)
        guard case .failed(let unchanged)? = same.result else { Issue.record("unchanged read as signed in"); return }
        #expect(unchanged.title == "Your login wasn't renewed")

        // The fallback flow still runs sign-in and ends .signedIn.
        let token = service(RuleBasedRunner(), launcher: ScriptedLauncher(lines: try Self.eventLines()))
        await token.signIn(.token)
        #expect(token.result == .signedIn && token.flow == .token)
    }

    /// Review of this PR: `verify`, `clear` and the fallback's documents carry no login block, and the
    /// login card must not flip to "Couldn't check" after them; and their results belong to the fallback card.
    @Test func otherDocumentsKeepTheLoginAndTheirOwnCard() async throws {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["auth", "status", "--json"],
                  stdout: String(decoding: try Self.document("status_with_login"), as: UTF8.self))
        runner.on(tool: "scoutctl", prefix: ["auth", "verify", "--json"],
                  stdout: String(decoding: try Self.document("verify_rejected"), as: UTF8.self), exit: 1)
        runner.on(tool: "scoutctl", prefix: ["auth", "clear", "--json"],
                  stdout: String(decoding: try Self.document("clear"), as: UTF8.self))
        let svc = service(runner, launcher: ScriptedLauncher(lines: try Self.loginLines()))
        await svc.refresh()
        await svc.signIn(.login)
        #expect(svc.flow == .login)
        await svc.check()
        #expect(svc.flow == .token)
        #expect(svc.status?.login?.isClaudeLogin == true)
        await svc.signIn(.login)
        await svc.signOut()
        #expect(svc.flow == .token && svc.result == .signedOut)
        #expect(svc.status?.login?.daysLeft == 33)   // the login the sign-in read back, kept
    }

    /// Review of this PR: a signed-in login whose method Scout doesn't know is "couldn't check", not
    /// "signed out" (spec §4.2); a newer Claude Code may rename the claude.ai login.
    @Test func anUnknownLoginMethodIsCouldntCheck() {
        let renamed = ClaudeSignIn.Login(method: "claude.ai-v2", loggedIn: true, endsAt: Date(), daysLeft: 9,
                                         email: nil, problem: nil)
        #expect(!renamed.isKnown && !renamed.isClaudeLogin)
        #expect(ClaudeSignIn.loginSummary(renamed) == "Couldn't check")
        let token = ClaudeSignIn.Login(method: "oauth_token", loggedIn: true, endsAt: nil, daysLeft: nil,
                                       email: nil, problem: nil)
        #expect(token.isKnown && !token.isClaudeLogin)
        let out = ClaudeSignIn.Login(method: "none", loggedIn: false, endsAt: nil, daysLeft: nil, email: nil, problem: nil)
        #expect(out.isKnown && ClaudeSignIn.loginSummary(out) == "Signed out")
        let gone = ClaudeSignIn.Outcome(ok: false, reason: "cli_failed", message: "", status: nil, login: renamed)
        #expect(!ClaudeSignIn.loginFailureText(gone).fix.contains("signed out"))
    }

    /// An engine from before `auth login` exits on "No such command" without a result line.
    @Test func anEngineWithoutAuthLoginSaysUpdate() async {
        let svc = service(RuleBasedRunner(), launcher: ScriptedLauncher(lines: [], exit: 2))
        await svc.signIn(.login)
        guard case .failed(let problem)? = svc.result else { Issue.record("not failed"); return }
        #expect(problem.fix?.contains("Update Scout's engine") == true)
        #expect(problem.details?.contains("auth login") == true)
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

    /// The login sheet's "Open browser" runs in the sheet's own task too (`ClaudeSignInSheet.loginTask`):
    /// closing the window stops `auth login`, and the line it ends with decides.
    @Test func closingTheLoginSheetStopsAuthLogin() async throws {
        let cancelled = String(decoding: try Self.document("login_cancelled"), as: UTF8.self)
        let launcher = ScriptedLauncher(lines: [], holdOpen: true, onTerminate: [cancelled])
        let svc = service(RuleBasedRunner(), launcher: launcher)
        let task = Task { await ClaudeSignInSheet.loginTask(service: svc, started: 1) }
        while launcher.process == nil { await Task.yield() }
        #expect(launcher.launched?.arguments.prefix(2) == ["auth", "login"])
        task.cancel()
        await task.value
        #expect(launcher.process?.terminated == true)
        guard case .failed(let problem)? = svc.result else { Issue.record("not failed"); return }
        #expect(problem.title == "Sign-in cancelled" && svc.phase == .idle)
        // Before "Open browser" the sheet's task starts nothing.
        let idle = ScriptedLauncher(lines: [])
        await ClaudeSignInSheet.loginTask(service: service(RuleBasedRunner(), launcher: idle), started: 0)
        #expect(idle.launched == nil)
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

    /// Every `scoutctl auth` command goes through `ClaudeSignInService.Command` (status, sign-in, login, verify, clear):
    /// an `"auth"` literal anywhere else fails, apart from `ClaudeCodeCLI`'s own `claude auth status`. And no app
    /// source reads or writes the keychain: the engine stores the sign-in, and the app never holds it.
    @Test func theAppRunsOnlyItsAuthCommandsAndNeverTouchesTheKeychain() throws {
        #expect(ClaudeSignInService.Command.allCases.map(\.rawValue) == ["status", "sign-in", "login", "verify", "clear"])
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
        let login = ClaudeSignIn.Login(method: "claude.ai", loggedIn: true, endsAt: Date(), daysLeft: 3, email: nil, problem: nil)
        for reason in ["cancelled", "timed_out", "no_claude", "cli_failed", "cli_stuck", "not_signed_in", "status_failed",
                       "busy", "lock_failed", "something_new"] {
            for read in [login, nil] {
                let text = ClaudeSignIn.loginFailureText(ClaudeSignIn.Outcome(ok: false, reason: reason, message: "",
                                                                              status: nil, login: read))
                lines += [text.title, text.fix]
            }
        }
        lines += [ClaudeSignIn.loginProblem(details: nil).fix ?? "", ClaudeSignIn.loginProblem(details: nil, ending: true).title]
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
