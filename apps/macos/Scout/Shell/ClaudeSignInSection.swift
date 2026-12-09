import SwiftUI

/// Opens a sign-in sheet from anywhere in the main window: the health banner, the Health page, a failed
/// run. The flow says which: "Sign in to Claude again" (`.login`) or the fallback sign-in (`.token`).
/// nil where there is nothing to open it with (previews, tests).
private struct SignInToClaudeKey: EnvironmentKey {
    static let defaultValue: StableAction<ClaudeSignIn.Flow>? = nil
}

/// How scheduled runs sign in now (`auth status`'s mode), so a finding's button picks the right flow.
private struct ClaudeSignInModeKey: EnvironmentKey {
    static let defaultValue: ClaudeSignIn.Status.Mode? = nil
}

/// "Use my Claude login instead" from a finding: asks first, then removes the fallback sign-in Scout keeps,
/// so scheduled runs use the Claude login and its connectors. nil where there is nothing to run it with.
private struct UseClaudeLoginKey: EnvironmentKey {
    static let defaultValue: StableAction<Void>? = nil
}

extension EnvironmentValues {
    var useClaudeLogin: StableAction<Void>? {
        get { self[UseClaudeLoginKey.self] }
        set { self[UseClaudeLoginKey.self] = newValue }
    }

    var signInToClaude: StableAction<ClaudeSignIn.Flow>? {
        get { self[SignInToClaudeKey.self] }
        set { self[SignInToClaudeKey.self] = newValue }
    }

    var claudeSignInMode: ClaudeSignIn.Status.Mode? {
        get { self[ClaudeSignInModeKey.self] }
        set { self[ClaudeSignInModeKey.self] = newValue }
    }
}

/// A sign-in under way: the step, Cancel, the page link and the code field. Both flows show it.
struct ClaudeSignInProgress: View {
    @ObservedObject var service: ClaudeSignInService
    @State private var code = ""
    @Environment(\.openURL) private var openURL

    private var stepText: String {
        switch service.phase {
        case .signingIn(.verifying):
            return service.flow == .login ? "Checking the sign-in…"
                : "Checking the new sign-in with one short Claude question…"
        case .signingIn(.waitingForBrowser): return "Approve Scout in your browser. This window updates when you're done."
        default: return "Opening your browser…"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text(stepText).font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 8)
                Button("Cancel") { service.cancel() }
                    .buttonStyle(.ds(.secondary, size: .small))
                    .accessibilityHint("Stops the sign-in.")
            }
            if service.phase != .signingIn(.verifying) {
                if let page = service.signInPage {
                    Button("Browser didn't open? Open the sign-in page") { openURL(page) }
                        .buttonStyle(.ds(.link, size: .small))
                }
                if service.asksForCode {
                    HStack(spacing: 8) {
                        TextField("Code from the sign-in page, if it shows one", text: $code)
                            .dsField()
                            .onSubmit(submitCode)
                            .accessibilityLabel("Code from the sign-in page")
                        Button("Continue", action: submitCode)
                            .buttonStyle(.ds(.secondary, size: .small))
                            .disabled(code.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                }
            }
        }
        .padding(.vertical, 12)
    }

    private func submitCode() {
        service.submitCode(code)
        code = ""
    }
}

/// How the last sign-in, check or sign-out ended: a tick and a line, or the problem.
struct ClaudeSignInResultRow: View {
    let result: ClaudeSignInService.Result
    /// What the last fallback sign-in or check counted of the claude.ai connectors (#917).
    var connectors: ClaudeSignIn.Connectors? = nil

    var body: some View {
        switch result {
        case .failed(let problem):
            ProblemView(problem: problem, style: .inline)
                .padding(.vertical, 8)
        default:
            HStack(spacing: 8) {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(DS.Status.ok).accessibilityHidden(true)
                Text(ClaudeSignInPanel.successText(result, connectors: connectors)).font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.vertical, 12)
        }
    }
}

/// "Your Claude login": when it ends, and "Sign in to Claude again". Settings leads with it; the
/// main window's sheet shows it for a login finding.
struct ClaudeLoginPanel: View {
    @ObservedObject var service: ClaudeSignInService
    /// The sheet has its own "Open browser" button.
    var showsButton = true

