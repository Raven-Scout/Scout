import Foundation

nonisolated enum LabGroup: CaseIterable {
    case needsYou, active, paused, closedAndRejected

    var title: String {
        switch self {
        case .needsYou: "Needs you"
        case .active: "Active"
        case .paused: "Paused"
        case .closedAndRejected: "Closed and rejected"
        }
    }
}

/// One line of the Lab list. A row keeps its markers as plain values so the view stays dumb.
nonisolated struct LabRow: Identifiable, Equatable {
    let id: String
    let title: String
    let question: String
    let progress: String
    /// The engine's raw `last_run` stamp; the views format it.
    let lastRun: String?
    /// "Experiment" shows when an experiment is planned or running.
    let hasExperiment: Bool
    /// "Scout replied" shows when this is above 0.
    let unseenReplies: Int
    /// Why the thread is under "Needs you"; nil in every other group.
    let needsYouReason: String?
    /// The engine couldn't read the thread cleanly, or found problems in it.
    let isBroken: Bool
    /// The thread's `visibility` is private: the row shows the Private pill.
    let isPrivate: Bool
    /// "Today · <headline>": the newest result, its day first; nil when the thread has no result yet.
    let latestLine: String?
    /// "Proposed Nov 20 · starts with 4 questions" on a proposal; nil for every other thread.
    let proposalLine: String?
}

