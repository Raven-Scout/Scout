import Foundation

/// The "Needs you" queue on the Control Center page: one row per place in the app
/// where a decision is waiting that only the owner can make, with the page
/// that takes it. Fed by the counts the sidebar badges already hold, so it
/// asks the engine nothing. A zero count draws no row, and with no rows the
/// section isn't drawn. Things that clear by themselves (a usage limit, a
/// failure the next run retries) never appear.
struct TodayNeedsYou: Equatable {
    /// The page a row's button opens.
    enum Destination: String, Equatable, CaseIterable {
        /// `agentProposals` opens the agents' review sheet over the main window, not a page.
        case settings, health, changes, lab, agentProposals, sessions

        var button: String {
            switch self {
            case .settings: "Open Settings"
            case .health: "Open Health"
            case .changes: "Open Changes"
            case .lab: "Open Lab"
            case .agentProposals: "Review"
            case .sessions: "Open Sessions"
            }
        }
    }

    /// Whether the agents' proposal count is the latest (`AgentInbox`).
    enum InboxCheck: Equatable {
        /// The latest read of the inbox worked.
        case current
        /// The count is the last one known: the latest read failed or a pull was refused.
        case lastKnown
        /// Scout knows there is an inbox and can't tell what waits in it.
        case cannotTell
    }

    struct Row: Equatable, Identifiable {
        let destination: Destination
        /// How many things wait there.
        let count: Int
        /// What waits, in one plain sentence without a full stop.
        let sentence: String
        var id: String { destination.rawValue }
        var button: String { destination.button }
    }

    static let maxRows = 5

    /// The usage-limit finding: it lifts by itself, so it is never a row.
    static let clearsByItself: Set<String> = [ControlCenterStatus.pausedFindingID]

    /// - Parameters:
    ///   - healthFindings: the engine ids of the Health page's "Needs you"
    ///     cards (`healthNeeds`); an install warning without an id is "".
    ///   - sessions: Claude sessions waiting for the owner (the Sessions badge).
    ///   - lab: the Lab badge. `labProposals` and `labCloseProposals` are the
    ///     parts of it the engine counts; the rest are unread replies.
    ///   - changes: changes waiting for an OK or a second look (the Changes badge).
    ///   - engineNeedsAttention: the Settings row's mark.
    ///   - agentProposals: proposals from the owner's own agents waiting for review (`AgentInbox.badge`).
    ///   - agentInboxCheck: whether that count is the latest; `.cannotTell` draws a row even at zero, so
    ///     the page never implies nothing waits when it doesn't know.
    static func rows(healthFindings: [String] = [], sessions: Int = 0, lab: Int = 0, labProposals: Int = 0,
                     labCloseProposals: Int = 0, changes: Int = 0, engineNeedsAttention: Bool = false,
                     agentProposals: Int = 0, agentInboxCheck: InboxCheck = .current) -> [Row] {
        var rows: [Row] = []
        if engineNeedsAttention {
            rows.append(Row(destination: .settings, count: 1, sentence: "Scout's engine needs your attention"))
        }
        // The engine check's own warnings mark Settings and the Health page
        // both: one row for them, not two.
        let health = engineNeedsAttention ? healthFindings.filter { !$0.isEmpty } : healthFindings
        if !health.isEmpty {
            rows.append(Row(destination: .health, count: health.count, sentence: healthSentence(health)))
        }
        if changes > 0 {
            let sentence = changes == 1
                ? "1 thing on the Changes page needs your OK or a second look"
                : "\(changes) things on the Changes page need your OK or a second look"
            rows.append(Row(destination: .changes, count: changes, sentence: sentence))
        }
        if lab > 0 {
            rows.append(Row(destination: .lab, count: lab,
                            sentence: labSentence(total: lab, proposals: labProposals, closeProposals: labCloseProposals)))
        }
        if let sentence = agentSentence(agentProposals, check: agentInboxCheck) {
            rows.append(Row(destination: .agentProposals, count: max(0, agentProposals), sentence: sentence))
        }
        if sessions > 0 {
            let sentence = sessions == 1 ? "1 Claude session is waiting for your answer"
                                         : "\(sessions) Claude sessions are waiting for your answer"
            rows.append(Row(destination: .sessions, count: sessions, sentence: sentence))
        }
        return Array(rows.prefix(maxRows))
    }

