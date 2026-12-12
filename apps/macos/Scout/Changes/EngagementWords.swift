import Foundation

/// The week's engagement, as the two plain sentences of "You and Scout this week" need it: how often the owner
/// responded and where, how many days his Claude sessions drew on Scout, and what went unanswered and where.
/// Built from the digest (the week's totals, which are the engine's own) and the engagement document (the split by
/// where it happened, which the digest doesn't carry).
nonisolated struct WeekEngagement: Equatable, Sendable {
    /// Times the owner responded to Scout this week.
    var responses: Int
    /// Responses by where they happened; nil when the split is missing or doesn't add up to `responses`.
    var responsesBy: [String: Int]?
    /// Session counts this week (a session counts once a day for each part of Scout it touched).
    var sessions: Int
    /// Days this week on which a session drew on Scout; nil when the engine sent no days for this week.
    var sessionDays: Int?
    /// How many days the week has (seven, unless the engine sent fewer).
    var weekDays: Int
    /// Session counts last week; nil when the engine sent no days for last week.
    var lastSessions: Int?
    /// Things Scout raised that went unanswered this week, and last week.
    var unanswered: Int
    var lastUnanswered: Int
    /// What went unanswered by where; nil when the split is missing or doesn't add up to `unanswered`.
    var unansweredBy: [String: Int]?
    /// Messages under two days old with no answer yet: not counted as unanswered until the two days are up.
    var waitingMessages: Int

    init(responses: Int = 0, responsesBy: [String: Int]? = nil, sessions: Int = 0, sessionDays: Int? = nil,
         weekDays: Int = 7, lastSessions: Int? = nil, unanswered: Int = 0, lastUnanswered: Int = 0,
         unansweredBy: [String: Int]? = nil, waitingMessages: Int = 0) {
        self.responses = responses; self.responsesBy = responsesBy; self.sessions = sessions
        self.sessionDays = sessionDays; self.weekDays = weekDays; self.lastSessions = lastSessions
        self.unanswered = unanswered; self.lastUnanswered = lastUnanswered; self.unansweredBy = unansweredBy
        self.waitingMessages = waitingMessages
    }

    /// The week the digest covers: its seven days, and the seven before them for "last week".
    init(digest: ChangesDigest, engagement: EngagementDocument) {
        let thisWeek = digest.days.map(\.date)
        let lastWeek = Self.weekBefore(thisWeek)
        let byDate = Dictionary(engagement.days.map { ($0.date, $0) }, uniquingKeysWith: { first, _ in first })
        let these = thisWeek.compactMap { byDate[$0] }
        let those = lastWeek.compactMap { byDate[$0] }
        let complete = !thisWeek.isEmpty && these.count == thisWeek.count

        responses = digest.engagement.feedback
        sessions = digest.engagement.reliance
        unanswered = digest.noise.thisWeek
        lastUnanswered = digest.noise.lastWeek
        weekDays = thisWeek.isEmpty ? 7 : thisWeek.count
        sessionDays = complete ? these.filter { $0.reliance > 0 }.count : nil
        lastSessions = !lastWeek.isEmpty && those.count == lastWeek.count ? those.map(\.reliance).reduce(0, +) : nil
        responsesBy = complete ? Self.split(these, "feedback", total: responses) : nil
        unansweredBy = complete ? Self.split(these, "noise", total: unanswered) : nil
        waitingMessages = engagement.pendingDMs
    }

    /// A field's parts summed over the days, or nil when they don't add up to the total the digest gives.
    private static func split(_ days: [EngagementDay], _ field: String, total: Int) -> [String: Int]? {
        var sum: [String: Int] = [:]
        for day in days { for (surface, n) in day.bySurface[field] ?? [:] { sum[surface, default: 0] += n } }
        return sum.values.reduce(0, +) == total ? sum : nil
    }

    /// The seven `YYYY-MM-DD` days before the first of `days`, oldest first; empty when it doesn't parse.
    static func weekBefore(_ days: [String]) -> [String] {
        var utc = Calendar(identifier: .gregorian)
        utc.timeZone = TimeZone(identifier: "UTC")!
        guard let first = days.first, let start = ChangeWeeks.day(first, calendar: utc) else { return [] }
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.calendar = utc
        formatter.timeZone = utc.timeZone
        formatter.dateFormat = "yyyy-MM-dd"
        return (1...7).reversed().compactMap { back in
            utc.date(byAdding: .day, value: -back, to: start).map(formatter.string(from:))
        }
    }
}

