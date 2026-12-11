import Foundation

/// What the app's frame knows about the agents' inbox: how many proposals from the owner's own agents wait
/// for review, read from `DelegateStatusService` (`delegate status --json`), and whether that number is current.
///
/// Read at launch and whenever the inbox folders change (`AppState`), not only while Settings shows the
/// Agent copies card, so Today's "Needs you" and the Settings row can carry it. When the inbox can't be read
/// (no engine, a failed read, a refused pull, an inbox state that can't be trusted) the frame keeps the last
/// count it knew, or says it can't tell: never "nothing waiting" when it doesn't know. Plain, so the rule is
/// tested without a view.
nonisolated struct AgentInbox: Equatable, Sendable {
    nonisolated enum Freshness: Equatable, Sendable {
        /// The latest read worked and no agent's last pull was refused.
        case current
        /// Nothing read yet this launch: the count is the one remembered from an earlier launch.
        case notReadYet
        /// The latest read failed, or an agent's last pull was refused: the count is the last one known.
        case checkFailed
    }

    /// Proposals waiting for the owner's review; nil when Scout can't tell.
    let waiting: Int?
    let freshness: Freshness
    /// The vault is known to have an agent inbox. False: there is nothing to show, anywhere.
    let hasInbox: Bool
    /// The agent whose review sheet the main window opens; nil when the app may review none of them.
    let reviewDelegate: String?

    /// No agent inbox: nothing to show.
    static let none = AgentInbox(waiting: 0, freshness: .current, hasInbox: false, reviewDelegate: nil)

    /// What an earlier launch read, kept so a launch whose first read fails still knows the count.
    nonisolated struct Remembered: Equatable, Sendable, Codable {
        let waiting: Int?
        let hasInbox: Bool
    }

    /// The inbox states under which nothing in the inbox is trusted (`AgentCopiesModel.inboxProblem`).
    static let untrustedInboxStates: Set<String> = ["unverified", "unsafe", "unreadable"]

    /// The inbox as the frame shows it, from what the service holds. The service keeps its last good status
    /// when a later read fails (`stale`), so within a launch the count survives a failed read by itself;
    /// `remembered` covers a launch whose reads have all failed so far.
    static func read(status: DelegateStatus?, stale: Bool, lastError: String?, knowsDelegates: Bool,
                     remembered: Remembered? = nil) -> AgentInbox {
        guard let status else {
            let known = knowsDelegates || remembered?.hasInbox == true
            guard known else { return .none }
            // Not read yet (no error) shows the remembered count as it was; a failed read says so.
            let freshness: Freshness = lastError == nil ? .notReadYet : .checkFailed
            return AgentInbox(waiting: remembered?.waiting, freshness: freshness, hasInbox: true, reviewDelegate: nil)
        }
        if let state = status.inboxState, untrustedInboxStates.contains(state) {
            // The engine hides every inbox until the owner fixes the state: keep the last count known.
            return AgentInbox(waiting: remembered?.waiting, freshness: .checkFailed, hasInbox: true, reviewDelegate: nil)
        }
        let inboxes = status.delegates.filter { $0.inbox != nil && DelegateStatus.isDelegateID($0.id) }
        guard !inboxes.isEmpty else { return .none }
        let waiting = inboxes.reduce(0) { $0 + max(0, $1.inbox?.review ?? 0) }
        let refused = inboxes.contains { $0.inbox?.refusal != nil }
        let reviewable = inboxes.filter { $0.canReview == true }
        let first = reviewable.first { ($0.inbox?.review ?? 0) > 0 } ?? reviewable.first
        return AgentInbox(waiting: waiting, freshness: stale || refused ? .checkFailed : .current,
                          hasInbox: true, reviewDelegate: first?.id)
    }

    /// What to keep for the next launch, or nil when this value adds nothing: a remembered count shown
    /// before the first read, or "can't tell", which must never replace a count that was known.
    var remembered: Remembered? {
        guard freshness != .notReadYet, waiting != nil || !hasInbox else { return nil }
        return Remembered(waiting: hasInbox ? waiting : 0, hasInbox: hasInbox)
    }

    /// The count a badge shows: the waiting proposals, last known included; 0 when there are none or
    /// Scout can't tell (which `cannotTell` says instead).
    var badge: Int { hasInbox ? max(0, waiting ?? 0) : 0 }

    /// Scout knows there is an inbox and can't say what waits in it: no count, or a zero it couldn't
    /// confirm. A remembered count during the first read of a launch isn't this.
    var cannotTell: Bool {
        guard hasInbox else { return false }
        if waiting == nil { return freshness != .notReadYet }
        return freshness == .checkFailed && badge == 0
    }

    /// How Today's "Needs you" row is worded for this inbox.
    var needsYouCheck: TodayNeedsYou.InboxCheck {
        if cannotTell { return .cannotTell }
        return freshness == .checkFailed ? .lastKnown : .current
    }

    // MARK: - Where it lives

    /// The folders whose changes mean the inbox may have changed: where a pull puts what an agent sent, and
    /// the signed record of what each pull took (`delegate_inbox.py`'s `INBOX_DIR` and `STATE_DIR`).
    static func watchedFolders(vault: URL) -> [URL] {
        [vault.appendingPathComponent(".scout-inbox/agents", isDirectory: true),
         vault.appendingPathComponent(".scout-state/delegate-inbox", isDirectory: true)]
    }

    /// One remembered value per vault folder.
    static func defaultsKey(vault: URL) -> String { "agentInbox.remembered:" + vault.standardizedFileURL.path }

    static func loadRemembered(_ defaults: UserDefaults, vault: URL) -> Remembered? {
        guard let data = defaults.data(forKey: defaultsKey(vault: vault)) else { return nil }
        return try? JSONDecoder().decode(Remembered.self, from: data)
    }

    static func saveRemembered(_ value: Remembered, _ defaults: UserDefaults, vault: URL) {
        guard let data = try? JSONEncoder().encode(value) else { return }
        defaults.set(data, forKey: defaultsKey(vault: vault))
    }
}

/// The review sheet the main window shows over Today: the agent whose proposals it lists.
nonisolated struct AgentInboxReview: Identifiable, Equatable, Sendable {
    let id: String
}
