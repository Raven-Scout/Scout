import Foundation

/// What the Questions page lists and the words on its rows, worked out from a `QuestionsDocument` without
/// drawing anything (design D8). The page, the question page and the Daily Briefing's block read their
/// labels here, so the tests pin them in one place.
nonisolated enum QuestionsListModel {

    // MARK: - Page copy

    static let title = "Questions"
    static let subtitle = "What Scout could not decide without you. Answer here; the next run reads it."
    static let emptyOpen = "Nothing open. Scout will ask here when it needs you."
    static let engineTooOld = "Questions need a newer Scout engine. Update Scout to see what Scout is asking."
    static let engineUnavailable = "Questions appear once the Scout engine is ready."
    /// The engine's stderr line starts "Error: "; the banner already says it couldn't read.
    static func failed(_ m: String) -> String {
        let prefix = "Error: "
        return "Couldn't read the questions: \(m.hasPrefix(prefix) ? String(m.dropFirst(prefix.count)) : m)"
    }

    /// The quiet line over the list when a run wrote markers the engine could not parse (too long, no `?`,
    /// a reason outside the list): their questions are in no section, so the owner is told something is
    /// pending. nil when every marker reads.
    static func malformedLine(_ count: Int) -> String? {
        guard count > 0 else { return nil }
        return "\(PlainText.count(count, "question")) Scout wrote could not be read; the next run fixes \(count == 1 ? "it" : "them")."
    }

    static let malformedID = "questions-malformed"

    /// The text an answer sends: trimmed, or nil while there is nothing to send.
    static func sendable(_ text: String) -> String? {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    /// An open row's quick actions, in the order of the question page's buttons. Each but Answer is one
    /// write, sent at once.
    nonisolated enum QuickAction: String, CaseIterable, Sendable {
        case answer, snooze, decide, dismiss

        var title: String {
            switch self {
            case .answer: "Answer"
            case .snooze: "Ask me tomorrow"
            case .decide: "Let Scout decide"
            case .dismiss: "Don't ask again"
            }
        }

        var systemImage: String {
            switch self {
            case .answer: "arrowshape.turn.up.left"
            case .snooze: "moon.zzz"
            // Not `sparkles`: on an action item that starts an agent session.
            case .decide: "wand.and.stars"
            case .dismiss: "bell.slash"
            }
        }

        /// The tooltip, the question page's own sentence for the same button.
        var help: String {
            switch self {
            case .answer: "Write an answer here"
            case .snooze: "Hide this question until tomorrow"
            case .decide: "The next run picks the most likely answer and notes that it guessed"
            case .dismiss: "Scout drops this question and does not ask it again"
            }
        }

        /// The write the button sends; nil for Answer, which opens the answer bar.
        func op(for id: String) -> QuestionOp? {
            switch self {
            case .answer: nil
            case .snooze: .snooze(id: id)
            case .decide: .decide(id: id)
            case .dismiss: .dismiss(id: id)
            }
        }

        /// The button's accessibility identifier on the row of question `id`.
        func identifier(_ id: String) -> String { "question-\(rawValue)-\(id)" }
    }

    /// The line under the answer bar's field when a send failed (the comment bar's wording).
    static func failureLine(_ problem: WriteProblem) -> String { "\(problem.title). \(problem.message)" }
    /// A send asked for while another write on the question still runs.
    static let stillWriting = "Another change to this question is still being saved. Try again in a moment."
    static let askNow = "Ask now"
    static let undo = "Undo"

    /// The kind filter: nil is All.
    static let kindOptions: [(label: String, value: String?)] = [
        (label: "All", value: nil),
        (label: "Knowledge gaps", value: "gap"),
        (label: "Decisions", value: "decision"),
    ]

    // MARK: - Sections

    nonisolated enum SectionKind: String, Sendable { case open, snoozed, waiting }

    nonisolated struct Group: Equatable, Sendable, Identifiable {
        /// "Knowledge gap", "From the digest"; nil for a section that isn't grouped.
        let title: String?
        let questions: [Question]
        var id: String { title ?? "all" }
    }

    nonisolated struct Section: Equatable, Sendable, Identifiable {
        let kind: SectionKind
        let title: String
        let groups: [Group]
        /// Shown in place of the groups when the section has nothing in it (Open only).
        let emptyLine: String?
        var id: SectionKind { kind }
        var count: Int { groups.reduce(0) { $0 + $1.questions.count } }
    }

    /// Open, grouped by kind in the document's `kinds` order (a digest question under "From the digest",
    /// a kind the table doesn't know after the rest); then Snoozed; then the answers waiting for the next
    /// run. Inside a section the document's order holds: the engine sorted by due date, then age.
    ///
    /// Open is always there, with `emptyOpen` when nothing in it is left; the other two only when they hold
    /// something. `kind` is nil (All), "gap" or "decision"; `space` nil is every space, and a question
    /// with no space (a digest row) shows only under every space.
    static func sections(document: QuestionsDocument, kind: String?, space: String?) -> [Section] {
        let kept = document.questions.filter { q in
            (kind == nil || q.kind == kind) && (space == nil || q.space == space)
        }
        let open = kept.filter { $0.state == .open }
        let snoozed = kept.filter { $0.state == .snoozed }
        let waiting = kept.filter { [.answered, .deciding, .dismissed].contains($0.state) }

        var order = document.kinds.map(\.key)
        for q in open where !order.contains(groupKey(q)) { order.append(groupKey(q)) }
        let groups: [Group] = order.compactMap { key in
            let members = open.filter { groupKey($0) == key }
            guard !members.isEmpty else { return nil }
            return Group(title: groupTitle(key, in: document), questions: members)
        }

        var out = [Section(kind: .open, title: "Open", groups: groups, emptyLine: groups.isEmpty ? emptyOpen : nil)]
        if !snoozed.isEmpty {
            out.append(Section(kind: .snoozed, title: "Snoozed", groups: [Group(title: nil, questions: snoozed)],
                               emptyLine: nil))
        }
        if !waiting.isEmpty {
            out.append(Section(kind: .waiting, title: "Answered, waiting for the next run",
                               groups: [Group(title: nil, questions: waiting)], emptyLine: nil))
        }
        return out
    }

    private static let digestKey = "unsorted"
    /// The heading over the digest's questions; the Daily Briefing's block says it on a digest row.
    static let fromTheDigest = "From the digest"

    /// A digest row is grouped under "From the digest" whatever kind it carries.
    private static func groupKey(_ q: Question) -> String {
        q.source == "digest" ? digestKey : q.kind
    }

    private static func groupTitle(_ key: String, in document: QuestionsDocument) -> String {
        if key == digestKey { return fromTheDigest }
        return document.kinds.first { $0.key == key }?.label ?? DisplayName.humanize(key)
    }

    /// The spaces the questions sit in, the default space first, for the space filter.
    static func spaces(in document: QuestionsDocument) -> [String] {
        ActionItemSpaces.ordered(Set(document.questions.compactMap(\.space)))
    }

    // MARK: - Text without markup

    /// A question or passage as words: a wikilink reads as its alias or its note's name
    /// (`PlainText.strippingInlineMarkdown`, as card titles elsewhere), an action item tag `[#RENEW]` as
    /// "#RENEW" (the app's tag grammar, `TopicsFileParser.tagPattern`).
    static func displayText(_ raw: String) -> String {
        let tagged = tagRe.stringByReplacingMatches(in: raw, range: NSRange(raw.startIndex..., in: raw),
                                                    withTemplate: "#$1")
        return PlainText.strippingInlineMarkdown(tagged)
    }

    private static let tagRe = try! NSRegularExpression(pattern: TopicsFileParser.tagPattern)

    /// The question as a row shows it.
    static func questionText(_ q: Question) -> String { displayText(q.question) }

    /// The passage as a row shows it; nil when there is none.
    static func passageText(_ q: Question) -> String? {
        guard let passage = q.passage, !passage.isEmpty else { return nil }
        return displayText(passage)
    }

    // MARK: - Row words

    /// "Records disagree", from the engine's table; a reason it doesn't list reads as its key, humanized.
    static func reasonLabel(for q: Question, in document: QuestionsDocument?) -> String {
        let reasons = document?.kinds.flatMap(\.reasons) ?? []
        return reasons.first { $0.key == q.reason }?.label ?? DisplayName.humanize(q.reason)
    }

    /// The open row's mono meta tags, in order: the reason (left out on a digest row, whose group heading
    /// already says "From the digest"), "about #TAG", the asked line.
    static func metaTags(for q: Question, in document: QuestionsDocument?, today: Date, calendar: Calendar) -> [String] {
        var tags: [String] = []
        if q.source != "digest" { tags.append(reasonLabel(for: q, in: document)) }
        if let about = aboutLine(for: q) { tags.append(about) }
        if let asked = askedLine(for: q, today: today, calendar: calendar) { tags.append(asked) }
        return tags
    }

    /// Whether question `id` is still open in `document`: its answer bar closes when a re-read says no.
    static func isOpen(_ id: String, in document: QuestionsDocument?) -> Bool {
        document?.questions.contains { $0.id == id && $0.state == .open } ?? false
    }

    /// The waiting row's stamp; empty for a question still open or snoozed.
    static func stamp(for q: Question) -> String {
        switch q.state {
        case .answered:        return "ANSWERED"
        case .deciding:        return "SCOUT DECIDES"
        case .dismissed:       return "DISMISSED"
        case .open, .snoozed:  return ""
        }
    }

    /// "about #RENEW", or nil when the question names no action item.
    static func aboutLine(for q: Question) -> String? {
        q.about.map { "about #\($0)" }
    }

    /// "asked by the 11:00 consolidation, 3 days ago", "asked 3 days ago" for the owner's own commit, nil
    /// when the engine knows no commit (no git, or the marker isn't committed yet).
    ///
    /// The run is named by its kind when its slot key holds one (`morning-consolidation` is "the
    /// consolidation"), else by the key as the briefing header names a run (`RunStamp.runName`). Its time is
    /// the commit's hour on the vault's clock: a run commits minutes after it starts, so 11:08 reads 11:00.
    static func askedLine(for q: Question, today: Date, calendar: Calendar) -> String? {
        guard let askedAt = q.askedAt, askedAt.count >= 13 else { return nil }
        let day = String(askedAt.prefix(10))
        guard let ago = daysAgo(day, today: today, calendar: calendar) else { return nil }
        guard let by = q.askedBy, !by.isEmpty else { return "asked \(ago)" }
        let hour = askedAt.dropFirst(11).prefix(2)
        guard hour.count == 2, hour.allSatisfy(\.isNumber) else { return "asked by the \(runName(by)), \(ago)" }
        return "asked by the \(hour):00 \(runName(by)), \(ago)"
    }

    private static let runKinds = ["briefing", "consolidation", "dreaming", "research"]

    /// `morning-consolidation` is "consolidation"; `weekly-review` is "weekly review".
    static func runName(_ askedBy: String) -> String {
        let words = askedBy.lowercased().split(separator: "-").map(String.init)
        if let kind = runKinds.first(where: { words.contains($0) }) { return kind }
        return RunStamp(day: "", time: "", slotKey: askedBy).runName
    }

    /// "today", "yesterday", "3 days ago"; a day after `today` (a clock moved back) reads "today".
    private static func daysAgo(_ day: String, today: Date, calendar: Calendar) -> String? {
        guard let distance = days(from: day, to: ActionItemsDay.stem(for: today, timeZone: calendar.timeZone)) else {
            return nil
        }
        switch distance {
        case ...0: return "today"
        case 1:    return "yesterday"
        default:   return "\(distance) days ago"
        }
    }

    /// Whole days from one `YYYY-MM-DD` to another, counted on the calendar, not the clock.
    private static func days(from a: String, to b: String) -> Int? {
        let utc = TimeZone(identifier: "UTC")!
        guard let from = ActionItemsDay.date(fromStem: a, timeZone: utc),
              let to = ActionItemsDay.date(fromStem: b, timeZone: utc) else { return nil }
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = utc
        return calendar.dateComponents([.day], from: from, to: to).day
    }

    /// "by Fri" within the week, "by today", "by tomorrow", "by Wed 30 Dec" further out, "2 days late" past
    /// it; with the action items' urgency, so the row colours it as their due label (`DueDate.label`).
    static func dueLabel(for q: Question, today: Date, calendar: Calendar, locale: Locale) -> DueDate.Label? {
        guard let due = q.due, let distance = days(from: ActionItemsDay.stem(for: today, timeZone: calendar.timeZone),
                                                  to: due) else { return nil }
        switch distance {
        case ..<0:
            let late = -distance
            return DueDate.Label(text: "\(late) \(late == 1 ? "day" : "days") late", urgency: .late)
        case 0: return DueDate.Label(text: "by today", urgency: .today)
        case 1: return DueDate.Label(text: "by tomorrow", urgency: .later)
        default: return DueDate.Label(text: "by \(dayName(due, distance: distance, locale: locale))", urgency: .later)
        }
    }

    /// "until tomorrow", "until Sat", "until Wed 30 Dec"; "snoozed" when the engine gave no date.
    static func snoozedLine(for q: Question, today: Date, calendar: Calendar, locale: Locale) -> String {
        guard let until = q.snoozedUntil,
              let distance = days(from: ActionItemsDay.stem(for: today, timeZone: calendar.timeZone), to: until)
        else { return "snoozed" }
        switch distance {
        case ...0: return "until today"
        case 1:    return "until tomorrow"
        default:   return "until \(dayName(until, distance: distance, locale: locale))"
        }
    }

    /// The weekday alone within six days, else the weekday, day and month, as the due label writes it.
    private static func dayName(_ stem: String, distance: Int, locale: Locale) -> String {
        let utc = TimeZone(identifier: "UTC")!
        guard let date = ActionItemsDay.date(fromStem: stem, timeZone: utc) else { return stem }
        let formatter = DateFormatter()
        formatter.calendar = Calendar(identifier: .gregorian)
        formatter.timeZone = utc
        formatter.locale = locale
        formatter.dateFormat = distance < 7 ? "EEE" : "EEE d MMM"
        return formatter.string(from: date)
    }

    /// "open for a week" on a question the engine marks stale.
    static func staleLine(for q: Question) -> String? {
        q.stale ? "open for a week" : nil
    }

    // MARK: - Accessibility identifiers

    /// A question's row. ("card" is the identifier's old name, kept so nothing that reads it breaks.)
    static func cardID(_ id: String) -> String { "question-card-\(id)" }
    /// The open row's text, which opens the question's page.
    static func openID(_ id: String) -> String { "question-open-\(id)" }
    /// The open row's Answer button, which opens the answer bar.
    static func answerID(_ id: String) -> String { QuickAction.answer.identifier(id) }
    /// The answer bar of a question, on the Questions page and on the Daily Briefing.
    static func answerBarID(_ id: String) -> String { "question-answer-bar-\(id)" }
    static func askNowID(_ id: String) -> String { "question-ask-now-\(id)" }
    static func undoID(_ id: String) -> String { "question-undo-\(id)" }
}
