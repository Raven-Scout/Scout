import SwiftUI

/// What waits on the Claude sign-in in setup, with the button that starts it in the browser, how it's
/// going and how it ended. For the steps after the engine is installed: "Check this Mac" comes before it
/// and hands off to Terminal. The step that shows this row runs `pollSignIn`, so the row goes away by itself
/// however the sign-in was done.
struct SetupSignInRow: View {
    @ObservedObject var model: OnboardingViewModel
    @ObservedObject private var service: ClaudeSignInService
    let text: String

    init(model: OnboardingViewModel, text: String) {
        self.model = model
        self.service = model.claudeSignIn
        self.text = text
    }

    /// The fallback sign-in on the last step shares the service and shows its own progress and result.
    private var mine: Bool { service.flow == .login }

    /// The problem the last try ended with.
    private var failed: Bool {
        if mine, case .failed? = service.result { return true }
        return false
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text(text).font(DS.font(.label)).foregroundStyle(DS.Status.warn).fixedSize(horizontal: false, vertical: true)
                if !(service.isSigningIn && mine) {
                    // After a failure, the name its advice uses for the button.
                    Button(failed ? ClaudeSignIn.loginButtonTitle : "Sign in…") { Task { await model.signInWithBrowser() } }
                        .buttonStyle(.ds(.secondary, size: .small))
                        .disabled(service.isBusy)
                        .accessibilityHint("Opens your browser to sign in to Claude.")
                }
            }
            if service.isSigningIn && mine { ClaudeSignInProgress(service: service) }
            if failed, let result = service.result {
                ClaudeSignInResultRow(result: result)
                Button("Sign in with Terminal instead…") { model.signIn() }
                    .buttonStyle(.ds(.link, size: .small))
                    .disabled(service.isBusy)
            }
        }
    }
}
