import Foundation

// The thread page's reading order and the pure rules behind it: "What Scout believes now"
// drawn as paragraphs and lists, "What changed" (results and timeline merged, newest first,
// each once), the one-line history at the foot, and sources by a readable name.

/// One entry under "What changed": a finished result, or a timeline entry no result
/// already covers.
nonisolated struct LabChangeLine: Equatable, Sendable {
    /// The engine's date or stamp (`2026-11-21`, `2026-11-21 01:11`, `2026-11-21T01:11`).
    let date: String?
    /// What happened, in words ("Study T3: …", "Research run: …").
    let label: String
    /// What it found; nil when the entry says nothing more than its label.
    let headline: String?
    /// A study's pre-registered outcome (PASS, FAIL, KILL, MIXED).
    let verdict: String?
    /// The note it opens in the Knowledge Base, when it has one.
    let ref: String?
    /// Its other notes: `ref` is left out, since the label already links it.
    var refs: [LabNoteRef] = []
}

/// A piece of "What Scout believes now": a paragraph, or one item of a list. Research runs
/// write the belief as Markdown, often as a bullet list, which `InlineMarkdownText` alone
/// would show as lines starting with a hyphen.
nonisolated enum LabTextBlock: Equatable, Sendable {
    case paragraph(String)
    case bullet(String)
    /// A numbered item: its marker ("1.") and its text.
    case numbered(String, String)
}

