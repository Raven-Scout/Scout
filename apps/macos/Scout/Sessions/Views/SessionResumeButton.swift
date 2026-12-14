import SwiftUI

/// "Resume in a terminal": continues the session with Claude Code in the
/// reader's terminal, from the folder it ran in (`SessionResume`). It asks
/// first when the session is still open somewhere, shows progress while the
/// terminal opens, and says so underneath when it had to start from the
/// project folder instead.
///
/// The main button for a session that only ever ran in a terminal; for every
/// other session it sits under the detail pane's "Details".
struct SessionResumeButton: View {
    let session: AgentSession
    var role: DS.ButtonRole = .secondary

    @AppStorage("claudeCLIPath")       private var claudeCLIPath: String = ""
    @AppStorage("cliTerminal")         private var cliTerminal: String = CLITerminal.auto.rawValue
    @AppStorage("customLaunchCommand") private var customLaunchCommand: String = ""
    @State private var confirming = false
    @State private var launchFailure: LaunchFailure?
    /// A resume is finding the folder and opening the terminal.
    @State private var isResuming = false
    /// Set when a resume started somewhere it may not work, keyed by the
    /// session it was about so it never shows under another one.
    @State private var note: (sessionID: String, text: String)?

    static let title = "Resume in a terminal"

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button {
                if session.isOpen { confirming = true } else { resume() }
            } label: {
                if isResuming {
                    HStack(spacing: 4) {
                        ProgressView().controlSize(.mini)
                        Text("Opening…")
                    }
                } else {
                    Label(Self.title, systemImage: "terminal")
                }
            }
            .buttonStyle(.ds(role, size: .small))
            .disabled(session.cliSessionID == nil || isResuming)
            .accessibilityLabel(isResuming ? "Opening the terminal" : Self.title)
            .help(session.cliSessionID == nil
                  ? "This session can't be continued from a terminal."
                  : "Opens your terminal and continues this conversation there, from the folder it ran in.")
            if let note, note.sessionID == session.id {
                Label(note.text, systemImage: "exclamationmark.triangle")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .confirmationDialog("This session is still open", isPresented: $confirming) {
            Button("Resume in a terminal anyway") { resume() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Resuming it in a terminal starts a second copy of the same conversation.")
        }
        .launchFailureAlert("Couldn't resume the session", failure: $launchFailure)
    }

    /// Off the main thread from the first file read to the terminal opening;
    /// the button shows progress meanwhile and ignores a second click.
    private func resume() {
        guard !isResuming else { return }
        let config = CLIConfig(
            claudePathOverride: claudeCLIPath,
            terminal: CLITerminal(rawValue: cliTerminal) ?? .auto,
            customCommand: customLaunchCommand
        )
        let session = session
        isResuming = true
        note = nil
        Task {
            defer { isResuming = false }
            do {
                if let text = try await SessionResume.run(session, config: config) {
                    note = (session.id, text)
                }
            } catch {
                launchFailure = LaunchFailure(error)
            }
        }
    }
}