    /// "N proposals from your agents are waiting for your review", and what is known about how current
    /// that is; nil when there is nothing to say (none waiting, and Scout is sure of it).
    static func agentSentence(_ count: Int, check: InboxCheck) -> String? {
        if check == .cannotTell || (check == .lastKnown && count <= 0) {
            return "Scout can't tell whether your agents proposed anything: its last check of their inbox didn't work"
        }
        guard count > 0 else { return nil }
        let sentence = count == 1 ? "1 proposal from your agents is waiting for your review"
                                  : "\(count) proposals from your agents are waiting for your review"
        return check == .lastKnown ? sentence + ", as of Scout's last check that worked" : sentence
    }

    /// One known thing is named; anything else is counted, and the Health
    /// page says what each is. The engine's own sentences stay there.
    static func healthSentence(_ ids: [String]) -> String {
        if ids.count == 1, let id = ids.first {
            switch kind(id) {
            case "auth.expired": return "Scout is signed out of Claude, so its runs can't start"
            case "engine.review_pending": return "A change Scout wants to make to its own code is waiting for your review"
            case "engine.push_refused": return "A change to Scout's own code was stopped before it was sent, and needs a look"
            default: return "1 thing on the Health page needs you"
            }
        }
        return "\(ids.count) things on the Health page need you"
    }

    /// "3 research threads are proposed: accept or decline", then closing
    /// proposals and unread replies when there are any.
    static func labSentence(total: Int, proposals: Int, closeProposals: Int) -> String {
        let replies = max(0, total - proposals - closeProposals)
        var parts: [String] = []
        if proposals > 0 {
            parts.append(proposals == 1 ? "1 research thread is proposed: accept or decline"
                                        : "\(proposals) research threads are proposed: accept or decline")
        }
        if closeProposals > 0 {
            parts.append(closeProposals == 1 ? "Scout proposes closing 1 thread" : "Scout proposes closing \(closeProposals) threads")
        }
        if replies > 0 {
            parts.append(replies == 1 ? "1 reply from Scout is unread" : "\(replies) replies from Scout are unread")
        }
        guard !parts.isEmpty else {
            return total == 1 ? "1 research thread needs you" : "\(total) research threads need you"
        }
        return parts.joined(separator: "; ")
    }

    /// The engine ids of the cards the Health page lists under "Scout isn't working" and
    /// "Waiting for you", from the ledger and the engine check the app already holds. Left out:
    /// the usage-limit finding, and while runs are paused a schedule that is
    /// only behind because of it.
    static func healthNeeds(ledger: RunLedger?, doctor: DoctorReport?, paused: Bool) -> [String] {
        let model = HealthPanelModel(ledger: ledger, doctor: doctor)
        let cards = model.cardGroups.filter { $0.group == .broken || $0.group == .waiting }.flatMap(\.cards)
        return cards.compactMap { need($0, paused: paused) }
    }

    /// The id a Health card counts under, or nil when it is nothing of his to do. A card
    /// that stands for several things counts once, under the first that is his; an engine
    /// warning has no finding id and counts as "".
    private static func need(_ card: HealthPanelModel.Card, paused: Bool) -> String? {
        switch card {
        case .finding(let finding):
            if clearsByItself.contains(kind(finding.id)) { return nil }
            if paused, finding.id.hasPrefix("slot.stale:") { return nil }
            return finding.id
        case .issue:
            return ""
        case .merged(_, let members):
            // Health words a card that holds the usage-limit pause as "nothing to do".
            let pauseCard = members.contains { member in
                if case .finding(let finding) = member { return clearsByItself.contains(kind(finding.id)) }
                return false
            }
            return pauseCard ? nil : members.compactMap { need($0, paused: paused) }.first
        }
    }

    /// Whether a change to Scout's own code waits on the Health page: one waiting for review, or one
    /// that was stopped before it was sent. The Changes page names it, so it never says nothing needs
    /// the owner while Scout's own code does.
    static func ownCodeWaiting(_ ids: [String]) -> Bool {
        ids.contains { ["engine.review_pending", "engine.push_refused"].contains(kind($0)) }
    }

    /// `slot.stale:<key>` → `slot.stale`.
    private static func kind(_ id: String) -> String {
        id.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false).first.map(String.init) ?? id
    }
}