/// Pure logic behind the Lab list: its groups, row text and markers, and the sidebar badge.
nonisolated enum LabListModel {
    /// Non-empty groups only, in `LabGroup` order, each with the thread whose result is newest
    /// first (`newestResultFirst`). Each thread appears once; a row's reason is the first of
    /// proposed, close proposal, planned. `proposedDays` is the day each proposal was made, by
    /// slug (`LabService.proposedDays`); a proposal it doesn't name shows no day.
    static func groups(_ list: LabListDocument, seen: LabSeenStore, proposedDays: [String: String] = [:],
                       now: Date = Date()) -> [(LabGroup, [LabRow])] {
        var buckets: [LabGroup: [LabRow]] = [:]
        for thread in newestResultFirst(list.threads) {
            let reason = needsYouReason(thread)
            let group = reason == nil ? group(for: thread.status) : .needsYou
            buckets[group, default: []].append(
                row(thread, reason: reason, seen: seen, proposedDay: proposedDays[thread.slug], now: now))
        }
        return LabGroup.allCases.compactMap { group in
            guard let rows = buckets[group], !rows.isEmpty else { return nil }
            return (group, rows)
        }
    }

    /// Proposals, close proposals and Scout replies the owner hasn't seen. Unanswered owner
    /// comments are left out: they are Scout's to act on.
    ///
    /// Both counts are the engine's `needs_you`, which counts close proposals on active and
    /// paused threads only (a closed thread keeps Scout's last close comment).
    static func badge(_ list: LabListDocument?, seen: LabSeenStore) -> Int {
        guard let list else { return 0 }
        let unseenTotal = list.threads.reduce(0) { $0 + unseen($1, seen: seen) }
        return list.needsYou.proposals + list.needsYou.closeProposals + unseenTotal
    }

    static func progress(_ counts: LabCounts) -> String {
        let total = counts.open + counts.answered + counts.dropped
        guard total > 0 else { return "No questions yet" }
        var text = "\(counts.open) of \(total) open"
        if counts.raised7d > 0 { text += " · \(counts.raised7d) raised this week" }
        return text
    }

    /// Scout replies stamped after the newest one the owner has seen, or all of them when
    /// nothing is stored. An unstamped reply (stamp "") is seen once anything is stored for
    /// the thread: opening a thread whose replies are all unstamped stores "".
    static func unseen(_ row: LabThreadSummary, seen: LabSeenStore) -> Int {
        guard let newest = seen.newestSeen(row.slug) else { return row.scoutReplies.count }
        return row.scoutReplies.filter { !$0.stamp.isEmpty && $0.stamp > newest }.count
    }

    /// The threads with the one whose result is newest first (`LabFindings.sortKey`). A thread
    /// with no result, or one whose date can't be read, goes last; ties keep the engine's order.
    static func newestResultFirst(_ threads: [LabThreadSummary]) -> [LabThreadSummary] {
        threads.enumerated()
            .map { (key: LabFindings.sortKey($0.element.latest?.date), offset: $0.offset, thread: $0.element) }
            .sorted { a, b in
                switch (a.key, b.key) {
                case let (x?, y?) where x != y: return x > y
                case (.some, nil): return true
                case (nil, .some): return false
                default: return a.offset < b.offset
                }
            }
            .map(\.thread)
    }

    /// The row's newest result, its day first: "Today · <headline>", "3 days ago · <headline>".
    /// The headline is shown as the engine gives it. A result with no headline is named by its
    /// kind instead: "Research run", "Q1 answered", or its id for a study, experiment or prereg.
    /// An undated result, or one whose date can't be read, shows no day. nil for nil.
    static func latestText(_ latest: LabLatest?, now: Date, calendar: Calendar = .current) -> String? {
        guard let latest else { return nil }
        let headline = latest.headline.trimmingCharacters(in: .whitespacesAndNewlines)
        let sentence: String
        if !headline.isEmpty {
            sentence = headline
        } else {
            switch latest.kind {
            case "question": sentence = "\(latest.id) answered"
            case "run": sentence = "Research run"
            default: sentence = latest.id
            }
        }
        guard let day = relativeDay(latest.date, now: now, calendar: calendar) else { return sentence }
        return "\(capitalized(day)) · \(sentence)"
    }

    // MARK: - Proposals

    /// A proposal's status line: "Proposed Nov 20 · starts with 4 questions". The day is left
    /// out when it isn't known yet or can't be read, and the questions when there are none.
    static func proposalLine(_ counts: LabCounts, proposedDay: String?, calendar: Calendar = .current) -> String {
        var text = "Proposed"
        if let day = monthDayText(proposedDay, calendar: calendar) { text += " \(day)" }
        if counts.open > 0 { text += " · starts with \(counts.open) question\(counts.open == 1 ? "" : "s")" }
        return text
    }

    /// The threads still waiting for a yes or no, as slugs in the list's order.
    static func proposalSlugs(_ list: LabListDocument) -> [String] {
        list.threads.filter { $0.status == "proposed" }.map(\.slug)
    }

    /// The day a thread was proposed (`2026-11-20 13:05`), from its page's timeline; nil when
    /// the timeline doesn't say.
    static func proposedDay(_ doc: LabThreadDocument) -> String? {
        doc.timeline.filter { $0.tag == "proposal" }.map(\.stamp).min()
    }

    // MARK: - Days

    /// "today", "yesterday", "3 days ago" (2 to 13 days), else "Nov 7". Reads the first ten
    /// characters of an engine date (`2026-11-21` or `2026-11-21T01:11`) as a calendar day
    /// in `calendar`'s zone. nil for nil or a date it can't read. A day after `now` shows as
    /// "MMM d", never "N days ago".
    static func relativeDay(_ iso: String?, now: Date, calendar: Calendar = .current) -> String? {
        guard let date = calendarDay(iso, calendar: calendar) else { return nil }
        let days = calendar.dateComponents([.day], from: date, to: calendar.startOfDay(for: now)).day ?? 0
        switch days {
        case ..<0: return monthDay(date, calendar)
        case 0: return "today"
        case 1: return "yesterday"
        case 2...13: return "\(days) days ago"
        default: return monthDay(date, calendar)
        }
    }

    /// "Nov 7" for an engine date, whatever today is. nil for nil or a date it can't read.
    static func monthDayText(_ iso: String?, calendar: Calendar = .current) -> String? {
        calendarDay(iso, calendar: calendar).map { monthDay($0, calendar) }
    }

    /// The calendar day an engine date names (its first ten characters), in `calendar`'s zone.
    /// nil for nil or a date it can't read.
    static func calendarDay(_ iso: String?, calendar: Calendar = .current) -> Date? {
        guard let iso, iso.count >= 10 else { return nil }
        let parts = iso.prefix(10).split(separator: "-", omittingEmptySubsequences: false)
        guard parts.count == 3, parts[0].count == 4, parts[1].count == 2, parts[2].count == 2,
              let year = Int(parts[0]), let month = Int(parts[1]), let day = Int(parts[2]),
              let date = calendar.date(from: DateComponents(year: year, month: month, day: day))
        else { return nil }
        // A day the calendar rolled over (2026-13-45) is unreadable, not a different day.
        let back = calendar.dateComponents([.year, .month, .day], from: date)
        guard back.year == year, back.month == month, back.day == day else { return nil }
        return date
    }

    private static func capitalized(_ text: String) -> String {
        text.prefix(1).uppercased() + text.dropFirst()
    }

    private static func monthDay(_ date: Date, _ calendar: Calendar) -> String {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.calendar = calendar
        f.timeZone = calendar.timeZone
        f.dateFormat = "MMM d"
        return f.string(from: date)
    }

    // MARK: - Private

    private static func needsYouReason(_ thread: LabThreadSummary) -> String? {
        if thread.status == "proposed" { return "Proposed" }
        // A thread can be closed from active or paused, and experiments vetoed in either, so a
        // close proposal or planned experiment waits on the owner in both. Closed and rejected never do.
        guard isOpenToOwner(thread.status) else { return nil }
        if thread.proposesClose { return "Scout proposes closing it" }
        let notYetDue = Set(thread.experiments.planned).subtracting(thread.experiments.due)
        return notYetDue.isEmpty ? nil : "Experiment planned"
    }

    private static func isOpenToOwner(_ status: String) -> Bool {
        status == "active" || status == "paused"
    }

    private static func group(for status: String) -> LabGroup {
        switch status {
        case "paused": .paused
        case "closed", "rejected": .closedAndRejected
        // An unknown status goes under Active, so a row is never dropped from the list.
        default: .active
        }
    }

    private static func row(_ thread: LabThreadSummary, reason: String?, seen: LabSeenStore,
                            proposedDay: String?, now: Date) -> LabRow {
        LabRow(
            id: thread.slug,
            title: thread.title,
            question: thread.question,
            progress: progress(thread.counts),
            lastRun: thread.lastRun,
            hasExperiment: !thread.experiments.planned.isEmpty || !thread.experiments.running.isEmpty,
            unseenReplies: unseen(thread, seen: seen),
            needsYouReason: reason,
            isBroken: thread.error != nil || thread.problems > 0,
            isPrivate: LabThreadModel.isPrivate(visibility: thread.visibility, path: thread.path),
            latestLine: latestText(thread.latest, now: now),
            proposalLine: thread.status == "proposed" ? proposalLine(thread.counts, proposedDay: proposedDay) : nil
        )
    }
}

