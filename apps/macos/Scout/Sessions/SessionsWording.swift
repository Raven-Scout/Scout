import Foundation

/// The Sessions page's sentences. A row says why it is on the page in plain
/// words, worked out here from what the session and its pull request record,
/// never by showing the engine's own reason text.
nonisolated enum SessionsWording {

    // MARK: A row's second line

    /// "Example Repo · 25 min ago", then who started it when another session
    /// did. A "Working now" row leaves the age out (it is always seconds) and
    /// names its helpers instead: "Example Repo · paused · 2 helper sessions
    /// working".
    static func meta(for row: SessionsPageRow, now: Date) -> String {
        var parts = [row.projectName]
        if row.section == .working {
            if row.helpersWorking > 0 || row.session.state != .running {
                parts.append(row.session.state.words)
            }
            if row.helpersWorking > 0 {
                parts.append("\(PlainText.count(row.helpersWorking, "helper session")) working")
            }
        } else {
            if let age = SessionsFormat.age(row.session.lastActivityAt, now: now) { parts.append(age) }
            if let startedBy = row.startedBy { parts.append("started by \u{201C}\(startedBy)\u{201D}") }
        }
        return parts.joined(separator: " · ")
    }

    // MARK: Why a session is on the page

    /// One or two plain sentences: why this session needs you, or what it is
    /// waiting for. nil for a session that is working, paused, idle or
    /// finished: there is nothing to explain.
    static func why(_ session: AgentSession, now: Date) -> String? {
        switch session.state {
        case .needsYou:
            var sentences: [String] = []
            if session.transcript?.lastTurn.kind == "question" { sentences.append("Claude asked you a question.") }
            if let pr = session.livePR, let needs = sentence(for: pr, facts: needs(of: pr)) { sentences.append(needs) }
            return sentences.isEmpty ? fallback(session) : sentences.joined(separator: " ")
        case .waiting:
            guard let pr = session.livePR, let waits = sentence(for: pr, facts: waits(of: pr, now: now)) else {
                return fallback(session)
            }
            return waits
        case .running, .parked, .stale, .done:
            return nil
        }
    }

    /// Whether the row's sentence is about a pull request, so the row offers
    /// to open it.
    static func isAboutPullRequest(_ session: AgentSession, now: Date) -> Bool {
        guard let pr = session.livePR else { return false }
        switch session.state {
        case .needsYou: return !needs(of: pr).isEmpty
        case .waiting:  return !waits(of: pr, now: now).isEmpty
        case .running, .parked, .stale, .done: return false
        }
    }

    /// The row's quiet extra line when the last look at GitHub failed and the
    /// pull request's status is an older one.
    static func outOfDateNote(_ session: AgentSession, now: Date) -> String? {
        guard isAboutPullRequest(session, now: now), session.livePR?.stale == true else { return nil }
        return outOfDate
    }

    static let outOfDate = "Pull request status may be out of date."

    /// What about an open pull request asks for a decision.
    static func needs(of pr: SessionPR) -> [String] {
        var facts: [String] = []
        if pr.reviewDecision == "CHANGES_REQUESTED" { facts.append("changes requested") }
        if pr.checks == "failing" { facts.append("checks failing") }
        if pr.mergeState == "DIRTY" { facts.append("merge conflict") }
        let reviewDone = pr.reviewDecision == "APPROVED" || (pr.reviewDecision.isEmpty && !pr.reviewRequested)
        if ["passing", "none"].contains(pr.checks), pr.mergeState == "CLEAN", reviewDone { facts.append("ready to merge") }
        return facts
    }

    /// What an open pull request is waiting for on GitHub.
    static func waits(of pr: SessionPR, now: Date) -> [String] {
        var facts: [String] = []
        if pr.reviewRequested || pr.reviewDecision == "REVIEW_REQUIRED" {
            let days = pr.updatedAt.map { max(0, Int(now.timeIntervalSince($0))) / 86_400 } ?? 0
            facts.append(days > 0 ? "waiting \(PlainText.count(days, "day")) for review" : "waiting for review")
        }
        if pr.checks == "pending" { facts.append("checks running") }
        return facts
    }

    /// "Pull request #98: changes requested, checks failing."
    private static func sentence(for pr: SessionPR, facts: [String]) -> String? {
        facts.isEmpty ? nil : "Pull request #\(pr.number): \(facts.joined(separator: ", "))."
    }

    /// A reason this build can't put in its own words (a newer engine's).
    /// The engine's first reason, as a sentence.
    private static func fallback(_ session: AgentSession) -> String? {
        guard let reason = session.primaryReason?.trimmingCharacters(in: .whitespacesAndNewlines),
              !reason.isEmpty else { return nil }
        return reason.prefix(1).uppercased() + reason.dropFirst() + (reason.hasSuffix(".") ? "" : ".")
    }

    // MARK: The detail pane

    /// The line under the title: "Needs you · last active 1 h ago · still
    /// open in Claude".
    static func stateLine(_ session: AgentSession, now: Date) -> String {
        var parts = [session.state.label]
        if let age = SessionsFormat.age(session.lastActivityAt, now: now) { parts.append("last active \(age)") }
        if session.isOpen { parts.append(session.isInClaudeApp ? "still open in Claude" : "still open in a terminal") }
        return parts.joined(separator: " · ")
    }

    /// A pull request's status in words: "Open, changes requested, checks
    /// failing". The pane is the one place a draft's checks are shown.
    static func status(of pr: SessionPR) -> String {
        switch pr.state {
        case "MERGED": return "Merged"
        case "CLOSED": return "Closed"
        case "OPEN":   break
        default:       return "Status not known yet"
        }
        var parts = [pr.isDraft ? "Draft" : "Open"]
        if !pr.isDraft {
            switch pr.reviewDecision {
            case "CHANGES_REQUESTED": parts.append("changes requested")
            case "APPROVED":          parts.append("approved")
            case "REVIEW_REQUIRED":   parts.append("waiting for review")
            default:                  if pr.reviewRequested { parts.append("waiting for review") }
            }
        }
        switch pr.checks {
        case "passing": parts.append("checks passing")
        case "failing": parts.append("checks failing")
        case "pending": parts.append("checks running")
        default:        break
        }
        if pr.mergeState == "DIRTY" { parts.append("merge conflict") }
        return parts.joined(separator: ", ")
    }
}
