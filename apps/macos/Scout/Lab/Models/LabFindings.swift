import Foundation

/// One thread's newest result, as the Lab shows it when no thread is chosen.
nonisolated struct LabFinding: Identifiable, Equatable, Sendable {
    let slug: String
    let threadTitle: String
    /// What the thread is trying to answer. Shown over the finding, so an answer such as
    /// "None do." is read with its question. Empty when the thread states none.
    var question: String = ""
    /// The result as the list carries it: its headline is one sentence, cut short by the engine.
    let latest: LabLatest

    var id: String { slug }

    /// Changes when the thread's newest result does: what the whole finding is read and kept
    /// under (`LabService.findingDetail`).
    var key: String {
        [slug, latest.kind, latest.id, latest.date ?? "", latest.headline].joined(separator: "#")
    }
}

/// The whole of a finding, read from its thread's page.
nonisolated struct LabFindingDetail: Equatable, Sendable {
    /// The finding in full. It may carry inline Markdown.
    let text: String
    /// What the result changed in its thread; nil when the page doesn't say.
    let changed: String?
}

/// What the Lab's right pane shows while no thread is chosen.
nonisolated enum LabFindingsFront: Equatable, Sendable {
    /// The list hasn't been read yet. The pane says nothing, so it never claims there are no
    /// findings before it knows.
    case waiting
    /// A read Lab with no finding in it: one sentence.
    case empty(String)
    /// The newest finding, shown whole, and the next few.
    case findings(newest: LabFinding, more: [LabFinding])
}

/// Pure logic behind the findings pane: which findings it shows, in what order, and their words.
nonisolated enum LabFindings {
    /// How many findings show under the newest one.
    static let moreShown = 3

    static let newestHeading = "Newest finding"
    static let moreHeading = "More findings"
    static let readThread = "Read the thread"
    static let changedLabel = "What it changed"
    static let questionLabel = "The question"
    static let foundLabel = "What Scout found"
    static let noneYet = "No findings yet: they show here after Scout's next research run."
    static let noneUntilApproved = "No findings yet: Scout starts researching once you approve a proposal."

    // MARK: - Picking

    /// Every thread's newest result that says something, the newest first. A result with no
    /// headline is left out: it has nothing to read. A result with no date, or one whose date
    /// can't be read, goes last; ties keep the engine's order.
    static func newestFirst(_ list: LabListDocument) -> [LabFinding] {
        LabListModel.newestResultFirst(list.threads).compactMap { thread in
            guard let latest = thread.latest,
                  !latest.headline.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return nil }
            return LabFinding(slug: thread.slug, threadTitle: thread.title,
                              question: thread.question.trimmingCharacters(in: .whitespacesAndNewlines),
                              latest: latest)
        }
    }

    /// The pane's content for `list`: nothing before the first read, one sentence for a Lab
    /// with no findings, else the newest finding and up to `moreShown` more.
    static func front(_ list: LabListDocument?) -> LabFindingsFront {
        guard let list else { return .waiting }
        let all = newestFirst(list)
        guard let newest = all.first else { return .empty(emptySentence(list)) }
        return .findings(newest: newest, more: Array(all.dropFirst().prefix(moreShown)))
    }

    /// The sentence for a Lab with no findings. When proposals are all that waits, it says
    /// what would start the research.
    static func emptySentence(_ list: LabListDocument) -> String {
        let researching = list.threads.contains { $0.status == "active" || $0.status == "paused" }
        let proposed = list.threads.contains { $0.status == "proposed" }
        return proposed && !researching ? noneUntilApproved : noneYet
    }

    /// What a result's date sorts by: `2026-11-21 01:11`, or `2026-11-21` for a day alone (which
    /// sorts before any time on that day). nil for nil or a date that can't be read.
    static func sortKey(_ date: String?) -> String? {
        guard let date, LabListModel.calendarDay(date) != nil else { return nil }
        return moment(date)
    }

    // MARK: - Words

    /// "Today" or "3 days ago" for the finding's day; "Undated" when it has none.
    static func dayText(_ finding: LabFinding, now: Date, calendar: Calendar = .current) -> String {
        let day = LabListModel.relativeDay(finding.latest.date, now: now, calendar: calendar) ?? LabThreadCopy.undated
        return day.prefix(1).uppercased() + day.dropFirst()
    }

    // MARK: - The whole finding

    /// The whole of `latest` as its thread's page has it. A research run's is the line it wrote
    /// under "Found", with its "Questions" line as what it changed; an answered question's is
    /// its answer; an experiment's is its note. nil when the page holds no more than the list
    /// does (a study's result is in its own note), so the pane keeps the list's sentence.
    static func detail(for latest: LabLatest, in doc: LabThreadDocument) -> LabFindingDetail? {
        switch latest.kind {
        case "run":
            let stamp = moment(latest.id)
            for entry in doc.timeline where moment(entry.stamp) == stamp {
                guard let found = bullet(entry, "Found") else { continue }
                return LabFindingDetail(text: found, changed: bullet(entry, "Questions"))
            }
            return nil
        case "question":
            guard let question = doc.answered.first(where: { $0.qid == latest.id }),
                  let answer = nonEmpty(question.note) else { return nil }
            return LabFindingDetail(text: answer, changed: "\(question.qid) is answered: \(question.text)")
        case "experiment":
            guard let experiment = doc.experiments.first(where: { $0.eid == latest.id }),
                  let note = nonEmpty(experiment.note) else { return nil }
            return LabFindingDetail(text: note, changed: nil)
        default:
            return nil
        }
    }

    /// A timeline entry's `**Label:** text` line, without the label; nil when it has none or
    /// the line is empty.
    static func bullet(_ entry: LabTimelineEntry, _ label: String) -> String? {
        let prefix = "**\(label):**"
        guard let line = entry.bullets.first(where: { $0.hasPrefix(prefix) }) else { return nil }
        return nonEmpty(String(line.dropFirst(prefix.count)))
    }

    /// An engine stamp to the minute, with the `T` form read as a space, so a run's id
    /// (`2026-11-21T01:11`) matches its timeline entry (`2026-11-21 01:11`).
    private static func moment(_ stamp: String) -> String {
        String(stamp.replacingOccurrences(of: "T", with: " ").prefix(16))
    }

    private static func nonEmpty(_ text: String?) -> String? {
        guard let trimmed = text?.trimmingCharacters(in: .whitespacesAndNewlines), !trimmed.isEmpty else { return nil }
        return trimmed
    }
}
