import AppKit

/// "Open in Claude" on the Sessions page: brings Claude's desktop app to the
/// front, starting it if it isn't running.
///
/// It does not land on the session. Claude's `claude://` links start a new
/// chat or session (`ClaudeLauncher.makeDesktopURL`); none is documented that
/// opens an existing one, and guessing at one could open the wrong thing or
/// nothing. So the page names the session and its project, and the reader
/// picks it in Claude's own list.
enum SessionOpenInClaude {
    /// Where Claude's desktop app is installed, or nil when it isn't.
    typealias Locate = @MainActor () -> URL?
    /// Starts the app at this location, or brings it forward.
    typealias Activate = @MainActor (URL) async throws -> Void

    /// What the button's tooltip says, since the session still has to be
    /// picked by hand.
    nonisolated static let help = "Opens Claude. Pick this session there by its title."

    /// `locate` and `activate` are injected so tests never start an app.
    static func run(
        locate: Locate = { NSWorkspace.shared.urlForApplication(withBundleIdentifier: ClaudeLauncher.claudeDesktopBundleID) },
        activate: Activate = { app in
            let configuration = NSWorkspace.OpenConfiguration()
            configuration.activates = true
            _ = try await NSWorkspace.shared.openApplication(at: app, configuration: configuration)
        }
    ) async throws {
        guard let app = locate() else { throw ClaudeLauncher.LaunchError.claudeDesktopNotInstalled }
        try await activate(app)
    }
}