/// "You and Scout this week" in two plain sentences: what the owner did in response to Scout and how his sessions
/// used it, then what Scout raised that went unanswered. Pure.
nonisolated enum EngagementWords {
    static let heading = "You and Scout this week"

    /// Nothing until the snapshot is read: a page that hasn't read the numbers says nothing about them.
    static func sentences(_ snapshot: ChangesSnapshot?) -> [String] {
        guard let snapshot else { return [] }
        return sentences(WeekEngagement(digest: snapshot.digest, engagement: snapshot.engagement))
    }

    static func sentences(_ week: WeekEngagement) -> [String] {
        [responsesSentence(week), unansweredSentence(week)]
    }

    // MARK: - What the owner did

    static func responsesSentence(_ week: WeekEngagement) -> String {
        let did: String
        if week.responses == 0 {
            did = "You didn't respond to Scout this week"
        } else {
            let parts = week.responsesBy.map(responseParts) ?? []
            let detail = parts.isEmpty ? "" : " (\(ChangeDescription.list(parts)))"
            did = "You responded to Scout \(times(week.responses)) this week\(detail)"
        }
        return "\(did), \(sessionsClause(week))."
    }

    /// "12 edits in this app", "1 reply to its messages": each place the owner answered, most used first.
    static func responseParts(_ by: [String: Int]) -> [String] {
        var places: [(order: Int, words: String)] = []
        let messages = (by["slack-dm"] ?? 0) + (by["telegram"] ?? 0)
        let known = ["app", "slack-dm", "telegram", "kb", "action-items"]
        let other = by.filter { !known.contains($0.key) }.values.reduce(0, +)
        if let n = by["app"], n > 0 { places.append((0, n == 1 ? "1 edit in this app" : "\(n) edits in this app")) }
        if messages > 0 { places.append((1, messages == 1 ? "1 reply to its messages" : "\(messages) replies to its messages")) }
        if let n = by["kb"], n > 0 { places.append((2, n == 1 ? "1 comment in your notes" : "\(n) comments in your notes")) }
        if let n = by["action-items"], n > 0 { places.append((3, "\(n) in your action items")) }
        if other > 0 { places.append((4, "\(other) elsewhere")) }
        return places.sorted { $0.order < $1.order }.map(\.words)
    }

    /// "and your Claude sessions drew on it every day, more than last week".
    static func sessionsClause(_ week: WeekEngagement) -> String {
        guard week.sessions > 0 else {
            if let last = week.lastSessions, last > 0 { return "and none of your Claude sessions drew on it, unlike last week" }
            return "and none of your Claude sessions drew on it"
        }
        let when: String
        switch week.sessionDays {
        case let days? where days >= week.weekDays: when = " every day"
        case let days? where days == 1: when = " on one day"
        case let days? where days > 0: when = " on \(days) of the \(week.weekDays) days"
        default: when = ""
        }
        let versus: String
        switch week.lastSessions {
        case let last? where week.sessions > last: versus = ", more than last week"
        case let last? where week.sessions < last: versus = ", less than last week"
        case .some: versus = ", as much as last week"
        case nil: versus = ""
        }
        return "and your Claude sessions drew on it\(when)\(versus)"
    }

    // MARK: - What went unanswered

    static func unansweredSentence(_ week: WeekEngagement) -> String {
        var sentence: String
        if week.unanswered == 0 {
            sentence = week.lastUnanswered == 0
                ? "Nothing Scout raised went unanswered this week or last."
                : "Nothing Scout raised went unanswered this week. Last week \(week.lastUnanswered) \(week.lastUnanswered == 1 ? "thing" : "things") did."
        } else {
            let parts = week.unansweredBy.map(unansweredParts) ?? []
            sentence = parts.isEmpty
                ? "\(week.unanswered) \(week.unanswered == 1 ? "thing" : "things") Scout raised went unanswered this week."
                : "\(capitalized(ChangeDescription.list(parts)))."
            let last = week.lastUnanswered
            sentence += last == 0 ? " Last week nothing went unanswered."
                : " Last week \(last) \(last == 1 ? "thing" : "things") Scout raised went unanswered."
        }
        if week.waitingMessages > 0 {
            let n = week.waitingMessages
            sentence += n == 1
                ? " One more of its messages is under two days old and not answered yet."
                : " \(n) more of its messages are under two days old and not answered yet."
        }
        return sentence
    }

    /// "10 of its messages went two days with no reply", "4 urgent items sat untouched for three days or more".
    static func unansweredParts(_ by: [String: Int]) -> [String] {
        var parts: [String] = []
        let messages = (by["slack-dm"] ?? 0) + (by["telegram"] ?? 0)
        let items = by["action-items"] ?? 0
        let other = by.filter { !["slack-dm", "telegram", "action-items"].contains($0.key) }.values.reduce(0, +)
        if messages > 0 {
            parts.append(messages == 1 ? "1 of its messages went two days with no reply"
                                       : "\(messages) of its messages went two days with no reply")
        }
        if items > 0 {
            parts.append(items == 1 ? "1 urgent item sat untouched for three days or more"
                                    : "\(items) urgent items sat untouched for three days or more")
        }
        if other > 0 { parts.append(other == 1 ? "1 other thing went unanswered" : "\(other) other things went unanswered") }
        return parts
    }

    // MARK: - Words

    static func times(_ n: Int) -> String { n == 1 ? "once" : n == 2 ? "twice" : "\(n) times" }

    private static func capitalized(_ text: String) -> String {
        guard let first = text.first else { return text }
        return first.uppercased() + text.dropFirst()
    }
}