    static let title = "Your Claude login"

    private var mine: Bool { service.flow == .login }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            SettingsRow(title: Self.title, help: service.readError ?? Self.help(service.status)) {
                HStack(spacing: 10) {
                    if service.status != nil || service.readError == nil {
                        DSPill(ClaudeSignIn.loginSummary(service.status?.login), tone: Self.tone(service.status?.login))
                    }
                    if showsButton && !(service.isSigningIn && mine) {
                        Button(ClaudeSignIn.loginButtonTitle) { Task { await service.signIn(.login) } }
                            .buttonStyle(.ds(Self.urgent(service.status?.login) ? .primary : .secondary, size: .small))
                            .disabled(service.isBusy)
                            .accessibilityHint("Opens your browser to sign in to Claude again.")
                    }
                }
            }
            if service.isSigningIn && mine { ClaudeSignInProgress(service: service) }
            if mine, let result = service.result { ClaudeSignInResultRow(result: result, connectors: service.connectors) }
        }
        .task { if service.status == nil && service.phase == .idle { await service.refresh() } }
    }

    /// The line under the title.
    static func help(_ status: ClaudeSignIn.Status?) -> String {
        if status?.mode == .token {
            return "Scheduled runs use the fallback sign-in below, so they don't get your claude.ai connectors."
        }
        guard let login = status?.login, login.isKnown else {
            return "Scout couldn't check your Claude login. Scheduled runs use it to reach Claude and your claude.ai connectors."
        }
        guard login.isClaudeLogin else {
            return "You're signed out of Claude, so scheduled runs can't start. Sign in again in your browser."
        }
        let who = login.email.map { " Signed in as \($0)." } ?? ""
        return "Scheduled runs use your Claude login, with your claude.ai connectors. It ends every few weeks: sign in again before it does.\(who)"
    }

    /// The login ends within 5 days, has ended, or is signed out.
    static func urgent(_ login: ClaudeSignIn.Login?) -> Bool {
        guard let login, login.isKnown else { return false }
        guard login.isClaudeLogin else { return true }
        return (login.daysLeft ?? Int.max) <= 5
    }

    static func tone(_ login: ClaudeSignIn.Login?) -> DS.PillTone {
        guard let login, login.isKnown else { return .warn }
        guard login.isClaudeLogin else { return .err }
        if let days = login.daysLeft, days < 0 { return .err }
        return urgent(login) ? .warn : .ok
    }
}

/// The fallback sign-in row, its progress and its result (#894): a long-lived sign-in scheduled runs
/// keep, without claude.ai connectors. Settings, the setup flow's last step and the fallback sheet
/// all show this one view over `ClaudeSignInService`.
struct ClaudeSignInPanel: View {
    @ObservedObject var service: ClaudeSignInService
    @State private var confirmingSignOut = false

    static let title = "Fallback sign-in for scheduled runs"

