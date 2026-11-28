import Foundation

/// One owner action on the thread page: a thread verb in the header, or an
/// experiment's action on its line. Task 8 wires them; until then they render
/// disabled.
nonisolated enum LabVerb: Equatable, Sendable {
    case approve, edit, reject, pause, resume, close, reopen, veto, stop, open, comment

    /// The button's word.
    var title: String {
        switch self {
        case .approve: return "Approve"
        case .edit:    return "Edit"
        case .reject:  return "Reject"
        case .pause:   return "Pause"
        case .resume:  return "Resume"
        case .close:   return "Close"
        case .reopen:  return "Reopen"
        case .veto:    return "Veto"
        case .stop:    return "Stop"
        case .open:    return "Open"
        case .comment: return "Comment"
        }
    }
}

/// The thread page's text and rules, kept out of the view so they can be tested.
/// Everything here reads `lab show` (and the list row, for `last_run` and
/// `running_detail`); nothing parses a lab file.
nonisolated enum LabThreadModel {
    static let goneMessage = "This thread is gone. It may have been removed or made private."
    static let formatProblem = "This thread doesn't match the lab format. Scout's lint names each line below."
    /// Under an owner comment Scout hasn't answered yet, so it never seems to vanish.
    static let waiting = "Waiting for the next research run"

    // MARK: - Header

    /// "Active · last Nov 21 01:11", or just the status before the first run.
    static func header(_ doc: LabThreadDocument, summary: LabThreadSummary?) -> String {
        let status = capitalized(doc.status)
        guard let lastRun = summary?.lastRun else { return status }
        return "\(status) · last \(stampText(lastRun))"
    }

    /// The owner's verbs for a thread in `status`. A thread with problems keeps them.
    static func verbs(for status: String) -> [LabVerb] {
        switch status {
        case "proposed": return [.approve, .edit, .reject]
        case "active":   return [.pause, .close]
        case "paused":   return [.resume, .close]
        case "closed", "rejected": return [.reopen]
        default:         return []
        }
    }

    // MARK: - Experiments

    /// The running detail the list row carries for `eid`, if any.
    static func detail(for eid: String, in summary: LabThreadSummary?) -> LabRunningDetail? {
        summary?.experiments.runningDetail.first { $0.eid == eid }
    }

    /// What an experiment is doing, in a few words.
    static func experimentLine(_ e: LabExperiment, detail: LabRunningDetail?) -> String {
        switch e.status {
        case "planned":
            guard let notBefore = e.frontmatter?.notBefore else { return "planned" }
            return "planned, runs after \(stampText(notBefore))"
        case "running":
            if let detail, detail.detached {
                if detail.finished == true { return "finished, waiting for the next research run" }
                if let elapsed = detail.elapsed, let deadline = detail.deadline {
                    return "running, \(elapsed) of \(deadline)"
                }
            }
            return e.when.isEmpty ? "running" : "running, \(e.when)"
        default:
            // done, abandoned, vetoed: the status word, when, and the note.
            var line = e.when.isEmpty ? e.status : "\(e.status) \(e.when)"
            if let note = e.note, !note.isEmpty { line += " — \(note)" }
            return line
        }
    }

    /// The actions on an experiment's line. There is never a Start or "Run now".
    static func experimentActions(_ e: LabExperiment, threadStatus: String, detail: LabRunningDetail?) -> [LabVerb] {
        var actions: [LabVerb] = []
        let live = e.status == "planned" || e.status == "running"
        if live && (threadStatus == "active" || threadStatus == "paused") { actions.append(.veto) }
        if e.status == "running" && detail?.detached == true && detail?.finished != true { actions.append(.stop) }
        actions.append(.open)
        actions.append(.comment)
        return actions
    }

    static func privateExperimentsLine(_ count: Int) -> String {
        "\(count) private experiment\(count == 1 ? "" : "s") not shown"
    }

    // MARK: - Questions

    /// "Open questions (2 of 4 open)": answered and dropped count toward the total.
    static func openQuestionsTitle(_ doc: LabThreadDocument) -> String {
        "Open questions (\(doc.open.count) of \(doc.open.count + doc.answered.count) open)"
    }

    /// "Answered (1) · Dropped (1)", the closed questions' disclosure.
    static func answeredTitle(_ doc: LabThreadDocument) -> String {
        let answered = doc.answered.filter { $0.status == "answered" }.count
        let dropped = doc.answered.filter { $0.status == "dropped" }.count
        return "Answered (\(answered)) · Dropped (\(dropped))"
    }

    /// The experiments whose frontmatter names `qid` among their questions.
    static func experimentIDs(targeting qid: String, in doc: LabThreadDocument) -> [String] {
        doc.experiments.filter { $0.frontmatter?.questions?.contains(qid) == true }.map(\.eid)
    }

    /// Scout's replies anywhere under `comments`.
    static func replyCount(_ comments: [LabComment]) -> Int {
        comments.reduce(0) { total, c in total + (c.isScout ? 1 : 0) + replyCount(c.replies) }
    }

    // MARK: - Timeline

    /// "<tag> — <first bullet>", with `**Did:**`-style labels taken out.
    static func timelineLine(_ t: LabTimelineEntry) -> String {
        guard let first = t.bullets.first else { return t.tag }
        let text = first
            .replacingOccurrences(of: #"\*\*[^*]+:\*\*\s*"#, with: "", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        return text.isEmpty ? t.tag : "\(t.tag) — \(text)"
    }

    /// The timeline, newest first. Stamps compare as strings (one format, one zone).
    static func timelineNewestFirst(_ doc: LabThreadDocument) -> [LabTimelineEntry] {
        doc.timeline.enumerated()
            .sorted { $0.element.stamp != $1.element.stamp ? $0.element.stamp > $1.element.stamp : $0.offset < $1.offset }
            .map(\.element)
    }

    // MARK: - Replies and seen

    /// The newest Scout reply stamp anywhere in the thread: its own comments and
    /// every question's and experiment's, at any depth.
    static func newestReply(_ doc: LabThreadDocument) -> String? {
        let all = doc.comments
            + doc.open.flatMap(\.comments)
            + doc.answered.flatMap(\.comments)
            + doc.experiments.flatMap(\.comments)
        return scoutStamps(all).max()
    }

    /// An owner comment Scout hasn't replied to yet.
    static func isWaiting(_ c: LabComment) -> Bool {
        !c.isScout && !hasScoutReply(c.replies)
    }

    private static func hasScoutReply(_ comments: [LabComment]) -> Bool {
        comments.contains { $0.isScout || hasScoutReply($0.replies) }
    }

    private static func scoutStamps(_ comments: [LabComment]) -> [String] {
        comments.flatMap { c -> [String] in
            let own = c.isScout ? [c.stamp].compactMap { $0 } : []
            return own + scoutStamps(c.replies)
        }
    }

    // MARK: - Problems

    static func problemLine(_ p: LabProblem) -> String {
        "line \(p.line): \(p.message)"
    }

    // MARK: - Dates

    /// "Nov 21 13:00" from the engine's `2026-11-21 13:00` or `2026-11-21T13:00`.
    /// These are vault-local times, so nothing shifts zones: both formatters use
    /// one fixed zone. A stamp the app can't read is shown as written.
    static func stampText(_ stamp: String) -> String {
        for format in ["yyyy-MM-dd HH:mm", "yyyy-MM-dd'T'HH:mm"] {
            let parse = fixedFormatter(format)
            if let date = parse.date(from: stamp) {
                return fixedFormatter("MMM d HH:mm").string(from: date)
            }
        }
        return stamp
    }

    private static func fixedFormatter(_ format: String) -> DateFormatter {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.timeZone = TimeZone(secondsFromGMT: 0)
        f.dateFormat = format
        return f
    }

    private static func capitalized(_ word: String) -> String {
        word.prefix(1).uppercased() + word.dropFirst()
    }
}
