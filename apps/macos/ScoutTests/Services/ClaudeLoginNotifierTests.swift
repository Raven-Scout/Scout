import Foundation
import Testing
import UserNotifications
@testable import Scout

/// The 5-day "your Claude sign-in ends" notification (spec §6.4): when it posts, when it doesn't, and
/// what a click does. Only `decide` and the click mapping run here: nothing is posted.
@Suite("Claude login notification")
struct ClaudeLoginNotifierTests {
    private let now = Date(timeIntervalSince1970: 1_796_000_000)

    private func status(endsIn days: Double, mode: ClaudeSignIn.Status.Mode = .login, signedIn: Bool = true,
                        email: String? = "alex@example.com") -> ClaudeSignIn.Status {
        let ends = now.addingTimeInterval(days * 86_400 + 3600)
        let login = ClaudeSignIn.Login(method: signedIn ? "claude.ai" : "none", loggedIn: signedIn, endsAt: ends,
                                       daysLeft: Int(days), email: email, problem: nil)
        return ClaudeSignIn.Status(mode: mode, createdAt: nil, expiresAt: nil, daysLeft: nil, expiring: false,
                                   problems: [], login: login)
    }

    private func decide(_ s: ClaudeSignIn.Status?, last: (endsAt: Date, at: Date)? = nil, at: Date? = nil,
                        on: Bool = true) -> ClaudeLoginNotifier.Decision {
        ClaudeLoginNotifier.decide(status: s, lastPosted: last, now: at ?? now, notifyOnFailure: on)
    }

    @Test func postsOnceAtFiveDays() throws {
        #expect(decide(status(endsIn: 6)) == .nothing)
        let five = status(endsIn: 5)
        guard case .post(let ends, _) = decide(five) else { Issue.record("no post at 5 days"); return }
        let posted = (endsAt: ends, at: now)
        #expect(decide(five, last: posted, at: now.addingTimeInterval(3 * 3600)) == .nothing)
        guard case .post = decide(five, last: posted, at: now.addingTimeInterval(25 * 3600)) else {
            Issue.record("no reminder a day later"); return
        }
        #expect(decide(status(endsIn: 0)) != .nothing)          // the last day still counts
        #expect(decide(status(endsIn: -2)) == .nothing)         // ended: the engine's own alert
    }

    @Test func neverInTokenMode() {
        #expect(decide(status(endsIn: 3, mode: .token)) == .nothing)
        #expect(decide(status(endsIn: 3, signedIn: false)) == .nothing)
        #expect(decide(nil) == .nothing)
    }

    @Test func neverWhenThePreferenceIsOff() {
        #expect(decide(status(endsIn: 3), on: false) == .nothing)
    }

    @Test func withdrawsAfterARenewal() throws {
        let old = status(endsIn: 3)
        let oldEnds = try #require(old.login?.endsAt)
        #expect(decide(status(endsIn: 33), last: (oldEnds, now)) == .withdraw)
        #expect(decide(status(endsIn: 33)) == .nothing)
    }

    @Test func theBodyNamesTheDateNotTheEmail() {
        guard case .post(let ends, let body) = decide(status(endsIn: 4)) else { Issue.record("no post"); return }
        #expect(body.hasPrefix("Your Claude sign-in for Scout ends "))
        #expect(body.contains(ends.formatted(.dateTime.day())))
        #expect(!body.contains("alex@example.com") && !body.contains("@"))
        #expect(!body.contains("token"))
    }

    @Test func clickOpensTheLoginSheet() {
        let info: [AnyHashable: Any] = [ClaudeLoginNotifier.endsAtKey: 1_796_000_000.0]
        #expect(AppDelegate.click(actionIdentifier: ClaudeLoginNotifier.actionID, userInfo: info) == .signInToClaude)
        #expect(AppDelegate.click(actionIdentifier: UNNotificationDefaultActionIdentifier, userInfo: info) == .signInToClaude)
        #expect(AppDelegate.click(actionIdentifier: UNNotificationDefaultActionIdentifier, userInfo: [:]) == .nothing)
    }
}
