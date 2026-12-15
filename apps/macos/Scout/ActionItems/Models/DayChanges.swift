import Foundation

nonisolated enum DayChange: Equatable, Sendable { case new, changed }

nonisolated enum DayChanges {
    /// Only live, open, top-level priority rows receive badges. History anywhere in the previous day counts.
    static func compare(today: ActionItemsDocument, previous: ActionItemsDocument?) -> [String: DayChange] {
        guard let previous else { return [:] }
        var old: [String: (ActionTask, ActionSection.Kind)] = [:]
        for section in previous.sections {
            for task in section.tasks + section.collapsed.flatMap(\.tasks) {
                if let tag = task.shortPrefix, old[tag] == nil { old[tag] = (task, section.kind) }
            }
        }
        var changes: [String: DayChange] = [:]
        var seen = Set<String>()
        for section in today.sections {
            switch section.kind {
            case .urgent, .todo, .watching, .personal, .neutral: break
            case .focus, .done, .digest, .meetings: continue
            }
            for task in section.tasks where !task.done && task.indentLevel == 0 {
                guard let tag = task.shortPrefix, seen.insert(tag).inserted else { continue }
                guard let (before, kind) = old[tag] else {
                    changes[tag] = .new
                    continue
                }
                if kind != section.kind || kind == .done || before.done
                    || foldDates(before.subject + " " + before.body) != foldDates(task.subject + " " + task.body) {
                    changes[tag] = .changed
                }
            }
        }
        return changes
    }

    /// The newest daily action-items file before the displayed day, across both storage folders.
    static func previousFile(before day: Date, scoutDirectory: URL, timeZone: TimeZone) -> URL? {
        let stem = ActionItemsDay.stem(for: day, timeZone: timeZone)
        var newest: (String, URL)?
        for path in [VaultLayout.actionItemsDir, VaultLayout.actionItemsArchiveDir] {
            let directory = scoutDirectory.appendingPathComponent(path)
            let files = (try? FileManager.default.contentsOfDirectory(at: directory,
                includingPropertiesForKeys: [.isRegularFileKey])) ?? []
            for file in files {
                let name = file.lastPathComponent
                guard name.hasPrefix("action-items-"), name.hasSuffix(".md") else { continue }
                let candidate = String(name.dropFirst("action-items-".count).dropLast(3))
                guard candidate.count == 10, candidate < stem,
                      let date = ActionItemsDay.date(fromStem: candidate, timeZone: timeZone),
                      ActionItemsDay.stem(for: date, timeZone: timeZone) == candidate,
                      (try? file.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true else { continue }
                if newest == nil || candidate > newest!.0 { newest = (candidate, file) }
            }
        }
        return newest?.1
    }

    private static let dateToken = "\u{0}date\u{0}"
    private static let left = #"(?<![A-Za-z0-9])"#
    private static let right = #"(?![A-Za-z0-9])"#
    private static let month = #"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"# + right + #"\.?"#
    private static let ordinal = #"\d{1,2}(?:st|nd|rd|th)?"#
    private static let count = #"(?:\d+(?:\.\d+)?\+?|an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|a\s+few|several)"#
    private static let ageUnit = #"(?:(?:working|business)\s+)?(?:days?|weeks?|wks?|hours?|hrs?|minutes?|mins?|months?|mos?|years?|yrs?)"#
    // Same order and word boundaries as action_items/stale.py. Month and weekday names are case-sensitive.
    private static let datePatterns: [NSRegularExpression] = {
        let patterns = [
            left + #"\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?)?"# + right,
            "(?i)" + left + #"\d{1,2}(?::\d{2}(?::\d{2})?)?\s?[ap]m"# + right + "|" + left + #"\d{1,2}:\d{2}(?::\d{2})?"# + right,
            left + #"\d{1,2}/\d{1,2}(?:/\d{2,4})?"# + right,
            "(?:" + left + ordinal + #"\s+)?"# + left + month + #"(?:\s+"# + ordinal + right + #")?(?:,?\s+\d{4}"# + right + ")?",
            left + #"(?:Mon(?:day)?|Tue(?:s|sday)?|Wed(?:nesday)?|Thu(?:rs?|rsday)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)"# + right + #"\.?"#,
            "(?i)" + left + #"(?:today|tonight|tomorrow|yesterday)"# + right,
            "(?i)" + left + count + #"\s*(?:-\s*)?"# + ageUnit + right + "|" + left + #"\d+[dwh]"# + right,
            "(?i)" + left + #"(?:day|week)\s+\d+"# + right,
            left + #"T[-+]\d+"# + right,
        ]
        return patterns.map { try! NSRegularExpression(pattern: $0) }
    }()
    private static let dateRun = try! NSRegularExpression(pattern: dateToken + #"(?:[\s,]*"# + dateToken + ")+")
    private static let snooze = try! NSRegularExpression(pattern: #"snoozed-until:\s*\d{4}-\d{2}-\d{2}"#,
                                                        options: .caseInsensitive)

    /// Folds dates, times and ages, preserving a snooze date because re-snoozing is a decision.
    static func foldDates(_ text: String) -> String {
        let source = text as NSString
        var position = 0
        var result = ""
        for match in snooze.matches(in: text, range: NSRange(location: 0, length: source.length)) {
            result += fold(source.substring(with: NSRange(location: position, length: match.range.location - position)))
            result += source.substring(with: match.range)
            position = NSMaxRange(match.range)
        }
        return result + fold(source.substring(from: position))
    }

    private static func fold(_ text: String) -> String {
        var text = text
        for regex in datePatterns + [dateRun] {
            text = regex.stringByReplacingMatches(in: text, range: NSRange(text.startIndex..., in: text),
                                                   withTemplate: dateToken)
        }
        return text
    }

    /// A value cache transferred with the detached read. No file IO happens when the view reads it.
    struct PreviousCache: Sendable {
        var url: URL?
        var modified: Date?
        var document: ActionItemsDocument?
    }

    /// Blocking. An earlier displayed day returns before listing either folder.
    static func load(today: ActionItemsDocument, day: Date, scoutDirectory: URL,
                     timeZone: TimeZone) -> [String: DayChange] {
        load(today: today, day: day, scoutDirectory: scoutDirectory, timeZone: timeZone, now: Date())
    }

    static func load(today: ActionItemsDocument, day: Date, scoutDirectory: URL,
                     timeZone: TimeZone, now: Date) -> [String: DayChange] {
        var cache = PreviousCache()
        return load(today: today, day: day, scoutDirectory: scoutDirectory, timeZone: timeZone,
                    now: now, cache: &cache)
    }

    static func load(today: ActionItemsDocument, day: Date, scoutDirectory: URL,
                     timeZone: TimeZone, now: Date, cache: inout PreviousCache) -> [String: DayChange] {
        guard ActionItemsDay.stem(for: day, timeZone: timeZone) == ActionItemsDay.stem(for: now, timeZone: timeZone),
              let url = previousFile(before: day, scoutDirectory: scoutDirectory, timeZone: timeZone) else { return [:] }
        let modified = try? url.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate
        if cache.url != url || cache.modified != modified || modified == nil {
            cache = PreviousCache(url: url, modified: modified)
            if let data = try? Data(contentsOf: url), let text = String(data: data, encoding: .utf8) {
                cache.document = try? ActionItemsParser.parse(text: text, sourceURL: url, sourceBytes: data.count)
            }
        }
        return compare(today: today, previous: cache.document)
    }
}
