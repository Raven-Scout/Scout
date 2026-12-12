import Foundation

/// One owner action on the thread page: a thread verb in the header, or an
/// experiment's action on its line. While a write is in flight they render disabled.
/// A proposal has no Edit: the owner changes one by commenting on it.
nonisolated enum LabVerb: Equatable, Sendable {
    case approve, reject, pause, resume, close, reopen, veto, stop, open, comment

    /// The button's word. The engine's `reject` reads as Decline.
    var title: String {
        switch self {
        case .approve: return "Approve"
        case .reject:  return "Decline"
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
    /// The owner reads every thread, private ones too, so a thread is gone only when its
    /// folder is: rejected and cleaned up, renamed, or deleted.
    static let goneMessage = "This thread is gone. It may have been renamed or removed."
    /// The pill on a private thread, in the list and on its page.
    static let privatePill = "Private"
    static let privateHelp = "Private: only you and your own scheduled runs see this thread"

    /// Whether a thread shows the Private pill: its `visibility` read the way the KB tree
    /// reads a note's (`KBPrivacyBadge`), so an odd value counts as private, as the engine
    /// reads it.
    static func isPrivate(visibility: String, path: String) -> Bool {
        KBPrivacyBadge.badge(for: KBPrivacyLabel(path: path, visibility: visibility, localOnly: nil, denied: nil))
            == .locked
    }
    /// What a thread the engine couldn't read cleanly says on its page. The engine's own
    /// line-numbered list sits under it, behind "Technical details".
    static let formatProblem = "Part of this thread could not be read."
    /// Under an owner comment Scout hasn't answered yet, so it never seems to vanish.
    static let waiting = "Waiting for the next research run"
    /// Beside Approve and Decline: there is no Edit, so this is how a proposal changes.
    static let proposalHint = "To change this proposal, comment on it below. Scout reads your comment before it starts."

    // MARK: - Header

    /// "Active · last worked on Nov 21", or just the status before the first run.
    static func header(_ doc: LabThreadDocument, summary: LabThreadSummary?) -> String {
        let status = capitalized(doc.status)
        guard let lastRun = summary?.lastRun else { return status }
        let day = LabListModel.monthDayText(lastRun) ?? stampText(lastRun)
        return "\(status) · last worked on \(day)"
    }

    /// The owner's verbs for a thread in `status`. A thread with problems keeps them.
    static func verbs(for status: String) -> [LabVerb] {
        switch status {
        case "proposed": return [.approve, .reject]
        case "active":   return [.pause, .close]
        case "paused":   return [.resume, .close]
        case "closed", "rejected": return [.reopen]
        default:         return []
        }
    }

    /// The verbs shown as buttons in the header: a proposal's yes and no. Everything else
    /// (pause, resume, close, reopen) is rare, so it sits in the header's ⋯ menu.
    static func headerButtons(for status: String) -> [LabVerb] {
        verbs(for: status).filter { $0 == .approve || $0 == .reject }
    }

    /// The verbs in the header's ⋯ menu.
    static func menuVerbs(for status: String) -> [LabVerb] {
        verbs(for: status).filter { $0 != .approve && $0 != .reject }
    }

    /// Whether the owner can comment on a thread in `status`: the engine refuses every
    /// comment on a rejected thread until it is reopened (ruling R5).
    static func canComment(status: String) -> Bool {
        status != "rejected"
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
            return e.when.isEmpty ? "running" : "running, \(startedText(e.when))"
        default:
            // done, abandoned, vetoed: the status word, when, and the note.
            var line = e.when.isEmpty ? e.status : "\(e.status) \(e.when)"
            if let note = e.note, !note.isEmpty { line += " — \(note)" }
            return line
        }
    }

    /// The actions on an experiment's line. There is never a Start or "Run now", and no
    /// Comment: the thread's one composer, at its foot, can be pointed at an experiment.
    static func experimentActions(_ e: LabExperiment, threadStatus: String, detail: LabRunningDetail?) -> [LabVerb] {
        var actions: [LabVerb] = []
        let live = e.status == "planned" || e.status == "running"
        if live && (threadStatus == "active" || threadStatus == "paused") { actions.append(.veto) }
        if e.status == "running" && detail?.detached == true && detail?.finished != true { actions.append(.stop) }
        actions.append(.open)
        return actions
    }

    /// The engine's "started 2026-11-21 13:05" with its stamp read like the planned
    /// line's ("started Nov 21 13:05"). Anything else is shown as written.
    private static func startedText(_ when: String) -> String {
        let prefix = "started "
        guard when.hasPrefix(prefix) else { return when }
        return prefix + stampText(String(when.dropFirst(prefix.count)))
    }

    /// "cap $1.00 · targets Q3" under a planned or running experiment, from its note's
    /// frontmatter; either half alone when the other is missing, nil when both are or the
    /// experiment is over.
    static func experimentTerms(_ e: LabExperiment) -> String? {
        guard e.status == "planned" || e.status == "running" else { return nil }
        var parts: [String] = []
        if let cap = e.frontmatter?.costCapUsd {
            parts.append("cap " + String(format: "$%.2f", locale: Locale(identifier: "en_US_POSIX"), cap))
        }
        if let questions = e.frontmatter?.questions, !questions.isEmpty {
            parts.append("targets " + questions.joined(separator: ", "))
        }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    static func privateExperimentsLine(_ count: Int) -> String {
        "\(count) private experiment\(count == 1 ? "" : "s") not shown"
    }

    // MARK: - Questions

    /// "Still open (2)". nil for a thread with no questions at all, which shows no section.
    static func openQuestionsTitle(_ doc: LabThreadDocument) -> String? {
        let total = doc.open.count + doc.answered.count
        guard total > 0 else { return nil }
        return "Still open (\(doc.open.count))"
    }

    /// "answered 2026-11-20 — <note>" under an answered or dropped question; the date
    /// and the note each drop out when the engine gives none.
    static func closedQuestionLine(_ q: LabQuestion) -> String {
        var line = q.when.isEmpty ? q.status : "\(q.status) \(q.when)"
        if let note = q.note, !note.isEmpty { line += " — \(note)" }
        return line
    }

    /// "Answered (1) · Dropped (1)", the closed questions' disclosure. A part with nothing in
    /// it is left out ("Answered (4)"), so a zero never reads as news.
    static func answeredTitle(_ doc: LabThreadDocument) -> String {
        let answered = doc.answered.filter { $0.status == "answered" }.count
        let dropped = doc.answered.filter { $0.status == "dropped" }.count
        let parts = [answered > 0 ? "Answered (\(answered))" : nil, dropped > 0 ? "Dropped (\(dropped))" : nil]
            .compactMap { $0 }
        // Neither status is known to the app: still say how many are closed.
        return parts.isEmpty ? "Closed (\(doc.answered.count))" : parts.joined(separator: " · ")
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

    /// The timeline, newest first. Stamps compare as strings (one zone), with the
    /// `T` form read as a space: raw, "…T09:00" would sort after "… 13:00".
    static func timelineNewestFirst(_ doc: LabThreadDocument) -> [LabTimelineEntry] {
        func key(_ stamp: String) -> String { stamp.replacingOccurrences(of: "T", with: " ") }
        return doc.timeline.enumerated()
            .map { (key: key($0.element.stamp), offset: $0.offset, entry: $0.element) }
            .sorted { $0.key != $1.key ? $0.key > $1.key : $0.offset < $1.offset }
            .map(\.entry)
    }

    // MARK: - Replies and seen

    /// The newest Scout reply stamp anywhere in the thread: its own comments and
    /// every question's and experiment's, at any depth. nil when Scout hasn't replied;
    /// "" when it has but no reply carries a stamp, so opening the thread still records
    /// those replies as seen (`LabListModel.unseen`).
    static func newestReply(_ doc: LabThreadDocument) -> String? {
        let all = doc.comments
            + doc.open.flatMap(\.comments)
            + doc.answered.flatMap(\.comments)
            + doc.experiments.flatMap(\.comments)
        let stamps = scoutStamps(all)
        guard !stamps.isEmpty else { return nil }
        return stamps.compactMap { $0 }.filter { !$0.isEmpty }.max() ?? ""
    }

    /// What an unanswered owner comment says in a thread in `status` (ruling R6). Research
    /// runs answer only in active and paused threads; a rejected thread shows nothing.
    static func waitingLine(status: String) -> String? {
        switch status {
        case "active", "paused": return waiting
        case "proposed": return "Scout answers once you approve this thread"
        case "closed": return "Scout answers if you reopen this thread"
        default: return nil
        }
    }

    /// The line under `c` in a thread in `status`, or nil when it shows none.
    static func waitingNote(_ c: LabComment, status: String) -> String? {
        isWaiting(c) ? waitingLine(status: status) : nil
    }

    /// An owner comment Scout hasn't replied to yet.
    static func isWaiting(_ c: LabComment) -> Bool {
        !c.isScout && !hasScoutReply(c.replies)
    }

    private static func hasScoutReply(_ comments: [LabComment]) -> Bool {
        comments.contains { $0.isScout || hasScoutReply($0.replies) }
    }

    /// One entry per Scout comment at any depth: its stamp, or nil when it has none.
    private static func scoutStamps(_ comments: [LabComment]) -> [String?] {
        comments.flatMap { c -> [String?] in
            let own: [String?] = c.isScout ? [c.stamp] : []
            return own + scoutStamps(c.replies)
        }
    }

    // MARK: - Problems

    static func problemLine(_ p: LabProblem) -> String {
        "line \(p.line): \(p.message)"
    }

    /// The format banner's lines: each lint problem, then the list row's `error` when the
    /// engine couldn't summarize the thread. Empty means the page shows no banner.
    static func problemLines(_ doc: LabThreadDocument, summary: LabThreadSummary?) -> [String] {
        doc.problems.map(problemLine) + [summary?.error].compactMap { $0 }
    }

    // MARK: - What Scout believes now and what changed

    /// How many entries of "What changed" show before "N older".
    static let latestShown = 8

    /// "written 3 days ago · 2 results since"; "undated · …" when the line has no readable date.
    static func standingLine(_ s: LabStanding, now: Date, calendar: Calendar = .current) -> String {
        let since: String
        switch s.resultsSince {
        case 0: since = "no results since"
        case 1: since = "1 result since"
        default: since = "\(s.resultsSince) results since"
        }
        guard let day = LabListModel.relativeDay(s.asOf, now: now, calendar: calendar) else {
            return "\(LabThreadCopy.undated) · \(since)"
        }
        return "written \(day) · \(since)"
    }

    /// "What changed"'s newest `latestShown` entries, and the rest behind "N older".
    static func changesSplit(_ lines: [LabChangeLine]) -> (shown: [LabChangeLine], older: [LabChangeLine]) {
        (Array(lines.prefix(latestShown)), Array(lines.dropFirst(latestShown)))
    }

    /// A result said in words: "Study T3: <title>", "Answered Q5: <title>", "Research run: <title>".
    static func feedLabel(_ item: LabFeedItem) -> String {
        kindLabel(kind: item.kind, id: item.id, title: item.title)
    }

    /// A running item said in words: "Study T2: <title>", "Planned study T3: <title>".
    static func runningLabel(_ item: LabRunningItem) -> String {
        kindLabel(kind: item.kind, id: item.id, title: item.title)
    }

    private static func kindLabel(kind: String, id: String, title: String) -> String {
        let lead: String
        switch kind {
        case "question": lead = "Answered \(id)"
        case "run": lead = "Research run"
        case "study": lead = "Study \(id)"
        case "experiment": lead = "Experiment \(id)"
        case "prereg": lead = "Planned study \(id)"
        default: lead = id
        }
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? lead : "\(lead): \(trimmed)"
    }

    /// The KB note a feed item's `ref` names: its file name without `.md` (ruling R11).
    static func noteName(_ ref: String) -> String {
        let file = ref.split(separator: "/").last.map(String.init) ?? ref
        return file.hasSuffix(".md") ? String(file.dropLast(3)) : file
    }

    /// "started Nov 21" for a running item's `since`; "started" alone when it has none or
    /// it can't be read.
    static func startedLine(_ since: String?) -> String {
        guard let since, since.count >= 10,
              let date = fixedFormatter("yyyy-MM-dd").date(from: String(since.prefix(10))) else { return "started" }
        return "started \(fixedFormatter("MMM d").string(from: date))"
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

    static func capitalized(_ word: String) -> String {
        word.prefix(1).uppercased() + word.dropFirst()
    }
}