    /// A login sign-in shows its progress and result in its own panel.
    private var mine: Bool { service.flow != .login }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            SettingsRow(title: Self.title, help: service.readError ?? ClaudeSignIn.explanation(service.status)) {
                HStack(spacing: 10) {
                    if let status = service.status {
                        DSPill(ClaudeSignIn.summary(status), tone: Self.tone(status),
                               symbol: status.usesOwnSignIn && !status.expiring ? "checkmark" : nil)
                    }
                    if !(service.isSigningIn && mine) {
                        Button(signInLabel) { Task { await service.signIn(.token) } }
                            .buttonStyle(.ds(primarySignIn ? .primary : .secondary, size: .small))
                            .disabled(service.isBusy)
                            .accessibilityHint("Opens your browser to approve. Scheduled runs then keep their own sign-in for a year, without claude.ai connectors.")
                    }
                }
            }
            if service.isSigningIn && mine { ClaudeSignInProgress(service: service) }
            if mine, let result = service.result { ClaudeSignInResultRow(result: result, connectors: service.connectors) }
            if service.status?.usesOwnSignIn == true && !service.isSigningIn { ownSignInActions }
        }
        .task { if service.status == nil && service.phase == .idle { await service.refresh() } }
        .confirmationDialog(ClaudeSignIn.signOutQuestion, isPresented: $confirmingSignOut) {
            Button(ClaudeSignIn.signOutTitle) { Task { await service.signOut() } }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(ClaudeSignIn.signOutConfirmation)
        }
    }

    /// The fallback is never the first choice: primary only when the one runs use needs renewing.
    private var primarySignIn: Bool { service.needsRenewal }

    private var signInLabel: String {
        if service.needsRenewal { return "Renew sign-in" }
        return service.status?.usesOwnSignIn == true ? "Sign in again" : ClaudeSignIn.fallbackButtonTitle
    }

    static func successText(_ result: ClaudeSignInService.Result, connectors: ClaudeSignIn.Connectors? = nil) -> String {
        let none = connectors?.loaded == false ? " It gets none of your claude.ai connectors (Granola, Slack, Gmail…)." : ""
        switch result {
        case .signedIn: return "Signed in. Claude answered a test question, so the next scheduled run can start.\(none)"
        case .signedInAgain(let outcome): return ClaudeSignIn.loginSuccessText(outcome)
        case .checked: return "Scheduled runs can sign in: Claude answered a test question.\(none)"
        case .signedOut: return "Scheduled runs use your Claude login again."
        case .failed: return ""
        }
    }

    private var ownSignInActions: some View {
        HStack(spacing: 12) {
            Button(service.phase == .checking ? "Checking…" : "Check now") { Task { await service.check() } }
                .buttonStyle(.ds(.secondary, size: .small))
                .disabled(service.isBusy)
                .accessibilityHint("Asks Claude one short question the way scheduled runs sign in.")
            Button(ClaudeSignIn.signOutTitle) { confirmingSignOut = true }
                .buttonStyle(.ds(.link, size: .small))
                .disabled(service.isBusy)
            Spacer()
        }
        .padding(.vertical, 12)
    }

    static func tone(_ status: ClaudeSignIn.Status) -> DS.PillTone {
        if !status.problems.isEmpty || status.isExpired { return .err }
        if status.expiring || !status.usesOwnSignIn { return .warn }
        return .ok
    }
}

/// Settings ▸ Engine's cards: the Claude login first, then the fallback sign-in.
struct ClaudeSignInSection: View {
    @ObservedObject var service: ClaudeSignInService

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            caption("CLAUDE SIGN-IN")
            SettingsCard { ClaudeLoginPanel(service: service) }
                .padding(.bottom, 14)
            caption("FALLBACK SIGN-IN (NO CONNECTORS)")
            SettingsCard { ClaudeSignInPanel(service: service) }
        }
        .padding(.bottom, 22)
    }

    private func caption(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption2, weight: .medium))
            .tracking(0.08 * 10)
            .foregroundStyle(DS.Ink.p4)
            .padding(.horizontal, 4)
    }
}

/// The sheet the main window's sign-in buttons open. The fallback sheet starts at once; the login
/// sheet first says which account and date, and opens the browser on "Open browser" (spec §6.3).
struct ClaudeSignInSheet: View {
    @ObservedObject var service: ClaudeSignInService
    var flow: ClaudeSignIn.Flow = .token
    let close: () -> Void
    /// How many times "Open browser" was chosen. The login sign-in runs in the sheet's own task (keyed by
    /// this), like the fallback's: closing the window cancels it, and the engine is told to stop.
    @State private var started = 0

