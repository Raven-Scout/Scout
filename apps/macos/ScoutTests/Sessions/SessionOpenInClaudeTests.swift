import Foundation
import Testing
@testable import Scout

/// "Open in Claude" brings Claude's desktop app forward. Where the app is and
/// how it is started are injected, so no test ever opens an app.
@MainActor
@Suite("Open in Claude")
struct SessionOpenInClaudeTests {
    @MainActor
    private final class Calls {
        var opened: [URL] = []
    }

    private struct Refused: Error {}

    private let app = URL(fileURLWithPath: "/Applications/Example.app")

    @Test func itOpensTheAppFromWhereItIsInstalled() async throws {
        let calls = Calls()
        let app = app
        try await SessionOpenInClaude.run(locate: { app }, activate: { calls.opened.append($0) })
        #expect(calls.opened == [app])
    }

    @Test func aMacWithoutClaudeSaysSoAndOpensNothing() async {
        let calls = Calls()
        await #expect(throws: ClaudeLauncher.LaunchError.claudeDesktopNotInstalled) {
            try await SessionOpenInClaude.run(locate: { nil }, activate: { calls.opened.append($0) })
        }
        #expect(calls.opened.isEmpty)
        let shown = LaunchFailure(ClaudeLauncher.LaunchError.claudeDesktopNotInstalled)
        #expect(shown.message.contains("isn't installed"))
    }

    @Test func aFailureToOpenIsPassedOnToBeShown() async {
        let app = app
        await #expect(throws: Refused.self) {
            try await SessionOpenInClaude.run(locate: { app }, activate: { _ in throw Refused() })
        }
    }

    /// The button can't land on the session, so its tooltip says what to do.
    @Test func theTooltipSaysTheSessionIsPickedByHand() {
        #expect(SessionOpenInClaude.help.contains("by its title"))
    }
}
