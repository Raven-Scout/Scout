import Foundation

/// The page's sections, in the order it shows them.
nonisolated enum SessionsSection: Int, CaseIterable, Hashable, Identifiable, Sendable {
    /// Claude asked something, or a pull request needs a decision.
    case needsYou
    /// Claude is working. Nothing to do.
    case working
    /// GitHub is running checks or a review is pending. Nothing to do yet.
    case waiting

    var id: Int { rawValue }

    var title: String {
        switch self {
        case .needsYou: return "Needs you"
        case .working:  return "Working now"
        case .waiting:  return "Waiting on GitHub"
        }
    }
}

/// One row on the page.
nonisolated struct SessionsPageRow: Identifiable, Equatable, Sendable {
    let section: SessionsSection
    let session: AgentSession
    let projectName: String
    /// The title of the session that started this one, when that session is
    /// one the page could list (never one of Scout's own runs).
    let startedBy: String?
    /// "Working now" only: the sessions this one started that are working.
    /// They are counted on this row, not listed as rows of their own.
    let helpersWorking: Int

    var id: String { session.id }
}

/// Everything the Sessions page lists: the sessions that need you, then the
/// ones working, then the ones waiting on GitHub. A session in any other
/// state is not on the page; Claude's own app lists those.
nonisolated struct SessionsPage: Equatable, Sendable {
    let needsYou: [SessionsPageRow]
    let working: [SessionsPageRow]
    let waiting: [SessionsPageRow]
    /// Every session that is working, the helpers counted on a row included.
    let workingSessions: Int

    var isEmpty: Bool { needsYou.isEmpty && working.isEmpty && waiting.isEmpty }

    func rows(in section: SessionsSection) -> [SessionsPageRow] {
        switch section {
        case .needsYou: return needsYou
        case .working:  return working
        case .waiting:  return waiting
        }
    }

    /// The sections to draw. "Needs you" is drawn whenever anything is, so
    /// that when it is empty it can say so; the other two only with rows.
    var sections: [SessionsSection] {
        guard !isEmpty else { return [] }
        return SessionsSection.allCases.filter { $0 == .needsYou || !rows(in: $0).isEmpty }
    }

    /// The count beside a section's heading, or nil for an empty section.
    /// "5 sessions in 3 rows" when helpers are counted on their starters' rows.
    func headingNote(for section: SessionsSection) -> String? {
        let rows = rows(in: section).count
        guard rows > 0 else { return nil }
        if section == .working, workingSessions != rows {
            return "\(PlainText.count(workingSessions, "session")) in \(PlainText.count(rows, "row"))"
        }
        return "\(rows)"
    }

    /// The line under the page title: "2 need you · 5 working · 1 waiting on
    /// GitHub". nil when the page lists nothing.
    var summary: String? {
        var parts: [String] = []
        if !needsYou.isEmpty { parts.append(needsYou.count == 1 ? "1 needs you" : "\(needsYou.count) need you") }
        if workingSessions > 0 { parts.append("\(workingSessions) working") }
        if !waiting.isEmpty { parts.append("\(waiting.count) waiting on GitHub") }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    // MARK: Building

    init(needsYou: [SessionsPageRow] = [], working: [SessionsPageRow] = [],
         waiting: [SessionsPageRow] = [], workingSessions: Int = 0) {
        self.needsYou = needsYou
        self.working = working
        self.waiting = waiting
        self.workingSessions = workingSessions
    }

    init(index: SessionIndex, home: String = FileManager.default.homeDirectoryForCurrentUser.path) {
        let names = SessionsLayout.projectNames(in: index, home: home)
        let byID = Dictionary(index.sessions.map { ($0.id, $0) }, uniquingKeysWith: { first, _ in first })
        let listed = index.sessions.filter(SessionsLayout.isListed)

        func row(_ session: AgentSession, in section: SessionsSection, helpers: Int = 0) -> SessionsPageRow {
            SessionsPageRow(
                section: section,
                session: session,
                projectName: names[session.projectKey] ?? SessionsLayout.basename(session.projectKey),
                startedBy: session.parentSessionID.flatMap { byID[$0] }
                    .flatMap { SessionsLayout.isListed($0) ? $0.displayTitle : nil },
                helpersWorking: helpers)
        }
        func rows(_ state: AgentSessionState, in section: SessionsSection) -> [SessionsPageRow] {
            listed.filter { $0.state == state }.sorted(by: SessionsLayout.recencyOrder).map { row($0, in: section) }
        }

        // A working session is listed under the session that started it, so a
        // session and the helpers it started are one row.
        let running = listed.filter { $0.state == .running }
        var groups: [String: (lead: AgentSession, members: [AgentSession])] = [:]
        for session in running {
            let lead = Self.lead(of: session, in: byID)
            groups[lead.id, default: (lead, [])].members.append(session)
        }
        let working = groups.values
            .map { group -> (row: SessionsPageRow, latest: Date) in
                let helpers = group.members.filter { $0.id != group.lead.id }.count
                let latest = group.members.compactMap(\.lastActivityAt).max() ?? .distantPast
                return (row(group.lead, in: .working, helpers: helpers), latest)
            }
            .sorted { a, b in a.latest != b.latest ? a.latest > b.latest : a.row.id < b.row.id }
            .map(\.row)

        self.init(needsYou: rows(.needsYou, in: .needsYou), working: working,
                  waiting: rows(.waiting, in: .waiting), workingSessions: running.count)
    }

    /// The session a working one is listed under: the furthest session up its
    /// chain of starters that the page can list. Itself when nothing started
    /// it, or when what started it isn't in the list.
    static func lead(of session: AgentSession, in byID: [String: AgentSession]) -> AgentSession {
        var lead = session
        var seen: Set<String> = [session.id]
        while let parentID = lead.parentSessionID, let parent = byID[parentID],
              SessionsLayout.isListed(parent), seen.insert(parentID).inserted {
            lead = parent
        }
        return lead
    }
}

/// What the page shows under its title.
nonisolated enum SessionsPageContent: Equatable, Sendable {
    /// No list yet, or only an old one that lists nothing: still reading.
    /// The page claims nothing about the sessions until it has read them.
    case reading
    /// There is no list and reading it failed. The banner above says why.
    case unavailable
    /// At least one session needs you, is working or is waiting.
    case sessions(SessionsPage)
    /// The list was read and nothing is live: one sentence says so.
    case nothingLive(String)

    static let nothingLiveNow = "Nothing needs you right now, and no session is working or waiting."
    /// When the last read failed, the page speaks for the list it still has.
    static let nothingLiveThen = "When Scout last read your sessions, nothing needed you and none was working or waiting."

    /// - Parameters:
    ///   - index: the list on screen, nil before the first one is read.
    ///   - hasProblem: the last read failed, or the engine can't be used.
    ///   - hasRefreshed: a read has succeeded since the app started. Until
    ///     then `index` is the copy saved by an earlier launch.
    static func resolve(index: SessionIndex?, hasProblem: Bool, hasRefreshed: Bool,
                        home: String = FileManager.default.homeDirectoryForCurrentUser.path) -> SessionsPageContent {
        guard let index else { return hasProblem ? .unavailable : .reading }
        let page = SessionsPage(index: index, home: home)
        if !page.isEmpty { return .sessions(page) }
        if hasProblem { return .nothingLive(nothingLiveThen) }
        return hasRefreshed ? .nothingLive(nothingLiveNow) : .reading
    }
}
