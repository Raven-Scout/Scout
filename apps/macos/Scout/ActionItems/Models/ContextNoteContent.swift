import Foundation

/// A lenient reader of context notes. Only explicit Carried detail is folded; no history is discarded.
nonisolated struct ContextNoteContent: Equatable, Sendable {
    struct KeyFact: Equatable, Sendable { let label: String; let value: String }
    struct Entry: Equatable, Sendable {
        let date: Date
        let time: String?
        let run: String?
        let text: String
        let sourceOrder: Int
    }
    let keyFacts: [KeyFact]
    let timeline: [Entry]
    let prose: String
    let carried: [String]

    /// Sorting has already chosen the single latest entry, including tied dates and times.
    var latest: Entry? { timeline.first }

    private enum Section { case background, facts, timeline, carried }
    private static let month = #"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"#
    private static let weekday = #"(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?"#
    private static let datePattern = #"\d{4}-\d{2}-\d{2}|"# + weekday + month
        + #"\.?\s+\d{1,2}(?:st|nd|rd|th)?(?!\d)(?:,?\s+\d{4})?|"# + weekday
        + #"\d{1,2}(?:st|nd|rd|th)?\s+"# + month + #"\b\.?(?:,?\s+\d{4})?"#
    private static let leadingDate = try! NSRegularExpression(
        pattern: #"^(?:\*\*)?("# + datePattern + #")(?:\*\*)?(?![\w-])"#, options: .caseInsensitive)
    private static let heading = try! NSRegularExpression(pattern: #"^#{1,6}\s+(.+?)\s*#*\s*$"#)
    private static let bullet = try! NSRegularExpression(pattern: #"^[-*+]\s+(.+)$"#)
    private static let fact = try! NSRegularExpression(pattern: #"^[-*+]\s+\*\*([^:*]+):\*\*\s*(.+)$"#)
    private static let metadata = try! NSRegularExpression(
        pattern: #"^\s*(?:(\d{1,2}:[\dxX]{2}(?:\s+[A-Z]{2,5})?)\s*)?(?:\(([^)]+)\)\s*)?(?::|\u2014|-)?\s*"#)

    private static func match(_ regex: NSRegularExpression, _ text: String) -> [String?]? {
        guard let m = regex.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)) else { return nil }
        return (0..<m.numberOfRanges).map { Range(m.range(at: $0), in: text).map { String(text[$0]) } }
    }

    private static func datePrefix(_ text: String, near: Date, calendar: Calendar) -> (Date?, String)? {
        guard let groups = match(leadingDate, text), let prefix = groups[0], let literal = groups[1] else { return nil }
        // Reuse the engine-compatible date grammar and strict calendar validation from the due-date reader.
        return (DueDate.parse("due " + literal, near: near, calendar: calendar), String(text.dropFirst(prefix.count)))
    }

    private static func entry(_ rest: String, date: Date, order: Int) -> Entry {
        let groups = match(metadata, rest)
        let prefix = groups?[0] ?? ""
        return Entry(date: date, time: groups?[1], run: groups?[2],
                     text: String(rest.dropFirst(prefix.count)).trimmingCharacters(in: .whitespacesAndNewlines),
                     sourceOrder: order)
    }

    static func parse(_ body: String, near: Date, calendar: Calendar) -> ContextNoteContent {
        var facts: [KeyFact] = []
        var entries: [Entry] = []
        var prose: [String] = []
        var carried: [String] = []
        var section = Section.background
        var inheritedDate: Date?
        var paragraphEntry: Int?
        var fence: String?

        func appendText(_ text: String, to index: Int) {
            let old = entries[index]
            entries[index] = Entry(date: old.date, time: old.time, run: old.run,
                                   text: old.text + "\n" + text, sourceOrder: old.sourceOrder)
        }
        func add(_ rest: String, date: Date) {
            let next = entry(rest, date: date, order: entries.count)
            guard !next.text.isEmpty else { paragraphEntry = nil; return }
            entries.append(next)
            paragraphEntry = entries.count - 1
        }
        for line in body.replacingOccurrences(of: "\r\n", with: "\n").components(separatedBy: "\n") {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if let active = fence {
                prose.append(line)
                if trimmed.hasPrefix(active) { fence = nil }
                continue
            }
            if trimmed.hasPrefix("```") || trimmed.hasPrefix("~~~") {
                fence = String(trimmed.prefix(3))
                paragraphEntry = nil
                prose.append(line)
                continue
            }
            if let groups = match(heading, line), let title = groups[1] {
                inheritedDate = nil
                paragraphEntry = nil
                switch title.lowercased() {
                case "key facts": section = .facts
                case "timeline": section = .timeline
                case "carried detail": section = .carried
                default:
                    section = .background
                    if let (date, rest) = datePrefix(title, near: near, calendar: calendar), let date {
                        inheritedDate = date
                        add(rest, date: date)
                    } else { prose.append(line) }
                }
                continue
            }
            if trimmed.isEmpty {
                if inheritedDate != nil, let index = paragraphEntry { appendText("", to: index) }
                else { prose.append(line) }
                continue
            }
            let topBullet = match(bullet, line)?[1]
            if section == .facts, let groups = match(fact, line), let label = groups[1], let value = groups[2] {
                facts.append(KeyFact(label: label.trimmingCharacters(in: .whitespaces), value: value))
                continue
            }
            if section == .carried {
                if let passage = topBullet { carried.append(passage) }
                else if line.first?.isWhitespace == true, !carried.isEmpty {
                    carried[carried.count - 1] += "\n" + trimmed
                } else { prose.append(line) }
                continue
            }
            if section == .facts { prose.append(line); continue }
            // A nested bullet outside a dated heading is background, even when it begins with a date.
            if line.first?.isWhitespace != true || inheritedDate != nil {
                let rest = topBullet ?? trimmed
                if let (date, remaining) = datePrefix(rest, near: near, calendar: calendar) {
                    if let date { add(remaining, date: date) }
                    else { paragraphEntry = nil; prose.append(line) }
                    continue
                }
                if let date = inheritedDate {
                    let meta = match(metadata, rest)
                    let hasMetadata = meta?[1] != nil || meta?[2] != nil
                    if topBullet != nil || hasMetadata || paragraphEntry == nil { add(rest, date: date) }
                    else if let index = paragraphEntry { appendText(line, to: index) }
                    continue
                }
            }
            paragraphEntry = nil
            prose.append(line)
        }
        entries = entries.map {
            Entry(date: $0.date, time: $0.time, run: $0.run,
                  text: $0.text.trimmingCharacters(in: .whitespacesAndNewlines), sourceOrder: $0.sourceOrder)
        }
        // Unknown and masked times keep their source slots within a day. Sort only the known-time slots,
        // avoiding a non-transitive comparator that compares some pairs by time and others by source order.
        let days = Set(entries.map(\.date)).sorted(by: >)
        let ordered = days.flatMap { day -> [Entry] in
            var group = entries.filter { $0.date == day }
            let slots = group.indices.filter { minutes(group[$0].time) != nil }
            let known = slots.map { group[$0] }.sorted {
                let left = minutes($0.time)!, right = minutes($1.time)!
                return left == right ? $0.sourceOrder < $1.sourceOrder : left > right
            }
            for (slot, value) in zip(slots, known) { group[slot] = value }
            return group
        }
        // Trim empty boundary lines without stripping Markdown indentation from the first passage.
        let isBlank: (String) -> Bool = { $0.trimmingCharacters(in: .whitespaces).isEmpty }
        let background = prose.drop(while: isBlank).reversed().drop(while: isBlank).reversed()
            .joined(separator: "\n")
        return ContextNoteContent(keyFacts: facts, timeline: ordered, prose: background, carried: carried)
    }

    private static func minutes(_ time: String?) -> Int? {
        guard let clock = time?.split(separator: " ").first else { return nil }
        let parts = clock.split(separator: ":")
        guard parts.count == 2, let hour = Int(parts[0]), let minute = Int(parts[1]),
              (0...23).contains(hour), (0...59).contains(minute) else { return nil }
        return hour * 60 + minute
    }
}
