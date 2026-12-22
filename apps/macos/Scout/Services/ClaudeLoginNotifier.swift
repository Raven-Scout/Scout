import Foundation
import UserNotifications

/// "Your Claude sign-in for Scout ends Thursday, Dec 12": one notification, at most once a day, while the
/// interactive Claude login scheduled runs use is 5 days or fewer from its end (spec §6.4). Its action,
/// "Sign in again", opens the app on the "Sign in to Claude again" sheet (`AppDelegate.click`).
///
/// Driven by the app's own `auth status` reads (`ClaudeSignInService.startLoginWatch`), not by a health
/// finding. Only while runs use the login: with the fallback sign-in stored, the login ending doesn't stop
/// runs. Only the yellow stage: the day itself is the engine's own alert. It follows Settings ▸
/// Notifications' "notify on failure", and never names the account.
@MainActor
final class ClaudeLoginNotifier {
    nonisolated static let category = "scout.claude.login"
    nonisolated static let actionID = "scout.claude.login.signin"
    nonisolated static let identifier = "scout.claude.login"
    /// The `userInfo` key holding the end date; its presence marks a notification as this one when clicked.
    nonisolated static let endsAtKey = "claudeLoginEndsAt"
    /// Where the last post is kept: the app's own defaults.
    nonisolated static let lastEndsAtKey = "claudeLoginNotifiedEndsAt"
    nonisolated static let lastPostedAtKey = "claudeLoginNotifiedAt"
    nonisolated static let warnDays = 5

    nonisolated enum Decision: Equatable, Sendable {
        case post(endsAt: Date, body: String)
        case withdraw
        case nothing
    }

    /// What to do on a new status. `lastPosted` is the end date the last notification named and when it went.
    /// A notice already shown is withdrawn once it no longer applies: renewed, runs moved to the fallback
    /// sign-in, signed out, or the preference turned off. A status that couldn't be read changes nothing.
    /// Days are calendar days in `calendar` (the user's), so "5 days" never means early on the sixth.
    nonisolated static func decide(status: ClaudeSignIn.Status?, lastPosted: (endsAt: Date, at: Date)?, now: Date,
                                   notifyOnFailure: Bool, calendar: Calendar = .current) -> Decision {
        let login = status?.login
        if let last = lastPosted, let status, let login, login.isKnown {
            let renewed = login.endsAt.map { $0.timeIntervalSince(last.endsAt) > 60 } ?? false
            if renewed || !notifyOnFailure || status.mode != .login || !login.isClaudeLogin {
                return .withdraw
            }
        }
        guard notifyOnFailure, let status, status.mode == .login, let login, login.isClaudeLogin,
              let ends = login.endsAt, ends > now else { return .nothing }
        guard let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: now),
                                                 to: calendar.startOfDay(for: ends)).day,
              (0...warnDays).contains(days) else { return .nothing }
        if let last = lastPosted, abs(last.endsAt.timeIntervalSince(ends)) <= 60,
           now.timeIntervalSince(last.at) < 24 * 3600 {
            return .nothing
        }
        return .post(endsAt: ends, body: body(endsAt: ends))
    }

    nonisolated static func body(endsAt: Date) -> String {
        "Your Claude sign-in for Scout ends \(endsAt.formatted(.dateTime.weekday(.wide).month(.abbreviated).day())). Sign in again so scheduled runs keep going."
    }

    nonisolated static func isLoginNotice(_ userInfo: [AnyHashable: Any]) -> Bool {
        userInfo[endsAtKey] != nil
    }

    private let defaults: UserDefaults

    init(defaults: UserDefaults) {
        self.defaults = defaults
    }

    var lastPosted: (endsAt: Date, at: Date)? {
        let ends = defaults.double(forKey: Self.lastEndsAtKey)
        let at = defaults.double(forKey: Self.lastPostedAtKey)
        guard ends > 0, at > 0 else { return nil }
        return (Date(timeIntervalSince1970: ends), Date(timeIntervalSince1970: at))
    }

    /// Post, withdraw or do nothing for `status`.
    func update(status: ClaudeSignIn.Status?, notifyOnFailure: Bool, now: Date = Date()) {
        switch Self.decide(status: status, lastPosted: lastPosted, now: now, notifyOnFailure: notifyOnFailure) {
        case .post(let ends, let body): post(endsAt: ends, body: body, now: now)
        case .withdraw: withdraw()
        case .nothing: break
        }
    }

    private func post(endsAt: Date, body: String, now: Date) {
        let content = UNMutableNotificationContent()
        content.title = "Claude sign-in ends soon"
        content.body = body
        content.sound = .default
        content.categoryIdentifier = Self.category
        content.userInfo = [Self.endsAtKey: endsAt.timeIntervalSince1970]
        Task {
            let center = UNUserNotificationCenter.current()
            guard AppUpdateNotifier.allowsPosting(await center.notificationSettings().authorizationStatus) else { return }
            do {
                try await center.add(UNNotificationRequest(identifier: Self.identifier, content: content, trigger: nil))
                // Counted only once shown, so a denied or failed post is tried again on the next read.
                defaults.set(endsAt.timeIntervalSince1970, forKey: Self.lastEndsAtKey)
                defaults.set(now.timeIntervalSince1970, forKey: Self.lastPostedAtKey)
            } catch {}
        }
    }

    private func withdraw() {
        let center = UNUserNotificationCenter.current()
        center.removePendingNotificationRequests(withIdentifiers: [Self.identifier])
        center.removeDeliveredNotifications(withIdentifiers: [Self.identifier])
        defaults.removeObject(forKey: Self.lastEndsAtKey)
        defaults.removeObject(forKey: Self.lastPostedAtKey)
    }
}
