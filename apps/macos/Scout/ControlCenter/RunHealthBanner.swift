import SwiftUI

/// A banner across the top of `ControlCenterView` while run health is red:
/// the worst finding in plain words, how many more there are, and "Open
/// Health". Hidden otherwise. Sits under `ConnectorAlertBanner`, which
/// covers connectors; this one covers the scheduled runs themselves (UI
/// audit C8).
struct RunHealthBanner: View {
    let health: RunHealth?
    /// `RunLedgerService.firstSeen`: holds wake-sensitive findings back
    /// until they have persisted.
    var firstSeen: [String: Date] = [:]
    /// The ledger rows, so a `runs.failing` after runs that couldn't sign in offers the sign-in (#894).
    var runs: [RunLedgerEntry] = []
    let openHealth: @MainActor () -> Void
    /// The clock the finding's age is read against; tests pin it.
    var now: Date = Date()
    @Environment(\.signInToClaude) private var signInToClaude

    static let accessibilityIdentifier = "run-health-banner"

    var body: some View {
        if let banner = RunOutcomeDisplay.banner(health, firstSeen: firstSeen, now: now, runs: runs) {
            ProblemView(problem: banner.problem,
                        actions: Self.actions(offersSignIn: banner.offersSignIn, signIn: signInToClaude,
                                              openHealth: openHealth),
                        style: .banner)
                .accessibilityIdentifier(Self.accessibilityIdentifier)
                .padding(.bottom, 16)
        }
    }

    /// "Sign in with Claude" first when it is the fix, then "Open Health".
    static func actions(offersSignIn: Bool, signIn: StableAction<Void>?,
                        openHealth: @escaping @MainActor () -> Void) -> [ProblemAction] {
        var actions = [ProblemAction("Open Health", perform: openHealth)]
        if offersSignIn, let signIn {
            actions.insert(ProblemAction(ClaudeSignIn.buttonTitle, perform: { signIn(()) }), at: 0)
        }
        return actions
    }
}