    private var succeeded: Bool {
        switch service.result {
        case .signedIn, .signedInAgain: return true
        default: return false
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(ClaudeSignIn.buttonTitle(flow)).dsFont(.title, .serif, weight: .medium).foregroundStyle(DS.Ink.p1)
                .accessibilityAddTraits(.isHeader)
            Text(flow == .login ? Self.loginIntro(service.status?.login)
                 : "Scheduled runs keep a sign-in of their own for a year. They don't get your claude.ai connectors with it. Approve Scout once in your browser; nothing to copy or paste.")
                .font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
            if flow == .token { ConnectorsWarning() }
            SettingsCard {
                if flow == .login {
                    ClaudeLoginPanel(service: service, showsButton: false)
                } else {
                    ClaudeSignInPanel(service: service)
                }
            }
            HStack {
                Spacer()
                Button(succeeded ? "Done" : (service.isSigningIn ? "Cancel" : "Close")) {
                    if service.isSigningIn { service.cancel() }
                    close()
                }
                .buttonStyle(succeeded ? .dsPrimary : .dsSecondary)
                .keyboardShortcut(.cancelAction)
                if flow == .login && !succeeded && !service.isSigningIn {
                    Button("Open browser") { started += 1 }
                        .buttonStyle(.dsPrimary)
                        .disabled(service.isBusy)
                        .keyboardShortcut(.defaultAction)
                }
            }
        }
        .padding(24)
        .frame(width: 560)
        .background(DS.Paper.base)
        .task {
            // Every request starts clean. The fallback starts at once: the buttons that open it mean runs
            // can't sign in. A sign-in already running (from Settings) keeps going, and the panel shows it.
            service.clearResult()
            await service.refresh()
            if flow == .token { await service.signIn(.token) }
        }
        .task(id: started) { await Self.loginTask(service: service, started: started) }
    }

    /// The login sign-in "Open browser" asked for, run in the sheet's task: nothing until it is chosen.
    static func loginTask(service: ClaudeSignInService, started: Int) async {
        guard started > 0 else { return }
        await service.signIn(.login)
    }

    /// "Scout's scheduled runs use your Claude login, which ends Dec 12. Your browser will open to sign
    /// in as alex@example.com."
    static func loginIntro(_ login: ClaudeSignIn.Login?, now: Date = Date()) -> String {
        var first = "Scout's scheduled runs use your Claude login"
        if let login, login.isClaudeLogin, let ends = login.endsAt {
            first += ends < now ? ", which ended \(ClaudeSignIn.shortDate(ends))." : ", which ends \(ClaudeSignIn.shortDate(ends))."
        } else if let login, login.isKnown, !login.isClaudeLogin {
            first += ", and you're signed out."
        } else {
            first += "."
        }
        let who = login?.email.map { "Your browser will open to sign in as \($0)." } ?? "Your browser will open to sign in."
        return "\(first) \(who)"
    }
}

/// Before the browser step: a run on the long-lived sign-in loses the user's claude.ai connectors.
struct ConnectorsWarning: View {
    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(DS.Status.warn).accessibilityHidden(true)
            Text(ClaudeSignIn.connectorsWarning)
                .font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Warning: \(ClaudeSignIn.connectorsWarning)")
    }
}

/// A reminder across the Control Center while the fallback sign-in scheduled runs keep is in its last 30 days,
/// or past them, with the same button (#894). Hidden otherwise, and for the rest of the session once dismissed.
struct ClaudeSignInRenewalBanner: View {
    @ObservedObject var service: ClaudeSignInService
    let signIn: @MainActor () -> Void
    @State private var dismissed = false

    static let accessibilityIdentifier = "claude-sign-in-renewal-banner"

    var body: some View {
        Group {
            if !dismissed, service.needsRenewal, let status = service.status {
                ProblemView(problem: Self.problem(status),
                            actions: [ProblemAction(ClaudeSignIn.fallbackButtonTitle, perform: signIn)],
                            style: .banner,
                            onDismiss: { dismissed = true })
                    .accessibilityIdentifier(Self.accessibilityIdentifier)
                    .padding(.bottom, 16)
            }
        }
        .task { if service.status == nil { await service.refresh() } }
    }

    static func problem(_ status: ClaudeSignIn.Status) -> Problem {
        if status.isExpired { return ClaudeSignIn.cannotSignInProblem(details: nil) }
        var problem = ClaudeSignIn.cannotSignInProblem(details: nil, renew: true)
        if let days = status.daysLeft {
            problem.title = days <= 1 ? "Scheduled runs' Claude sign-in expires tomorrow"
                : "Scheduled runs' Claude sign-in expires in \(days) days"
        }
        return problem
    }
}
