import Foundation

/// One save to the Scout folder, as `scoutctl kb delta --reader owner --json`
/// prints it: a list, newest first, of
/// `{sha, subject, author, paths: [{path, label}], diff, shallow_boundary, date}`.
/// `label` is the row `kb classify` prints (`KBPrivacyLabel`); `date` is the
/// save's time, ISO 8601 with its offset. The fields the page doesn't use
/// are ignored.
nonisolated struct KBDeltaCommit: Decodable, Equatable, Sendable {
    nonisolated struct Path: Decodable, Equatable, Sendable {
        let path: String
        let label: KBPrivacyLabel?
    }

    let sha: String
    let subject: String
    let paths: [Path]
    /// Missing from an engine older than the field; such a save can't be
    /// placed in time and is left out.
    let date: String?

    static func decodeList(_ data: Data) throws -> [KBDeltaCommit] {
        try JSONDecoder().decode([KBDeltaCommit].self, from: data)
    }
}

/// Who made a save, read from the words Scout's sessions put before the
/// colon in a save's description ("dreaming [21:04]: …").
nonisolated enum KBChangeSource: Hashable, Sendable {
    /// One of Scout's scheduled runs.
    case run(CommitFamily)
    /// A working session with the owner.
    case workSession
    /// A conversation with the owner.
    case session
    /// A change made in this app (a comment, a small fix).
    case app
    /// The owner took a save's changes back (`scoutctl kb undo`).
    case undo
    case other

    /// A description split into the words before its colon (without the
    /// bracketed time) and the sentence after it. Only lowercase words count
    /// as a session's name: "Merge branch: x" is all sentence.
    static func split(subject: String) -> (prefix: String?, sentence: String) {
        guard let colon = subject.range(of: ": ") else { return (nil, subject) }
        var head = String(subject[..<colon.lowerBound])
        if head.hasSuffix("]"), let open = head.range(of: " [", options: .backwards) {
            head = String(head[..<open.lowerBound])
        }
        let allowed = head.allSatisfy { ($0.isLetter && $0.isLowercase) || $0 == " " || $0 == "-" }
        guard !head.isEmpty, head.count <= 32, allowed, head.first?.isLetter == true else { return (nil, subject) }
        return (head, String(subject[colon.upperBound...]))
    }

    static func of(subject: String) -> KBChangeSource {
        if let family = CommitFamily.of(subject: subject) { return .run(family) }
        switch split(subject: subject).prefix {
        case "work": return .workSession
        case "scout": return .session
        case "app": return .app
        case "undo": return .undo
        default: return .other
        }
    }

    /// The words on screen.
    var label: String {
        switch self {
        case .run(let family): return family.displayName
        case .workSession: return "Work session"
        case .session: return "A session with you"
        case .app: return "You, in the app"
        case .undo: return "You"
        case .other: return "Scout"
        }
    }
}

/// One line of "New and changed": the saves one run or session made, close
/// together in time, with the notes they touched.
nonisolated struct KBChangeEntry: Identifiable, Equatable, Sendable {
    nonisolated struct Note: Identifiable, Equatable, Sendable {
        /// Relative to the Scout folder, as `KBNode.relativePath`.
        let path: String
        let isPrivate: Bool
        var id: String { path }
        var name: String { KBNode.displayName(forPath: path) }
    }

    /// The newest save's id.
    let id: String
    let source: KBChangeSource
    let newest: Date
    let oldest: Date
    /// The newest save's description, without the session's name.
    let sentence: String
    let saves: Int
    /// Notes about the owner's world, newest save first.
    let notes: [Note]
    /// Scout's own records (`KBTreeGrouping.isRecord`): logs, audits, queues.
    let records: [Note]
    /// Every save's id, newest first: what an undo names.
    var saveIDs: [String] = []
}