// MARK: - Walkthrough

/// Which part of the Lab a walkthrough step's sketch draws.
nonisolated enum LabWalkthroughPart {
    case thread, proposals, page, comments, experiments
}

/// One step of the walkthrough. `body` may carry inline Markdown emphasis.
nonisolated struct LabWalkthroughStep: Equatable {
    let title: String
    let body: String
    let part: LabWalkthroughPart
}

/// The Lab tab's walkthrough: five steps in the right pane, opened from the header's
/// "How the Lab works" link and shown until a thread is chosen or it is closed.
nonisolated enum LabWalkthrough {
    /// The five steps, in the spec's order. Step 5 is worded from `lab list`'s
    /// `switches.experiments`; nil (an engine that doesn't report switches) reads as off.
    static func steps(experimentsOn: Bool?) -> [LabWalkthroughStep] {
        [
            LabWalkthroughStep(
                title: "What the Lab is",
                body: "Scout keeps a research thread for each question worth working on: the question, "
                    + "what it believes so far, its open questions and its evidence. It works on them "
                    + "in its research runs.",
                part: .thread),
            LabWalkthroughStep(
                title: "Scout proposes, you approve",
                body: "Research runs suggest new threads under *Needs you*. Nothing is researched until "
                    + "you approve it: Approve or Decline right on the card, and close a thread when it's done.",
                part: .proposals),
            LabWalkthroughStep(
                title: "Read a thread in a minute",
                body: "*What Scout believes now* comes first. *What changed* lists what finished and "
                    + "what's running, newest first.",
                part: .page),
            LabWalkthroughStep(
                title: "Steer with comments",
                body: "At the foot of a thread, comment on it, on one of its questions or on an experiment, "
                    + "or ask it a new question. Scout answers in its next research run, before other work. "
                    + "*Scout replied* marks a new reply.",
                part: .comments),
            LabWalkthroughStep(
                title: "Experiments",
                body: experimentsOn == true
                    ? "Experiments are on: Scout may run small scripts to test a question. "
                        + "A thread with one planned or running is marked *Experiment*."
                    : "Experiments are off, so Scout only reads and writes. A thread never runs "
                        + "an experiment until they are turned on.",
                part: .experiments),
        ]
    }

    /// Whether the right pane shows the panel: only once "How the Lab works" was clicked
    /// (`requested`), and only while no thread is chosen. It never shows on its own: with no
    /// thread chosen the pane shows findings (`LabFindingsPane`).
    static func showsPanel(selection: String?, requested: Bool) -> Bool {
        selection == nil && requested
    }

    /// "2 of 5" for the second of five steps.
    static func position(_ index: Int, of count: Int) -> String {
        "\(index + 1) of \(count)"
    }

    /// What VoiceOver reads for the panel: "Step 2 of 5 · Scout proposes, you approve".
    static func panelLabel(_ index: Int, of count: Int, title: String) -> String {
        "Step \(position(index, of: count)) · \(title)"
    }
}
