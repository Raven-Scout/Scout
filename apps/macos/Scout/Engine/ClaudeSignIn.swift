import Foundation

/// How scheduled runs sign in to Claude (#894), as the engine's `scoutctl auth … --json` reports it.
///
/// A contract: `ScoutTests/Fixtures/claude-auth.json` is a byte copy of the engine's generated
/// `plugin/engine/tests/fixtures/contract/claude-auth.json` (`contract.yml` compares them). Every
/// document carries `schema_version`; a newer one than this build knows is refused, so the card
/// says to update instead of guessing. No document ever carries the sign-in's secret: the engine
/// runs `claude setup-token` or `claude auth login`, checks and stores the result itself, and the app
/// only reads these.
///
/// Two ways to sign scheduled runs in: the interactive Claude login (`Flow.login`, "Sign in to Claude
/// again", `scoutctl auth login`), which keeps claude.ai connectors, and the fallback long-lived token
/// (`Flow.token`, `scoutctl auth sign-in`), which lasts a year but runs get no connectors with it.
nonisolated enum ClaudeSignIn {
    /// The newest `schema_version` this build reads.
    static let schemaVersion = 1

    /// Which sign-in a button starts.
    enum Flow: Sendable, Equatable {
        /// Sign in to the interactive Claude login again (`scoutctl auth login`).
        case login
        /// The fallback long-lived sign-in (`scoutctl auth sign-in`).
        case token
    }

    /// The interactive Claude login, as `claude auth status` described it (the `login` block).
    struct Login: Equatable, Sendable {
        /// The CLI's sign-in method: `claude.ai` is the login runs use; `none` is signed out; `unknown`
        /// is "couldn't check" (with `problem`).
        let method: String
        let loggedIn: Bool
        let endsAt: Date?
        let daysLeft: Int?
        /// The account's email, for "sign in as …" only.
        let email: String?
        let problem: String?

        /// The methods Scout knows (the engine's `KNOWN_METHODS`). A signed-in login with any other is
        /// "couldn't check", not "signed out": a newer Claude Code may rename the claude.ai login.
        static let knownMethods: Set<String> = ["claude.ai", "none", "oauth_token", "api_key"]

        var isClaudeLogin: Bool { method == "claude.ai" && loggedIn }
        var isKnown: Bool { method != "unknown" && (!loggedIn || Self.knownMethods.contains(method)) }
    }

    /// `scoutctl auth status --json`.
    struct Status: Equatable, Sendable {
        enum Mode: String, Sendable { case token, login }
        let mode: Mode
        let createdAt: Date?
        let expiresAt: Date?
        let daysLeft: Int?
        /// Inside the last 30 days, or past them: time to renew.
        let expiring: Bool
        /// Why the stored sign-in couldn't be checked (a locked Keychain, …), in the engine's words.
        let problems: [String]
        /// The interactive Claude login, when the engine read it (`auth status`, `auth login`).
        var login: Login? = nil

        var usesOwnSignIn: Bool { mode == .token }
        var isExpired: Bool { (daysLeft ?? 0) < 0 && mode == .token && expiresAt != nil }
    }

    /// How many of the user's claude.ai connectors the checked sign-in loaded (`claude_ai_connectors`). Claude Code
    /// loads them only for a Claude login, never for a long-lived token, so runs that use the token get none.
    struct Connectors: Equatable, Sendable {
        let loaded: Bool
        let servers: Int
        let tools: Int
    }

    /// One line of `scoutctl auth sign-in --json`.
    enum Event: Equatable, Sendable {
        case started
        /// The browser should be open; `url` is the sign-in page when the engine saw it.
        case waitingForBrowser(url: URL?)
        /// The page may show a code to type in.
        case codePrompt
        /// One short Claude call checks the new sign-in.
        case verifying
        case done(Outcome)
    }

    /// The last line of `scoutctl auth sign-in --json`.
    struct Outcome: Equatable, Sendable {
        let ok: Bool
        /// ok | no_claude | cancelled | timed_out | cli_failed | no_token | verify_rejected | verify_failed |
        /// store_failed; anything newer reads as a generic failure.
        let reason: String
        /// The engine's own sentence, for Details only.
        let message: String
        let status: Status?
        /// The check's own reason when it ran (`verify.reason`: ok | rejected | network | timed_out |
        /// no_claude | failed), so a failed check isn't always blamed on the connection.
        var checkReason: String? = nil
        /// What the check counted; nil when it didn't count (an older engine, a failed check).
        var connectors: Connectors? = nil
        /// `auth login`: the login as read after the sign-in, whatever the outcome.
        var login: Login? = nil
        /// `auth login`: the new login is in a different Claude organization than the old one.
        var accountChanged = false
        /// `auth login`: runs are pinned to another organization (nil until the engine can tell).
        var runsOrgDiffers: Bool? = nil
        /// `auth login`: a stored fallback sign-in still outranks the login for scheduled runs.
        var tokenStored = false
        /// `auth login`: whether the login moved, on every ending (a sign-in stopped after the browser step
        /// may still have renewed it); nil when the engine couldn't tell, or is older than the field.
        var renewed: Bool? = nil
    }

    /// `scoutctl auth verify --json`.
    struct Check: Equatable, Sendable {
        let ok: Bool
        /// ok | rejected | network | timed_out | no_claude | failed
        let reason: String
        let message: String
        let status: Status?
        var connectors: Connectors? = nil
    }

    /// `scoutctl auth clear --json`.
    struct SignOut: Equatable, Sendable {
        let removed: Bool
        let error: String?
        let status: Status?
        /// A sign-in was under way, so nothing was touched.
        var busy = false
        /// Scout's sign-in lock file can't be used (`error` names it), so nothing was touched.
        var lockFailed = false
    }

    // MARK: Parsing

    private struct WireLogin: Decodable {
        let method: String?
        let logged_in: Bool?
        let ends_at: String?
        let days_left: Int?
        let email: String?
        let problem: String?
    }

    private struct WireStatus: Decodable {
        let schema_version: Int?
        let mode: String
        let created_at: String?
        let expires_at: String?
        let days_left: Int?
        let expiring: Bool?
        let problems: [String]?
        let login: WireLogin?
    }

    private struct WireConnectors: Decodable {
        let loaded: Bool
        let servers: Int
        let tools: Int
    }

    private struct WireVerify: Decodable {
        let reason: String?
        let claude_ai_connectors: WireConnectors?
    }

    private struct WireLine: Decodable {
        let schema_version: Int
        let verify: WireVerify?
        let busy: Bool?
        let lock_failed: Bool?
        let event: String?
        let url: String?
        let ok: Bool?
        let reason: String?
        let message: String?
        let removed: Bool?
        let error: String?
        let status: WireStatus?
        let login: WireLogin?
        let account_changed: Bool?
        let runs_org_differs: Bool?
        let token_stored: Bool?
        let renewed: Bool?
        let claude_ai_connectors: WireConnectors?
    }

    private static func connectors(_ w: WireConnectors?) -> Connectors? {
        w.map { Connectors(loaded: $0.loaded, servers: $0.servers, tools: $0.tools) }
    }

    private static func login(_ w: WireLogin?) -> Login? {
        guard let w else { return nil }
        return Login(method: w.method ?? "unknown", loggedIn: w.logged_in ?? false,
                     endsAt: RunLedgerTime.parse(w.ends_at), daysLeft: w.days_left, email: w.email, problem: w.problem)
    }

    private static func status(_ w: WireStatus?) -> Status? {
        guard let w, (w.schema_version ?? schemaVersion) <= schemaVersion,
              let mode = Status.Mode(rawValue: w.mode) else { return nil }
        return Status(mode: mode, createdAt: RunLedgerTime.parse(w.created_at),
                      expiresAt: RunLedgerTime.parse(w.expires_at), daysLeft: w.days_left,
                      expiring: w.expiring ?? false, problems: w.problems ?? [], login: login(w.login))
    }

    private static func line(_ data: Data) -> WireLine? {
        guard let w = try? JSONDecoder().decode(WireLine.self, from: data), w.schema_version <= schemaVersion
        else { return nil }
        return w
    }

    /// `auth status --json`, or nil when it isn't that document (an older engine, an error) or is too new.
    static func parseStatus(_ data: Data) -> Status? {
        guard let w = try? JSONDecoder().decode(WireStatus.self, from: data), w.schema_version != nil else { return nil }
        return status(w)
    }

    /// One `auth sign-in --json` line, or nil for a line this build doesn't read.
    static func parseEvent(_ data: Data) -> Event? {
        guard let w = line(data), let event = w.event else { return nil }
        switch event {
        case "started": return .started
        case "waiting_for_browser": return .waitingForBrowser(url: w.url.flatMap(signInPage))
        case "code_prompt": return .codePrompt
        case "verifying": return .verifying
        case "done":
            guard let ok = w.ok else { return nil }
            return .done(Outcome(ok: ok, reason: w.reason ?? "failed", message: w.message ?? "", status: status(w.status),
                                 checkReason: w.verify?.reason, connectors: connectors(w.verify?.claude_ai_connectors), login: login(w.login),
                                 accountChanged: w.account_changed ?? false, runsOrgDiffers: w.runs_org_differs,
                                 tokenStored: w.token_stored ?? false, renewed: w.renewed))
        default: return nil
        }
    }

    static func parseCheck(_ data: Data) -> Check? {
        guard let w = line(data), let ok = w.ok else { return nil }
        return Check(ok: ok, reason: w.reason ?? "failed", message: w.message ?? "", status: status(w.status),
                     connectors: connectors(w.claude_ai_connectors))
    }

    static func parseSignOut(_ data: Data) -> SignOut? {
        guard let w = line(data), let removed = w.removed else { return nil }
        return SignOut(removed: removed, error: w.error, status: status(w.status), busy: w.busy ?? false,
                       lockFailed: w.lock_failed ?? false)
    }

    /// The sign-in page, only when it is Claude's own (https, a claude.ai / claude.com / anthropic.com host,
    /// no user or password part, a port that is a number). The host must be plain letters, digits, dots
    /// and hyphens: an address whose text merely ends in a trusted name (`evil.example\\.claude.ai`,
    /// `evil.example%2f.claude.ai`) is refused, whatever the URL parser makes of it. The engine applies
    /// the same rule (`claude_sign_in.is_sign_in_url`).
    static func signInPage(_ raw: String) -> URL? {
        guard let url = URL(string: raw), url.scheme?.lowercased() == "https", url.user == nil, url.password == nil,
              let host = url.host(percentEncoded: true)?.lowercased(), !host.isEmpty,
              host.unicodeScalars.allSatisfy({ hostCharacters.contains($0) })
        else { return nil }
        let trusted = ["claude.ai", "claude.com", "anthropic.com"]
        return trusted.contains { host == $0 || host.hasSuffix("." + $0) } ? url : nil
    }

    private static let hostCharacters = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyz0123456789.-")

    // MARK: Which failures this fixes

    /// The run-ledger failure classes a run gets when it couldn't sign in to Claude: an expired or
    /// signed-out login (`oauth_expired`), and a login the run couldn't refresh (`auth_race`, #893).
    /// Both are worded as a sign-in problem; only `oauth_expired` offers a sign-in (`signInFlow`).
    static let signInFailureClasses: Set<String> = ["oauthexpired", "authrace"]

    static func isSignInFailure(_ failureClass: String?) -> Bool {
        guard let failureClass else { return false }
        return signInFailureClasses.contains(DisplayName.normalized(failureClass))
    }

    /// Which sign-in fixes a run that failed with `failureClass`, by how runs sign in now (`mode`):
    /// an expired login (`oauth_expired`) is fixed by signing in again, or, when runs use the fallback
    /// sign-in, by renewing that. Nothing for `auth_race`: signing in again doesn't fix a login a run
    /// couldn't refresh, and the fallback would cost every run its connectors (decided 2026-12-08).
    static func signInFlow(failureClass: String?, mode: Status.Mode?) -> Flow? {
        guard let failureClass, DisplayName.normalized(failureClass) == "oauthexpired" else { return nil }
        return mode == .token ? .token : .login
    }

    /// Which sign-in fixes `finding`, or nil when none does (an unknown id offers nothing).
    /// `runs.failing` names no failure class of its own: the newest failed run in `runs` decides.
    static func signInFlow(for finding: RunHealth.Finding, runs: [RunLedgerEntry] = [],
                           mode: Status.Mode? = nil) -> Flow? {
        switch finding.id {
        case "auth.login_ending", "connectors.unavailable": return .login
        case "auth.expired": return mode == .token ? .token : .login
        case "auth.token_expiring", "auth.token_unreadable": return .token
        case "runs.failing":
            let newestFailure = runs.filter { $0.outcome == "failed" }.max { $0.finishedAt < $1.finishedAt }
            return signInFlow(failureClass: newestFailure?.failureClass, mode: mode)
        default: return nil
        }
    }

    /// Whether `finding` is fixed by "Use my Claude login instead": runs lose their connectors to the
    /// fallback sign-in Scout keeps (`connectors.off_by_token` with runs on the stored token). Signing in again
    /// doesn't fix that. When the fallback comes from where runs start, not from Scout, nothing here removes it.
    static func offersLoginInstead(_ finding: RunHealth.Finding, mode: Status.Mode?) -> Bool {
        finding.id == "connectors.off_by_token" && mode == .token
    }

    // MARK: Plain words

    /// What the user reads: the one title for every sign-in failure, wherever it shows.
    static let cannotSignInTitle = "Scheduled runs can't sign in to Claude"
    /// The button for the login: the default way to fix a sign-in.
    static let loginButtonTitle = "Sign in to Claude again"
    /// The button for the fallback sign-in (no connectors).
    static let fallbackButtonTitle = "Set up the fallback sign-in"
    static let signOutTitle = "Use my Claude login instead"
    /// Said before a switch to the long-lived sign-in, and while runs use it.
    static let connectorsWarning = "Scheduled runs that use this sign-in get none of your claude.ai connectors (Granola, Slack, Gmail…): Claude Code loads those only for your Claude login. Connections you set up yourself in Claude Code still work."
    static let signOutQuestion = "Use your Claude login for scheduled runs?"
    static let signOutConfirmation = "Scout removes the sign-in scheduled runs keep, so they get your claude.ai connectors again. Your Claude login expires, and runs stop when it does until you sign in again."

    static func buttonTitle(_ flow: Flow) -> String { flow == .login ? loginButtonTitle : fallbackButtonTitle }

    /// The login problem the banner, the Health page and a run show: ended, or ending soon.
    static func loginProblem(details: String?, ending: Bool = false) -> Problem {
        if ending {
            return Problem(severity: .warning,
                           title: "Your Claude login for scheduled runs ends soon",
                           impact: "When it ends, scheduled runs stop until you sign in again.",
                           fix: "Choose \(loginButtonTitle) and approve in your browser.",
                           details: details)
        }
        return Problem(severity: .error,
                       title: cannotSignInTitle,
                       impact: "Your Claude login has ended or was signed out, so scheduled runs stop until you sign in again.",
                       fix: "Choose \(loginButtonTitle) and approve in your browser.",
                       details: details)
    }

    /// When the login ends, in a short date ("Dec 12").
    static func shortDate(_ date: Date) -> String {
        date.formatted(.dateTime.month(.abbreviated).day())
    }

    /// The login in a short line: "Ends Dec 12", "Ended Dec 12", "Signed out", "Couldn't check".
    static func loginSummary(_ login: Login?, now: Date = Date()) -> String {
        guard let login, login.isKnown else { return "Couldn't check" }
        guard login.isClaudeLogin else { return "Signed out" }
        guard let ends = login.endsAt else { return "Signed in" }
        return ends < now ? "Ended \(shortDate(ends))" : "Ends \(shortDate(ends))"
    }

    /// Whether a finished "Sign in to Claude again" left a renewed login: it said so, or it was stopped
    /// after the browser step (cancelled, timed out) yet the login moved anyway.
    static func renewedLogin(_ o: Outcome) -> Bool {
        o.ok || (o.renewed == true && o.login?.isClaudeLogin == true)
    }

    /// A finished "Sign in to Claude again", in plain words: the outcome's own line, plus what changed.
    static func loginSuccessText(_ o: Outcome) -> String {
        var lines = [o.login?.endsAt.map { "Signed in. Runs can use your Claude login until \(shortDate($0))." }
                     ?? "Signed in. Runs can use your Claude login."]
        if o.accountChanged {
            lines.append("You signed in to a different Claude organization than before. Scheduled runs will use it.")
        }
        if o.runsOrgDiffers == true {
            lines.append("Scheduled runs are set to use a different Claude organization than the one you signed in to.")
        }
        if o.tokenStored {
            lines.append("Scheduled runs still use the fallback sign-in (no connectors) until Scout can switch them over.")
        }
        return lines.joined(separator: " ")
    }

    /// A failed "Sign in to Claude again", in plain words. It never assumes the old login survived:
    /// the engine read the login back, and the words follow what it found.
    static func loginFailureText(_ o: Outcome) -> (title: String, fix: String) {
        let still: String
        if let login = o.login, login.isClaudeLogin {
            if o.renewed == false {
                still = login.endsAt.map { "Nothing changed: your login still ends \(shortDate($0))." } ?? "Nothing changed."
            } else {
                still = login.endsAt.map { "Your login ends \(shortDate($0))." } ?? "You're still signed in to Claude."
            }
        } else if let login = o.login, login.isKnown {
            still = "You're signed out of Claude now: scheduled runs will fail until you sign in."
        } else if o.reason == "cancelled" || o.reason == "busy" {
            still = "Nothing changed."
        } else {
            still = "Scout couldn't check your Claude login."
        }
        switch o.reason {
        case "busy", "lock_failed", "no_claude":
            let base = failureText(o.reason)
            return (base.title, base.fix)
        case "cli_stuck": return ("Claude Code didn't stop", "\(still) Try again; if it keeps happening, restart your Mac.")
        case "cancelled": return ("Sign-in cancelled", "\(still) Choose \(loginButtonTitle) to try again.")
        case "timed_out":
            return ("Sign-in took too long", "\(still) Choose \(loginButtonTitle) and finish in your browser within 15 minutes.")
        case "cli_failed":
            return ("Sign-in didn't finish", "\(still) If you declined in the browser, choose \(loginButtonTitle) to try again.")
        case "not_signed_in":
            return ("Claude isn't signed in", "\(still) Choose \(loginButtonTitle) and sign in with the account that has your Claude plan.")
        case "unchanged":
            return ("Your login wasn't renewed", "\(still) Choose \(loginButtonTitle) to try again.")
        case "status_failed":
            return ("Scout couldn't confirm the sign-in", "Claude said you're signed in, but Scout couldn't check. Try again in a minute.")
        default:
            return ("Sign-in didn't work", "\(still) Try again; if it keeps happening, copy the details for support.")
        }
    }

    /// Failures where Details offers doing it by hand in Terminal: the only place Terminal is named.
    static let loginTerminalReasons: Set<String> = ["no_claude", "cli_failed", "cli_stuck"]
    static let loginTerminalHint = "Do it in Terminal: claude auth login"

    /// The sign-in problem the banner, the Health page and a run show, with the engine's words in Details.
    static func cannotSignInProblem(details: String?, renew: Bool = false) -> Problem {
        if renew {
            return Problem(severity: .warning,
                           title: "Scheduled runs' Claude sign-in expires soon",
                           impact: "When it expires, scheduled runs stop until you sign in again.",
                           fix: "Choose \(fallbackButtonTitle) to renew it for another year.",
                           details: details)
        }
        return Problem(severity: .error,
                       title: cannotSignInTitle,
                       impact: "Scheduled runs stop until they can sign in. Your Claude login on this Mac can't be refreshed by a run that starts on its own.",
                       fix: "Choose \(fallbackButtonTitle) and approve in your browser. Scheduled runs then keep their own sign-in for a year.",
                       details: details)
    }

    /// A failed sign-in, in plain words, by the engine's reason (and, for a failed check, the check's).
    /// The engine's own sentence goes in the problem's details, not here.
    static func failureText(_ reason: String, checkReason: String? = nil) -> (title: String, fix: String) {
        switch reason {
        case "busy":
            return ("Another sign-in is already under way", "Finish or cancel the sign-in that's running, then try again.")
        case "lock_failed":
            return lockFailedText
        case "cli_stuck":
            return ("Claude Code didn't stop", "Nothing changed. Try again; if it keeps happening, restart your Mac.")
        case "verify_failed" where checkReason == "network" || checkReason == "timed_out":
            return ("Scout couldn't reach Claude to check the new sign-in", "Nothing changed. Check your internet connection, then try again.")
        case "verify_failed" where checkReason == "no_claude":
            return ("Scout couldn't find Claude Code", "Nothing changed. Check the Claude program in Settings ▸ Advanced, then try again.")
        case "cancelled":
            return ("Sign-in cancelled", "Nothing changed. Choose \(fallbackButtonTitle) to try again.")
        case "timed_out":
            return ("Sign-in took too long", "Nothing changed. Choose \(fallbackButtonTitle) and finish in your browser within 15 minutes.")
        case "no_claude":
            return ("Scout couldn't find Claude Code", "Check the Claude program in Settings ▸ Advanced, then try again.")
        case "cli_failed":
            return ("Sign-in didn't finish", "Nothing changed. If you declined in the browser, choose \(fallbackButtonTitle) to try again.")
        case "verify_rejected":
            return ("Claude didn't accept the new sign-in", "Nothing changed. Check that you signed in with the account that has your Claude plan, then try again.")
        case "verify_failed":
            return ("Scout couldn't check the new sign-in", "Nothing changed. Try again; if it keeps happening, copy the details for support.")
        case "store_failed":
            return ("Scout couldn't save the sign-in", "Nothing changed. Make sure your Mac's keychain is unlocked, then try again.")
        default:
            return ("Sign-in didn't work", "Nothing changed. Try again; if it keeps happening, copy the details for support.")
        }
    }

    /// Scout's sign-in lock file (in `~/.config/scout`) can't be used, so every try fails the same way
    /// until it is fixed. The engine's message, shown as the details, names the file and what is wrong.
    static let lockFailedText = (
        title: "A file is in the way of the sign-in",
        fix: "Nothing changed. Scout keeps a small file in the .config/scout folder in your home folder so two sign-ins can't clash, and it can't use it. The details say which file and why; fix that, then try again."
    )

    /// The status in a short line: "Uses your Claude login" or "Own sign-in until 7 Dec 2027".
    static func summary(_ status: Status, now: Date = Date()) -> String {
        guard status.usesOwnSignIn else { return "Uses your Claude login" }
        guard let expires = status.expiresAt else { return "Own sign-in (expiry unknown)" }
        let date = expires.formatted(date: .abbreviated, time: .omitted)
        return expires < now ? "Own sign-in expired on \(date)" : "Own sign-in until \(date)"
    }

    /// The explanation under the row title.
    static func explanation(_ status: Status?) -> String {
        guard let status else {
            return "Scheduled runs need to sign in to Claude while you're away. Scout can give them a sign-in of their own that lasts a year."
        }
        if status.usesOwnSignIn {
            let created = status.createdAt.map { " Set up on \($0.formatted(date: .abbreviated, time: .omitted))." } ?? ""
            let renew = status.expiring ? " It expires soon: sign in again to renew it." : ""
            return "Scheduled runs use their own Claude sign-in, kept in your Mac's keychain, which gets none of your claude.ai connectors.\(created)\(renew)"
        }
        return "Scheduled runs use your Claude login, which expires, and a run that starts on its own can't renew it. Sign in once and scheduled runs keep their own sign-in for a year, but that sign-in gets none of your claude.ai connectors (Granola, Slack, Gmail…)."
    }
}