/// The rules behind "New and changed". Pure, so tests pin them.
nonisolated enum KBChanges {
    /// Saves by the same run or session this close together are one entry.
    static let sessionGap: TimeInterval = 90 * 60
    /// The entries shown before "Earlier".
    static let firstEntries = 5
    /// The notes an entry lists before "more".
    static let firstNotes = 6
    /// How far back the page looks when nothing says otherwise, and the
    /// furthest it ever looks.
    static let defaultWindowHours = 48
    static let maxWindowHours = 7 * 24

    static let knowledgeBasePrefix = "knowledge-base/"

    // MARK: - From saves to entries

    /// The saves grouped by who made them, newest entry first. Saves that
    /// touched nothing in the knowledge base are left out.
    static func entries(from commits: [KBDeltaCommit]) -> [KBChangeEntry] {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        var bySource: [KBChangeSource: [(date: Date, commit: KBDeltaCommit)]] = [:]
        for commit in commits {
            guard let raw = commit.date, let date = formatter.date(from: raw),
                  commit.paths.contains(where: { $0.path.hasPrefix(knowledgeBasePrefix) }) else { continue }
            bySource[KBChangeSource.of(subject: commit.subject), default: []].append((date, commit))
        }
        var out: [KBChangeEntry] = []
        for (source, dated) in bySource {
            var cluster: [(date: Date, commit: KBDeltaCommit)] = []
            for item in dated.sorted(by: { $0.date < $1.date }) {
                if let last = cluster.last, item.date.timeIntervalSince(last.date) > sessionGap {
                    out.append(entry(source, cluster))
                    cluster = []
                }
                cluster.append(item)
            }
            if !cluster.isEmpty { out.append(entry(source, cluster)) }
        }
        return out.sorted { $0.newest != $1.newest ? $0.newest > $1.newest : $0.id < $1.id }
    }

    /// `cluster` is oldest first and never empty.
    private static func entry(_ source: KBChangeSource,
                              _ cluster: [(date: Date, commit: KBDeltaCommit)]) -> KBChangeEntry {
        let newest = cluster[cluster.count - 1]
        var order: [String] = []
        var isPrivate: [String: Bool] = [:]
        for item in cluster.reversed() {
            for path in item.commit.paths where path.path.hasPrefix(knowledgeBasePrefix) {
                let locked = KBPrivacyBadge.badge(for: path.label) == .locked
                if let seen = isPrivate[path.path] {
                    isPrivate[path.path] = seen || locked
                } else {
                    order.append(path.path)
                    isPrivate[path.path] = locked
                }
            }
        }
        let all = order.map { KBChangeEntry.Note(path: $0, isPrivate: isPrivate[$0] ?? false) }
        return KBChangeEntry(
            id: newest.commit.sha, source: source, newest: newest.date, oldest: cluster[0].date,
            sentence: sentence(newest.commit.subject), saves: cluster.count,
            notes: all.filter { !KBTreeGrouping.isRecord($0.path) },
            records: all.filter { KBTreeGrouping.isRecord($0.path) },
            saveIDs: cluster.reversed().map(\.commit.sha))
    }

    /// A save's description as a sentence: the session's name off the
    /// front, markup out, a capital to start. A first word that isn't a
    /// plain word (a note's name, "the-demo") is left as written.
    static func sentence(_ subject: String) -> String {
        let text = PlainText.strippingInlineMarkdown(KBChangeSource.split(subject: subject).sentence)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let word = text.prefix { $0 != " " }
        guard let first = text.first, word.allSatisfy({ $0.isLetter && $0.isLowercase }) else { return text }
        return "\(first.uppercased())\(text.dropFirst())"
    }

    // MARK: - What the page lists

    /// Entries that only touched Scout's own records stay out until asked for.
    static func visible(_ entries: [KBChangeEntry], showingRecords: Bool) -> [KBChangeEntry] {
        showingRecords ? entries : entries.filter { !$0.notes.isEmpty }
    }

    /// The notes an entry lists: its own, then Scout's records when asked for.
    static func listed(_ entry: KBChangeEntry, showingRecords: Bool) -> [KBChangeEntry.Note] {
        showingRecords ? entry.notes + entry.records : entry.notes
    }

    /// Newer than the last look. Nothing is marked on a first look: marking
    /// everything says nothing.
    static func isNew(_ entry: KBChangeEntry, since lastLooked: Date?) -> Bool {
        guard let lastLooked else { return false }
        return entry.newest > lastLooked
    }

    static func noteCount(_ entries: [KBChangeEntry]) -> Int {
        Set(entries.flatMap { $0.notes.map(\.path) }).count
    }

    /// Whether the tree holds a file at `path` (a note since deleted, or a
    /// file the tree doesn't list, is named but can't be opened).
    static func holds(_ path: String, in nodes: [KBNode]) -> Bool {
        for node in nodes {
            if node.relativePath == path { return !node.isDirectory }
            if node.isDirectory, path.hasPrefix(node.relativePath + "/") { return holds(path, in: node.children) }
        }
        return false
    }

    // MARK: - How far back

    /// How many hours back to ask for: two days, or back to the last look
    /// when that is longer ago, never more than a week.
    static func windowHours(lastLooked: Date?, now: Date) -> Int {
        guard let lastLooked else { return defaultWindowHours }
        let since = Int((now.timeIntervalSince(lastLooked) / 3600).rounded(.up)) + 1
        return min(maxWindowHours, max(defaultWindowHours, since))
    }

    /// The engine's `--since`: a count of hours.
    static func sinceArgument(hours: Int) -> String { "\(hours)h" }

    // MARK: - Words

    /// "Today 9:06 AM", "Yesterday 10:04 PM", "Monday 8:15 AM", "Dec 3, 8:15 AM".
    static func moment(_ date: Date, now: Date, calendar: Calendar = .current,
                       locale: Locale = .current) -> String {
        "\(day(date, now: now, calendar: calendar, locale: locale)) \(time(date, calendar: calendar, locale: locale))"
    }

    /// When an entry's saves were made: one moment, or the span they cover.
    static func when(_ entry: KBChangeEntry, now: Date, calendar: Calendar = .current,
                     locale: Locale = .current) -> String {
        let end = moment(entry.newest, now: now, calendar: calendar, locale: locale)
        guard entry.newest.timeIntervalSince(entry.oldest) >= 5 * 60 else { return end }
        if calendar.isDate(entry.oldest, inSameDayAs: entry.newest) {
            let start = time(entry.oldest, calendar: calendar, locale: locale)
            let endTime = time(entry.newest, calendar: calendar, locale: locale)
            return "\(day(entry.newest, now: now, calendar: calendar, locale: locale)) \(start) to \(endTime)"
        }
        return "\(moment(entry.oldest, now: now, calendar: calendar, locale: locale)) to \(end)"
    }

    private static func time(_ date: Date, calendar: Calendar, locale: Locale) -> String {
        date.formatted(Date.FormatStyle(date: .omitted, time: .shortened, locale: locale,
                                        calendar: calendar, timeZone: calendar.timeZone))
    }

    private static func day(_ date: Date, now: Date, calendar: Calendar, locale: Locale) -> String {
        let today = calendar.startOfDay(for: now)
        let that = calendar.startOfDay(for: date)
        let days = calendar.dateComponents([.day], from: that, to: today).day ?? 0
        if days == 0 { return "Today" }
        if days == 1 { return "Yesterday" }
        var style = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
        style = (2...6).contains(days) ? style.weekday(.wide) : style.month(.abbreviated).day()
        return date.formatted(style) + ((2...6).contains(days) ? "" : ",")
    }

    /// The line under the heading.
    static func summary(entries: [KBChangeEntry], lastLooked: Date?, windowHours: Int, now: Date,
                        calendar: Calendar = .current, locale: Locale = .current) -> String {
        guard let lastLooked else {
            let days = max(1, windowHours / 24)
            let span = days == 1 ? "the last day" : "the last \(days) days"
            return "\(PlainText.count(noteCount(entries), "note")) changed in \(span)."
        }
        let looked = moment(lastLooked, now: now, calendar: calendar, locale: locale)
        let fresh = noteCount(entries.filter { isNew($0, since: lastLooked) })
        if fresh == 0 { return "Nothing new since you last looked (\(looked))." }
        return "\(PlainText.count(fresh, "note")) changed since you last looked (\(looked))."
    }

    /// What an empty list says.
    static func emptySentence(windowHours: Int, hiddenRecordEntries: Int) -> String {
        let days = max(1, windowHours / 24)
        let span = days == 1 ? "the last day" : "the last \(days) days"
        if hiddenRecordEntries > 0 {
            return "Scout changed only its own records in \(span), and none of your notes."
        }
        return "Scout hasn't changed any notes in \(span)."
    }
}