nonisolated extension LabThreadModel {
    // MARK: - What Scout believes now

    static let believesNow = "What Scout believes now"

    /// `text` split into paragraphs and list items. A blank line ends a paragraph; lines of
    /// one paragraph are joined with a space; an indented line under a list item continues it.
    static func blocks(_ text: String) -> [LabTextBlock] {
        var blocks: [LabTextBlock] = []
        var paragraph: [String] = []

        func flush() {
            if !paragraph.isEmpty { blocks.append(.paragraph(paragraph.joined(separator: " "))) }
            paragraph = []
        }

        for raw in text.components(separatedBy: .newlines) {
            let line = raw.trimmingCharacters(in: .whitespaces)
            if line.isEmpty {
                flush()
                continue
            }
            if let item = bulletText(line) {
                flush()
                blocks.append(.bullet(item))
                continue
            }
            if let numbered = numberedText(line) {
                flush()
                blocks.append(.numbered(numbered.marker, numbered.text))
                continue
            }
            let indented = raw.first == " " || raw.first == "\t"
            if indented, paragraph.isEmpty, let last = blocks.last {
                switch last {
                case .bullet(let t):
                    blocks[blocks.count - 1] = .bullet(t + " " + line)
                    continue
                case .numbered(let m, let t):
                    blocks[blocks.count - 1] = .numbered(m, t + " " + line)
                    continue
                case .paragraph:
                    break
                }
            }
            paragraph.append(line)
        }
        flush()
        return blocks
    }

    /// "- item", "* item" or "+ item" → "item".
    private static func bulletText(_ line: String) -> String? {
        for mark in ["- ", "* ", "+ "] where line.hasPrefix(mark) {
            let rest = line.dropFirst(mark.count).trimmingCharacters(in: .whitespaces)
            return rest.isEmpty ? nil : rest
        }
        return nil
    }

    /// "1. item" or "1) item" → ("1.", "item").
    private static func numberedText(_ line: String) -> (marker: String, text: String)? {
        let digits = line.prefix { $0.isNumber }
        guard !digits.isEmpty, digits.count <= 3 else { return nil }
        let rest = line.dropFirst(digits.count)
        guard let mark = rest.first, mark == "." || mark == ")",
              rest.dropFirst().first == " " else { return nil }
        let item = rest.dropFirst(2).trimmingCharacters(in: .whitespaces)
        return item.isEmpty ? nil : ("\(digits).", item)
    }

    // MARK: - What changed

    static let whatChangedTitle = "What changed"

    /// The thread's results and its timeline as one list, newest first. A research run's
    /// timeline entry is left out when the results already hold that run (the engine builds
    /// a run's result from the same entry), and approvals and status changes go to the
    /// history line instead (`historyLine`). An exact repeat shows once. Undated entries go
    /// last; ties keep the results first, each in the engine's order.
    static func whatChanged(_ doc: LabThreadDocument) -> [LabChangeLine] {
        let runs = Set(doc.feed.filter { $0.kind == "run" }.map { moment($0.id) })
        let results = doc.feed.map(changeLine)
        let entries = doc.timeline
            .filter { !isHistory($0) && !runs.contains(moment($0.stamp)) }
            .map(changeLine)
        var seen: [LabChangeLine] = []
        for line in results + entries where !seen.contains(line) { seen.append(line) }
        return newestFirst(seen, by: \.date)
    }

    static func changeLine(_ item: LabFeedItem) -> LabChangeLine {
        let headline = item.headline.trimmingCharacters(in: .whitespacesAndNewlines)
        return LabChangeLine(date: item.date, label: feedLabel(item), headline: headline.isEmpty ? nil : headline,
                             verdict: item.verdict, ref: item.ref,
                             refs: (item.refs ?? []).filter { $0.path != item.ref })
    }

    /// A timeline entry in words. A research run's says what it did, then what it found.
    static func changeLine(_ entry: LabTimelineEntry) -> LabChangeLine {
        if entry.tag.lowercased() == "research run" {
            let did = LabFindings.bullet(entry, "Did") ?? entryText(entry)
            let found = LabFindings.bullet(entry, "Found")
            return LabChangeLine(date: entry.stamp, label: did.map { "Research run: \($0)" } ?? "Research run",
                                 headline: found, verdict: nil, ref: nil)
        }
        let tag = capitalized(entry.tag)
        return LabChangeLine(date: entry.stamp, label: entryText(entry).map { "\(tag): \($0)" } ?? tag,
                             headline: nil, verdict: nil, ref: nil)
    }

    /// An entry's first line with its `**Did:**`-style label taken out; nil when it has none.
    static func entryText(_ entry: LabTimelineEntry) -> String? {
        guard let first = entry.bullets.first else { return nil }
        let text = first
            .replacingOccurrences(of: #"\*\*[^*]+:\*\*\s*"#, with: "", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        return text.isEmpty ? nil : text
    }

    // MARK: - History

    /// Approvals and status changes: the owner's own entries and the proposal itself.
    static func isHistory(_ entry: LabTimelineEntry) -> Bool {
        let tag = entry.tag.lowercased()
        return tag == "owner" || tag == "proposal"
    }

    /// "History: proposed Nov 20 · approved the thread Nov 20", oldest first; nil when the
    /// thread has none.
    static func historyLine(_ doc: LabThreadDocument, calendar: Calendar = .current) -> String? {
        let entries = timelineNewestFirst(doc).reversed().filter(isHistory)
        guard !entries.isEmpty else { return nil }
        let parts = entries.map { entry -> String in
            let what: String
            if entry.tag.lowercased() == "proposal" {
                what = "proposed"
            } else if let text = entryText(entry) {
                var t = text.hasSuffix(".") ? String(text.dropLast()) : text
                t = t.prefix(1).lowercased() + t.dropFirst()
                what = t
            } else {
                what = entry.tag.lowercased()
            }
            guard let day = LabListModel.monthDayText(entry.stamp, calendar: calendar) else { return what }
            return "\(what) \(day)"
        }
        return "History: " + parts.joined(separator: " · ")
    }

    // MARK: - Sources

    static let sourcesTitle = "Sources"
    /// Sources show this many at a time.
    static let sourcesPage = 5

    /// The thread's sources, latest `asOf` first and undated ones last; ties keep the page's order.
    static func sourcesNewestFirst(_ doc: LabThreadDocument) -> [LabEvidence] {
        newestFirst(doc.evidence, by: \.asOf)
    }

    /// "Sources (6)".
    static func sourcesHeading(_ count: Int) -> String { "\(sourcesTitle) (\(count))" }

    /// How many sources show after `pages` presses of "Show more", never more than there are.
    static func sourcesShown(total: Int, pages: Int) -> Int {
        min(total, sourcesPage * max(pages, 1))
    }

    /// "Show 5 more" or "Show the last 2".
    static func moreSourcesLabel(total: Int, shown: Int) -> String? {
        let left = total - shown
        guard left > 0 else { return nil }
        return left > sourcesPage ? "Show \(sourcesPage) more" : "Show the last \(left)"
    }

    /// A readable name for a source note, from its file name until the engine sends titles:
    /// a link's own label when it has one, else the file name with its folder, `.md` and a
    /// leading date taken off and its hyphens read as spaces. "probe-monitors-under-model-updates"
    /// reads "Probe monitors under model updates".
    static func sourceName(_ target: String) -> String {
        let trimmed = target.trimmingCharacters(in: .whitespaces)
        if let bar = trimmed.firstIndex(of: "|") {
            let label = trimmed[trimmed.index(after: bar)...].trimmingCharacters(in: .whitespaces)
            if !label.isEmpty { return label }
        }
        let stem = noteName(String(trimmed.split(separator: "|").first ?? Substring(trimmed)))
        var words = stem
        if words.count > 11, LabListModel.calendarDay(String(words.prefix(10))) != nil,
           words.dropFirst(10).first == "-" {
            words = String(words.dropFirst(11))
        }
        words = words.replacingOccurrences(of: "-", with: " ").replacingOccurrences(of: "_", with: " ")
        words = words.split(separator: " ").joined(separator: " ")
        return words.isEmpty ? trimmed : capitalized(words)
    }

    // MARK: - Ordering helpers

    /// An engine stamp to the minute, with the `T` form read as a space, so a run's id
    /// (`2026-11-21T01:11`) matches its timeline entry (`2026-11-21 01:11`).
    static func moment(_ stamp: String) -> String {
        String(stamp.replacingOccurrences(of: "T", with: " ").prefix(16))
    }

    /// `items` by their engine date, newest first; ones with no readable date go last, and
    /// ties stay as given.
    private static func newestFirst<T>(_ items: [T], by date: (T) -> String?) -> [T] {
        items.enumerated()
            .map { (key: sortKey(date($0.element)), offset: $0.offset, item: $0.element) }
            .sorted { a, b in
                switch (a.key, b.key) {
                case let (x?, y?) where x != y: return x > y
                case (.some, nil): return true
                case (nil, .some): return false
                default: return a.offset < b.offset
                }
            }
            .map(\.item)
    }

    /// What an entry's date sorts by; nil for none, or one that can't be read.
    private static func sortKey(_ date: String?) -> String? {
        guard let date, LabListModel.calendarDay(date) != nil else { return nil }
        return moment(date)
    }
}

// MARK: - Reopening a thread

/// The thread page's memory: a thread read once shows at once when it is reopened, and the
/// read that follows replaces it only with something newer.
nonisolated enum LabThreadRefresh {
    /// What the page shows when it opens: the kept copy, else the spinner.
    static func openingPhase(cached: LabThreadDocument?) -> LabThreadPhase {
        cached.map { .loaded($0) } ?? .loading
    }

    /// What the page shows once a read comes back, and the note to show over a kept copy
    /// the read couldn't refresh. A failed read over a page already on screen keeps the page
    /// (it is the last good copy) and says so; a thread that is gone is gone.
    static func settle(current: LabThreadPhase, read: LabThreadPhase) -> (phase: LabThreadPhase, staleNote: String?) {
        if case .failed(let message) = read, case .loaded = current {
            return (current, message)
        }
        return (read, nil)
    }

    /// Opening a page re-reads the list only for a running experiment's elapsed time and
    /// Stop, which live outside the vault and fire no file event.
    static func needsListRefresh(_ phase: LabThreadPhase, summary: LabThreadSummary?) -> Bool {
        guard case .loaded(let doc) = phase else { return false }
        if doc.experiments.contains(where: { $0.status == "running" }) { return true }
        return summary.map { !$0.experiments.running.isEmpty } ?? false
    }
}
