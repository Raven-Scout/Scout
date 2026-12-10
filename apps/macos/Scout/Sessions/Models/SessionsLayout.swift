import Foundation

/// Lookups the Sessions page and the sidebar badge share: which sessions
/// count, what a project is called, and who started whom. What the page
/// lists, and in what order, is `SessionsPage`.
nonisolated enum SessionsLayout {

    // MARK: What counts

    /// Whether a session can be listed at all: never one of Scout's own runs,
    /// never one archived in Claude.
    static func isListed(_ session: AgentSession) -> Bool {
        !session.isScoutRun && !session.isArchived
    }

    /// The sidebar badge: the sessions in the page's "Needs you" section.
    static func needsYouCount(in index: SessionIndex) -> Int {
        index.sessions.filter { $0.state == .needsYou && isListed($0) }.count
    }

    // MARK: Ordering

    /// Most recently active first, then id so equal sessions never swap
    /// between refreshes.
    static func recencyOrder(_ a: AgentSession, _ b: AgentSession) -> Bool {
        let la = a.lastActivityAt ?? .distantPast
        let lb = b.lastActivityAt ?? .distantPast
        if la != lb { return la > lb }
        return a.id < b.id
    }

    // MARK: Projects

    /// A project's name as every part of the page shows it: a row, the detail
    /// pane, the copied summary. Same-named projects are told apart.
    static func projectName(for key: String, in index: SessionIndex,
                            home: String = FileManager.default.homeDirectoryForCurrentUser.path) -> String {
        projectNames(in: index, home: home)[key] ?? basename(key)
    }

    /// Every project key in the index (its projects, then any key only a
    /// session names, under its folder's name) to the name the page shows,
    /// disambiguated by `DisplayName.projectNames`.
    static func projectNames(in index: SessionIndex,
                             home: String = FileManager.default.homeDirectoryForCurrentUser.path) -> [String: String] {
        let listed = index.projects.map { (key: $0.key, name: $0.name) }
        let unlisted = index.sessions.map(\.projectKey).map { (key: $0, name: basename($0)) }
        return DisplayName.projectNames(listed + unlisted, home: home)
    }

    static func basename(_ key: String) -> String {
        let base = (key as NSString).lastPathComponent
        return base.isEmpty ? key : base
    }

    // MARK: Who started whom

    static func parent(of session: AgentSession, in index: SessionIndex) -> AgentSession? {
        guard let parentID = session.parentSessionID else { return nil }
        return index.sessions.first { $0.id == parentID }
    }

    static func children(of session: AgentSession, in index: SessionIndex) -> [AgentSession] {
        index.sessions.filter { $0.parentSessionID == session.id }.sorted(by: recencyOrder)
    }
}
