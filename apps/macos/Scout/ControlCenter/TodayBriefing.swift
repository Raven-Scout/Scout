import Foundation

/// What the Control Center page takes from today's action items: the latest run's
/// headline paragraph, the ranked focus lines, and whether the list is
/// yesterday's carried forward that no run has rewritten yet. Read from the
/// document the Action Items page parses (`ActionItemsDocument`): nothing is
/// parsed here.
struct TodayBriefing: Equatable {
    enum Availability: Equatable {
        /// Today's file hasn't been read yet: no claim either way.
        case loading
        /// There is no file for today yet.
        case missing
        /// The file is there and couldn't be read.
        case failed
        case loaded
    }

    struct FocusLine: Equatable, Identifiable {
        /// The line's own number in the list; nil for a list written without numbers.
        let number: Int?
        /// The line as written (inline markdown).
        let text: String
        let id: Int
    }

    let availability: Availability
    /// The body of the latest run's headline paragraph (inline markdown); nil
    /// when the file has none, or when the list is carried forward and the
    /// paragraph describes an earlier day.
    let headline: String?
    /// The first `maxFocus` focus lines.
    let focus: [FocusLine]
    /// How many focus lines the file has in all.
    let focusTotal: Int
    /// Set when the list was copied from an earlier day and no run has
    /// rewritten it: "carried over from yesterday, not yet updated by a run".
    let carriedNote: String?

    static let maxFocus = 5
    static let loadingText = "Reading today's action items…"
    static let missingText = "Today's list hasn't been written yet. The next briefing writes it."
    static let failedText = "Scout couldn't read today's action items. The Daily Briefing page says why."
    static let noFocusText = "Today's list has no focus lines."

    static let loading = TodayBriefing(availability: .loading, headline: nil, focus: [], focusTotal: 0, carriedNote: nil)

    /// - Parameter today: the start of today, as `ActionItemsDay.today()`
    ///   gives it. A document for another day (the service last showed that
    ///   one) counts as not read yet.
    static func compose(_ state: ActionItemsDocumentService.State, today: Date, timeZone: TimeZone = .current,
                        locale: Locale = .current) -> TodayBriefing {
        func empty(_ availability: Availability) -> TodayBriefing {
            TodayBriefing(availability: availability, headline: nil, focus: [], focusTotal: 0, carriedNote: nil)
        }
        let todayStem = ActionItemsDay.stem(for: today, timeZone: timeZone)
        switch state {
        case .idle, .loading:
            return .loading
        case .missing(let date, _):
            return ActionItemsDay.stem(for: date, timeZone: timeZone) == todayStem ? empty(.missing) : .loading
        case .failed:
            return empty(.failed)
        case .loaded(let document):
            guard ActionItemsDay.stem(for: document.date, timeZone: timeZone) == todayStem else { return .loading }
            return compose(document, today: today, timeZone: timeZone, locale: locale)
        }
    }

    static func compose(_ document: ActionItemsDocument, today: Date, timeZone: TimeZone = .current,
                        locale: Locale = .current) -> TodayBriefing {
        let carried = carriedFrom(document.preamble, timeZone: timeZone)
        let lines = focusLines(document)
        return TodayBriefing(
            availability: .loaded,
            headline: carried == nil ? headline(document.preamble) : nil,
            focus: Array(lines.prefix(maxFocus)),
            focusTotal: lines.count,
            carriedNote: carried.map { carriedNote(from: $0.date, today: today, timeZone: timeZone, locale: locale) })
    }

    // MARK: - Pieces

    /// The ranked lines of the Focus section. The section also holds prose
    /// around its numbered list; when any line is numbered only those count.
    static func focusLines(_ document: ActionItemsDocument) -> [FocusLine] {
        guard let section = document.sections.first(where: { $0.kind == .focus }) else { return [] }
        let split = section.bullets.map { ActionItemsParser.focusOrdinal($0) }
        let ranked = split.filter { $0.number != nil }
        return (ranked.isEmpty ? split : ranked).enumerated().map { index, line in
            FocusLine(number: line.number, text: line.text, id: index)
        }
    }

    /// The paragraph the briefing opens with ("This run's headline"), without
    /// its label. The last one wins when a later run added its own.
    static func headline(_ preamble: [String]) -> String? {
        guard let raw = preamble.last(where: { isHeadline($0) }) else { return nil }
        let split = PreambleSplit.split(raw)
        let separators = CharacterSet(charactersIn: ":—–-").union(.whitespaces)
        // The label can share its bold span with the first words of the text.
        var lead = String(split.headline.dropFirst(label.count)).trimmingCharacters(in: separators)
        // "(the 11:00 run)" after the label says which run, and isn't the text.
        if lead.hasPrefix("("), let close = lead.firstIndex(of: ")") {
            lead = String(lead[lead.index(after: close)...]).trimmingCharacters(in: separators)
        }
        let body = split.body.trimmingCharacters(in: separators)
        let text = [lead, body].filter { !$0.isEmpty }.joined(separator: " ")
        return text.isEmpty ? nil : text
    }

    private static let label = "this run's headline"

    private static func isHeadline(_ raw: String) -> Bool {
        let head = PreambleSplit.split(raw).headline.lowercased()
        return head.hasPrefix("this run's headline") || head.hasPrefix("this run’s headline")
    }

    /// The engine's note on a list it copied forward before any run rewrote
    /// it, and the day it copied from (nil when the note doesn't name one).
    static func carriedFrom(_ preamble: [String], timeZone: TimeZone = .current) -> (date: Date?, raw: String)? {
        guard let raw = preamble.first(where: {
            PreambleSplit.split($0).headline.lowercased().hasPrefix("mechanical carry-forward")
        }) else { return nil }
        let range = NSRange(raw.startIndex..., in: raw)
        guard let match = carriedRe.firstMatch(in: raw, range: range),
              let stem = Range(match.range(at: 1), in: raw) else { return (nil, raw) }
        return (ActionItemsDay.date(fromStem: String(raw[stem]), timeZone: timeZone), raw)
    }

    private static let carriedRe = try! NSRegularExpression(pattern: #"action-items-(\d{4}-\d{2}-\d{2})"#)

    /// "carried over from yesterday, not yet updated by a run", or the day by name.
    static func carriedNote(from date: Date?, today: Date, timeZone: TimeZone = .current,
                            locale: Locale = .current) -> String {
        let tail = ", not yet updated by a run"
        guard let date else { return "carried over from an earlier day" + tail }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: date),
                                           to: calendar.startOfDay(for: today)).day ?? 0
        if days == 1 { return "carried over from yesterday" + tail }
        let style = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: timeZone)
        return "carried over from \(date.formatted(style.weekday(.wide).month(.abbreviated).day()))" + tail
    }
}
