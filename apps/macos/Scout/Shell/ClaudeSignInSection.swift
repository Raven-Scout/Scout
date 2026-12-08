import SwiftUI

/// Opens the "Sign in with Claude" sheet from anywhere in the main window: the health banner, the
/// Health page, a failed run. nil where there is nothing to open it with (previews, tests).
private struct SignInToClaudeKey: EnvironmentKey {
    static let defaultValue: StableAction<Void>? = nil
}

extension EnvironmentValues {
    var signInToClaude: StableAction<Void>? {
        get { self[SignInToClaudeKey.self] }
        set { self[SignInToClaudeKey.self] = newValue }
    }
}

/// The "Claude sign-in for scheduled runs" row, its progress and its result (#894). Settings ▸ Engine,
/// the setup flow's last step and the sign-in sheet all show this one view over `ClaudeSignInService`.
struct ClaudeSignInPanel: View {
    @ObservedObject var service: ClaudeSignInService
    @State private var code = ""
    @State private var confirmingSignOut = false
    @Environment(\.openURL) private var openURL

    static let title = "Claude sign-in for scheduled runs"

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            SettingsRow(title: Self.title, help: service.readError ?? ClaudeSignIn.explanation(service.status)) {
                HStack(spacing: 10) {
                    if let status = service.status {
                        DSPill(ClaudeSignIn.summary(status), tone: Self.tone(status),
                               symbol: status.usesOwnSignIn && !status.expiring ? "checkmark" : nil)
                    }
                    if !service.isSigningIn {
                        Button(signInLabel) { Task { await service.signIn() } }
                            .buttonStyle(.ds(primarySignIn ? .primary : .secondary, size: .small))
                            .disabled(service.isBusy)
                            .accessibilityHint("Opens your browser to approve. Scheduled runs then keep their own sign-in for a year.")
                    }
                }
            }
            if service.isSigningIn { progress }
            if let result = service.result { resultRow(result) }
            if service.status?.usesOwnSignIn == true && !service.isSigningIn { ownSignInActions }
        }
        .task { if service.status == nil && service.phase == .idle { await service.refresh() } }
        .confirmationDialog("Use your Claude login for scheduled runs?", isPresented: $confirmingSignOut) {
            Button(ClaudeSignIn.signOutTitle) { Task { await service.signOut() } }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Scout removes the sign-in scheduled runs keep, so they get your claude.ai connectors again. Your Claude login expires, and runs stop when it does until you sign in again.")
        }
    }

    private var primarySignIn: Bool { service.status?.usesOwnSignIn != true || service.needsRenewal }

    private var signInLabel: String {
        if service.needsRenewal { return "Renew sign-in" }
        return service.status?.usesOwnSignIn == true ? "Sign in again" : ClaudeSignIn.buttonTitle
    }

    private var stepText: String {
        switch service.phase {
        case .signingIn(.verifying): return "Checking the new sign-in with one short Claude question…"
        case .signingIn(.waitingForBrowser): return "Approve Scout in your browser. This window updates when you're done."
        default: return "Opening your browser…"
        }
    }

    private var progress: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text(stepText).font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
                Spacer(minLength: 8)
                Button("Cancel") { service.cancel() }
                    .buttonStyle(.ds(.secondary, size: .small))
                    .accessibilityHint("Stops the sign-in. Nothing changes.")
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

    @ViewBuilder
    private func resultRow(_ result: ClaudeSignInService.Result) -> some View {
        switch result {
        case .signedIn, .checked, .signedOut:
            HStack(spacing: 8) {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(DS.Status.ok).accessibilityHidden(true)
                Text(Self.successText(result, connectors: service.connectors)).font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(.vertical, 12)
        case .failed(let problem):
            ProblemView(problem: problem, style: .inline)
                .padding(.vertical, 8)
        }
    }

    static func successText(_ result: ClaudeSignInService.Result, connectors: ClaudeSignIn.Connectors? = nil) -> String {
        let none = connectors?.loaded == false ? " It gets none of your claude.ai connectors (Granola, Slack, Gmail…)." : ""
        switch result {
        case .signedIn: return "Signed in. Claude answered a test question, so the next scheduled run can start.\(none)"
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

/// Settings ▸ Engine's card for the panel.
struct ClaudeSignInSection: View {
    @ObservedObject var service: ClaudeSignInService

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("CLAUDE SIGN-IN")
                .font(DS.font(.caption2, weight: .medium))
                .tracking(0.08 * 10)
                .foregroundStyle(DS.Ink.p4)
                .padding(.horizontal, 4)
            SettingsCard { ClaudeSignInPanel(service: service) }
        }
        .padding(.bottom, 22)
    }
}

/// The sheet the main window's "Sign in with Claude" buttons open: the panel, started at once.
struct ClaudeSignInSheet: View {
    @ObservedObject var service: ClaudeSignInService
    let close: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(ClaudeSignIn.buttonTitle).dsFont(.title, .serif, weight: .medium).foregroundStyle(DS.Ink.p1)
                .accessibilityAddTraits(.isHeader)
            Text("Scheduled runs sign in to Claude on their own while you're away. Approve Scout once in your browser and they keep a sign-in of their own for a year. Nothing to copy or paste.")
                .font(DS.font(.label)).foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
            ConnectorsWarning()
            SettingsCard { ClaudeSignInPanel(service: service) }
            HStack {
                Spacer()
                Button(service.result == .signedIn ? "Done" : "Close") {
                    if service.isSigningIn { service.cancel() }
                    close()
                }
                .buttonStyle(service.result == .signedIn ? .dsPrimary : .dsSecondary)
                .keyboardShortcut(.cancelAction)
            }
        }
        .padding(24)
        .frame(width: 560)
        .background(DS.Paper.base)
        .task {
            // Every request starts a sign-in: the buttons that open this sheet mean runs can't sign in.
            // A sign-in already running (from Settings) keeps going, and the panel shows it.
            service.clearResult()
            await service.refresh()
            await service.signIn()
        }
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

/// A reminder across the Control Center while the sign-in scheduled runs keep is in its last 30 days,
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
                            actions: [ProblemAction(ClaudeSignIn.buttonTitle, perform: signIn)],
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
