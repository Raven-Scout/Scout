import Foundation

/// How scheduled runs sign in to Claude (#894), as the engine's `scoutctl auth … --json` reports it.
///
/// A contract: `ScoutTests/Fixtures/claude-auth.json` is a byte copy of the engine's generated
/// `plugin/engine/tests/fixtures/contract/claude-auth.json` (`contract.yml` compares them). Every
/// document carries `schema_version`; a newer one than this build knows is refused, so the card
/// says to update instead of guessing. No document ever carries the sign-in's secret: the engine
/// runs `claude setup-token`, checks and stores its result itself, and the app only reads these.
nonisolated enum ClaudeSignIn {
    /// The newest `schema_version` this build reads.
    static let schemaVersion = 1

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

    private struct WireStatus: Decodable {
        let schema_version: Int?
        let mode: String
        let created_at: String?
        let expires_at: String?
        let days_left: Int?
        let expiring: Bool?
        let problems: [String]?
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
        let claude_ai_connectors: WireConnectors?
    }

    private static func connectors(_ w: WireConnectors?) -> Connectors? {
        w.map { Connectors(loaded: $0.loaded, servers: $0.servers, tools: $0.tools) }
    }

    private static func status(_ w: WireStatus?) -> Status? {
        guard let w, (w.schema_version ?? schemaVersion) <= schemaVersion,
              let mode = Status.Mode(rawValue: w.mode) else { return nil }
        return Status(mode: mode, createdAt: RunLedgerTime.parse(w.created_at),
                      expiresAt: RunLedgerTime.parse(w.expires_at), daysLeft: w.days_left,
                      expiring: w.expiring ?? false, problems: w.problems ?? [])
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
                                 checkReason: w.verify?.reason, connectors: connectors(w.verify?.claude_ai_connectors)))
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
    static let signInFailureClasses: Set<String> = ["oauthexpired", "authrace"]

    static func isSignInFailure(_ failureClass: String?) -> Bool {
        guard let failureClass else { return false }
        return signInFailureClasses.contains(DisplayName.normalized(failureClass))
    }

    /// Run-health findings about the sign-in itself: rejected or expired, about to expire, unreadable.
    static let signInFindingIDs: Set<String> = ["auth.expired", "auth.token_expiring", "auth.token_unreadable"]

    /// Whether `finding` is fixed by signing in again. `runs.failing` is, when the newest failed run in
    /// `runs` failed to sign in: the finding names no failure class of its own.
    static func isSignInFinding(_ finding: RunHealth.Finding, runs: [RunLedgerEntry] = []) -> Bool {
        if signInFindingIDs.contains(finding.id) { return true }
        guard finding.id == "runs.failing" else { return false }
        let newestFailure = runs.filter { $0.outcome == "failed" }.max { $0.finishedAt < $1.finishedAt }
        return isSignInFailure(newestFailure?.failureClass)
    }

    // MARK: Plain words

    /// What the user reads: the one title for every sign-in failure, wherever it shows.
    static let cannotSignInTitle = "Scheduled runs can't sign in to Claude"
    static let buttonTitle = "Sign in with Claude"
    static let signOutTitle = "Use my Claude login instead"
    /// Said before a switch to the long-lived sign-in, and while runs use it.
    static let connectorsWarning = "Scheduled runs that use this sign-in get none of your claude.ai connectors (Granola, Slack, Gmail…): Claude Code loads those only for your Claude login. Connections you set up yourself in Claude Code still work."

    /// The sign-in problem the banner, the Health page and a run show, with the engine's words in Details.
    static func cannotSignInProblem(details: String?, renew: Bool = false) -> Problem {
        if renew {
            return Problem(severity: .warning,
                           title: "Scheduled runs' Claude sign-in expires soon",
                           impact: "When it expires, scheduled runs stop until you sign in again.",
                           fix: "Choose \(buttonTitle) to renew it for another year.",
                           details: details)
        }
        return Problem(severity: .error,
                       title: cannotSignInTitle,
                       impact: "Scheduled runs stop until they can sign in. Your Claude login on this Mac can't be refreshed by a run that starts on its own.",
                       fix: "Choose \(buttonTitle) and approve in your browser. Scheduled runs then keep their own sign-in for a year.",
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
            return ("Sign-in cancelled", "Nothing changed. Choose \(buttonTitle) to try again.")
        case "timed_out":
            return ("Sign-in took too long", "Nothing changed. Choose \(buttonTitle) and finish in your browser within 15 minutes.")
        case "no_claude":
            return ("Scout couldn't find Claude Code", "Check the Claude program in Settings ▸ Advanced, then try again.")
        case "cli_failed":
            return ("Sign-in didn't finish", "Nothing changed. If you declined in the browser, choose \(buttonTitle) to try again.")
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
