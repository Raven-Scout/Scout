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

    /// A notice already shown is taken back once it no longer applies: runs moved to the fallback sign-in,
    /// the login is signed out, or "notify on failure" was turned off.
    @Test func withdrawsWhenItNoLongerApplies() throws {
        let shown = (endsAt: try #require(status(endsIn: 3).login?.endsAt), at: now)
        #expect(decide(status(endsIn: 3, mode: .token), last: shown) == .withdraw)
        #expect(decide(status(endsIn: 3, signedIn: false), last: shown) == .withdraw)
        #expect(decide(status(endsIn: 3), last: shown, on: false) == .withdraw)
        // Nothing was shown: nothing to take back.
        #expect(decide(status(endsIn: 3, mode: .token)) == .nothing)
        // A status that couldn't be read says nothing either way.
        #expect(decide(nil, last: shown) == .nothing)
        let unknown = ClaudeSignIn.Status(mode: .login, createdAt: nil, expiresAt: nil, daysLeft: nil, expiring: false,
                                          problems: [], login: ClaudeSignIn.Login(method: "unknown", loggedIn: false,
                                          endsAt: nil, daysLeft: nil, email: nil, problem: "status_timeout"))
        #expect(decide(unknown, last: shown) == .nothing)
    }

    /// Days are calendar days where the user is: a login ending early on the sixth day from now is not
    /// "5 days or fewer", however few hours past five days that is.
    @Test func countsCalendarDays() throws {
        var utc = Calendar(identifier: .gregorian)
        utc.timeZone = try #require(TimeZone(identifier: "UTC"))
        let lateEvening = try #require(ISO8601DateFormatter().date(from: "2026-12-07T23:00:00Z"))
        func decide(endsAt: String) throws -> ClaudeLoginNotifier.Decision {
            let ends = try #require(ISO8601DateFormatter().date(from: endsAt))
            let login = ClaudeSignIn.Login(method: "claude.ai", loggedIn: true, endsAt: ends, daysLeft: nil,
                                           email: nil, problem: nil)
            let s = ClaudeSignIn.Status(mode: .login, createdAt: nil, expiresAt: nil, daysLeft: nil, expiring: false,
                                        problems: [], login: login)
            return ClaudeLoginNotifier.decide(status: s, lastPosted: nil, now: lateEvening, notifyOnFailure: true,
                                              calendar: utc)
        }
        #expect(try decide(endsAt: "2026-12-13T01:00:00Z") == .nothing)     // 5 days 2 hours, but Dec 13 is 6 days out
        #expect(try decide(endsAt: "2026-12-12T22:00:00Z") != .nothing)     // Dec 12: 5 days out
        #expect(try decide(endsAt: "2026-12-07T23:30:00Z") != .nothing)     // later today
        #expect(try decide(endsAt: "2026-12-07T22:00:00Z") == .nothing)     // already ended
    }

    @Test func theBodyNamesTheDateNotTheEmail() {
        guard case .post(let ends, let body) = decide(status(endsIn: 4)) else { Issue.record("no post"); return }
        #expect(body.hasPrefix("Your Claude sign-in for Scout ends "))
        #expect(body.contains(ends.formatted(.dateTime.day())))
        #expect(!body.contains("alex@example.com") && !body.contains("@"))
        #expect(!body.contains("token"))
    }

    /// A click while a sign-in runs, or while the sheet is open, brings that sheet forward unchanged.
    @Test func aClickKeepsTheSheetThatIsUp() {
        #expect(AppState.sheetFlow(requested: .login, showing: nil, running: nil) == .login)
        #expect(AppState.sheetFlow(requested: .login, showing: .token, running: .token) == .token)
        #expect(AppState.sheetFlow(requested: .login, showing: nil, running: .token) == .token)
        #expect(AppState.sheetFlow(requested: .login, showing: .token, running: nil) == .token)
        #expect(AppState.sheetFlow(requested: .token, showing: nil, running: nil) == .token)
    }

    @Test func clickOpensTheLoginSheet() {
        let info: [AnyHashable: Any] = [ClaudeLoginNotifier.endsAtKey: 1_796_000_000.0]
        #expect(AppDelegate.click(actionIdentifier: ClaudeLoginNotifier.actionID, userInfo: info) == .signInToClaude)
        #expect(AppDelegate.click(actionIdentifier: UNNotificationDefaultActionIdentifier, userInfo: info) == .signInToClaude)
        #expect(AppDelegate.click(actionIdentifier: UNNotificationDefaultActionIdentifier, userInfo: [:]) == .nothing)
    }
}
