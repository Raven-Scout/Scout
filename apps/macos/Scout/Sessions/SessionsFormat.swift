import Foundation

/// Small pure formatters the Sessions views share.
nonisolated enum SessionsFormat {

    /// How long ago, in words: "just now", "25 min ago", "3 h ago", "1 day
    /// ago", "6 days ago". nil when the date isn't known.
    static func age(_ date: Date?, now: Date) -> String? {
        guard let date else { return nil }
        let seconds = max(0, Int(now.timeIntervalSince(date)))
        if seconds < 60 { return "just now" }
        if seconds < 3600 { return "\(seconds / 60) min ago" }
        if seconds < 86_400 { return "\(seconds / 3600) h ago" }
        return "\(PlainText.count(seconds / 86_400, "day")) ago"
    }

    /// The line under the page title when the list on screen is old: "Last
    /// read 12 min ago". nil while it is fresh, which is nearly always; the
    /// page says nothing about its own upkeep then. The threshold is twice
    /// the slowest refresh cadence, so an ordinary wait never trips it.
    static func staleNote(lastReadAt: Date?, now: Date, after: TimeInterval = 10 * 60) -> String? {
        guard let lastReadAt, now.timeIntervalSince(lastReadAt) > after,
              let age = age(lastReadAt, now: now) else { return nil }
        return "Last read \(age)"
    }

    /// What the line at the foot of the list says when Scout couldn't look
    /// up pull requests on GitHub.
    static func prProblemsSummary(count: Int) -> String {
        count == 1
            ? "Scout couldn't check a pull request on GitHub, so its status here may be out of date."
            : "Scout couldn't check \(count) pull requests on GitHub, so their status here may be out of date."
    }

    /// `claude-opus-5` → `opus-5`
    static func shortModel(_ model: String) -> String {
        model.hasPrefix("claude-") ? String(model.dropFirst("claude-".count)) : model
    }

    /// Where "Resume in a terminal" runs `claude --resume`. `claude --resume <id>` finds a
    /// session only from the folder it ran in, so that folder comes first:
    /// the `cwd` its transcript records (the index's transcript path, else a
    /// search of `claudeHome/projects` by id, as Action Items does), then the
    /// index's `cwd`. When that folder is gone, the project folder (spec
    /// §6.4), flagged so the page can say so. nil when neither exists: the
    /// page says so rather than resuming from the home folder, where the
    /// session is never found. Reads files, so callers run it
    /// off the main thread. `claudeHome` nil skips the search (tests).
    static func resumeFolder(
        for session: AgentSession,
        claudeHome: URL?,
        exists: (String) -> Bool = { FileManager.default.fileExists(atPath: $0) }
    ) -> ResumeFolder? {
        if let path = session.transcript?.path, !path.isEmpty,
           let folder = ClaudeSessionFolder.cwd(inTranscript: URL(fileURLWithPath: path)) {
            return .own(folder)
        }
        if let id = session.cliSessionID, let claudeHome,
           let folder = ClaudeSessionFolder.folder(forSessionID: id, claudeHome: claudeHome) {
            return .own(folder)
        }
        if !session.cwd.isEmpty, exists(session.cwd) {
            return .own(URL(fileURLWithPath: session.cwd, isDirectory: true))
        }
        if !session.originCwd.isEmpty, session.originCwd != session.cwd, exists(session.originCwd) {
            return .project(URL(fileURLWithPath: session.originCwd, isDirectory: true))
        }
        return nil
    }
}

/// The folder "Resume in a terminal" runs in, and whether it is the session's own.
nonisolated enum ResumeFolder: Equatable, Sendable {
    /// The folder the session ran in, where `claude --resume` finds it.
    case own(URL)
    /// The session's own folder is gone (a removed worktree); this is its
    /// project folder, where `claude --resume` may not find it.
    case project(URL)

    var url: URL {
        switch self {
        case .own(let url), .project(let url): return url
        }
    }
}
