import SwiftUI

/// A banner for while run health is red: the worst finding in plain words,
/// how many more there are, and "Open Health". Hidden otherwise (UI audit C8).
///
/// The Control Center no longer draws it: its status line says the same
/// finding in one sentence (`ControlCenterStatus`), and the Health page has
/// the fix.
struct RunHealthBanner: View {
    let health: RunHealth?
    /// `RunLedgerService.firstSeen`: holds wake-sensitive findings back
    /// until they have persisted.
    var firstSeen: [String: Date] = [:]
    /// The ledger rows, so a `runs.failing` after runs that couldn't sign in offers the sign-in (#894).
    var runs: [RunLedgerEntry] = []
    /// How scheduled runs sign in now, so the button picks the right sign-in.
    var mode: ClaudeSignIn.Status.Mode? = nil
    let openHealth: @MainActor () -> Void
    /// The clock the finding's age is read against; tests pin it.
    var now: Date = Date()
    @Environment(\.signInToClaude) private var signInToClaude
    @Environment(\.useClaudeLogin) private var useClaudeLogin

    static let accessibilityIdentifier = "run-health-banner"

    var body: some View {
        if let banner = RunOutcomeDisplay.banner(health, firstSeen: firstSeen, now: now, runs: runs, mode: mode) {
            ProblemView(problem: banner.problem,
                        actions: Self.actions(flow: banner.signIn, useLogin: banner.useLogin, signIn: signInToClaude,
                                              useClaudeLogin: useClaudeLogin, openHealth: openHealth),
                        style: .banner)
                .accessibilityIdentifier(Self.accessibilityIdentifier)
                .padding(.bottom, 16)
        }
    }

    /// The fix first when the app has one ("Sign in to Claude again", the fallback, or "Use my Claude login
    /// instead"), then "Open Health".
    static func actions(flow: ClaudeSignIn.Flow?, useLogin: Bool = false, signIn: StableAction<ClaudeSignIn.Flow>?,
                        useClaudeLogin: StableAction<Void>? = nil,
                        openHealth: @escaping @MainActor () -> Void) -> [ProblemAction] {
        var actions = [ProblemAction("Open Health", perform: openHealth)]
        if let flow, let signIn {
            actions.insert(ProblemAction(ClaudeSignIn.buttonTitle(flow), perform: { signIn(flow) }), at: 0)
        } else if useLogin, let useClaudeLogin {
            actions.insert(ProblemAction(ClaudeSignIn.signOutTitle, perform: { useClaudeLogin(()) }), at: 0)
        }
        return actions
    }
}
