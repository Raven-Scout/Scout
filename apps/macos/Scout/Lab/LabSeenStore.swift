import Foundation

/// The newest Scout reply stamp the owner has seen, per thread, kept in `UserDefaults` under
/// `labSeenReplies` as `[slug: "YYYY-MM-DD HH:MM"]`. Stamps compare as strings: the engine writes
/// them in one format and one zone. Seen state is per Mac and doesn't sync.
nonisolated struct LabSeenStore {
    static let key = "labSeenReplies"

    private let defaults: UserDefaults

    init(defaults: UserDefaults) {
        self.defaults = defaults
    }

    func newestSeen(_ slug: String) -> String? {
        stored[slug]
    }

    /// Records `newest` as seen for `slug`. A nil stamp (a thread with no Scout replies) does nothing;
    /// "" (replies, none stamped) records those unstamped replies as seen.
    func markSeen(_ slug: String, newest: String?) {
        guard let newest else { return }
        var all = stored
        all[slug] = newest
        defaults.set(all, forKey: Self.key)
    }

    private var stored: [String: String] {
        defaults.dictionary(forKey: Self.key) as? [String: String] ?? [:]
    }
}
