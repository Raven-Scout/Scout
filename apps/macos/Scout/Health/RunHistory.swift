import Foundation

/// The Health page's run history: one row per day, newest first, from the run ledger.
///
/// Every calendar day in the window has a row, a day with no run at all included: a day on
/// which nothing got through is the thing a history exists to show, so it is never skipped and
/// never folded into its neighbours. Every day with runs is its own row too: a stretch of two or
/// three like days read as one odd day and drew too many marks for its row. Only the empty days
/// before the window's first run fold into one ("Mon, Mar 2 – Wed, Mar 4"). Days are
/// the calendar's own (the Mac's zone), so a run belongs to the day it started on there.
///
/// Pure, so it is tested without a view; the page builds it once per change of the ledger
/// (`HealthPageCache`) and builds a row's runs only when the row is opened.
nonisolated struct RunHistory: Equatable, Sendable {
    /// One run, as the row's small bar draws it: filled for a run that finished.
    nonisolated enum Mark: Equatable, Sendable { case finished, failed, skipped }

    /// How a day's or a stretch's runs ended, with each cause in the owner's words.
    nonisolated struct Counts: Equatable, Sendable {
        var finished = 0
        /// Failed runs by cause ("couldn't sign in to Claude").
        var failed: [String: Int] = [:]
        /// Skipped runs by reason ("over budget").
        var skipped: [String: Int] = [:]

        var failedCount: Int { failed.values.reduce(0, +) }
        var skippedCount: Int { skipped.values.reduce(0, +) }
        var total: Int { finished + failedCount + skippedCount }

        mutating func add(_ entry: RunLedgerEntry) {
            switch RunHistory.mark(entry) {
            case .finished: finished += 1
            case .failed: failed[RunHistory.cause(entry), default: 0] += 1
            case .skipped: skipped[RunHistory.cause(entry), default: 0] += 1
            }
        }

        mutating func add(_ other: Counts) {
            finished += other.finished
            failed.merge(other.failed, uniquingKeysWith: +)
            skipped.merge(other.skipped, uniquingKeysWith: +)
        }
    }

    /// What kind of day it was. Two neighbouring days fold into one row only when their kinds are
    /// equal and foldable.
    nonisolated enum Kind: Equatable, Sendable {
        /// No run is on record for the day: none started, or the Mac was off.
        case noRuns
        /// Before the window's first run: the ledger can't tell a day Scout wasn't running yet
        /// from one it missed, so these say only that nothing is on record, and fold together.
        case beforeFirstRun
        /// Runs started, and none finished.
        case noneGotThrough
        /// Every run finished or was skipped; none failed.
        case quiet
        /// Some finished and some failed, for these causes.
        case troubled(causes: [String])

        /// Only the days before the first run fold together; every other day is its own row.
        var foldable: Bool { self == .beforeFirstRun }
    }

    /// One calendar day of the window.
    nonisolated struct Day: Equatable, Sendable {
        /// The start of the day, in the calendar the history was built with.
        let date: Date
        /// Newest first.
        let runs: [RunLedgerEntry]
        let counts: Counts
        /// An empty day older than every run in the window.
        var beforeFirstRun = false

        init(date: Date, runs: [RunLedgerEntry]) {
            self.date = date
            self.runs = runs
            var counts = Counts()
            for run in runs { counts.add(run) }
            self.counts = counts
        }

        var kind: Kind {
            if beforeFirstRun { return .beforeFirstRun }
            if runs.isEmpty { return .noRuns }
            if counts.finished == 0 { return .noneGotThrough }
            if counts.failed.isEmpty { return .quiet }
            return .troubled(causes: counts.failed.keys.sorted())
        }
    }

    /// One row of the page: a day, or a stretch of like days.
    nonisolated struct Row: Equatable, Sendable, Identifiable {
        /// Newest first; never empty.
        let days: [Day]
        let isToday: Bool
        /// "Today", "Yesterday", "Tue, Mar 3", or "Mon, Mar 2 – Wed, Mar 4" for a stretch.
        let label: String
        /// What happened, in one line.
        let sentence: String
        let counts: Counts

        var id: Date { days[0].date }
        var isStretch: Bool { days.count > 1 }
        /// The row's runs, newest first. Built when the row is opened.
        var runs: [RunLedgerEntry] { days.flatMap(\.runs) }
        /// One mark per run, oldest first, as the bar reads left to right.
        var marks: [Mark] { runs.reversed().map(RunHistory.mark) }
        /// Every day in the row is before the window's first run.
        var beforeFirstRun: Bool { days.allSatisfy(\.beforeFirstRun) }
        /// Nothing finished on a day that is over (today, with no run yet, isn't one, nor is a
        /// day before the first run on record).
        var noRunGotThrough: Bool {
            counts.finished == 0 && !(isToday && counts.total == 0) && !beforeFirstRun
        }
    }

    /// Newest first.
    let rows: [Row]
    /// The engine returned only the newest runs, so the history starts at the oldest of them.
    let truncated: Bool

    /// How many days the history covers when the ledger doesn't say (`RunLedgerService.window`).
    static let windowDays = 14

    // MARK: Building

    /// - Parameters:
    ///   - since: where the engine's window starts; a day it cuts into is left out unless a run
    ///     in the ledger started on it (that day's other runs may be missing).
    ///   - truncated: the engine returned fewer runs than matched, so days before the oldest run
    ///     it returned are unknown, not empty, and are left out.
    static func build(runs: [RunLedgerEntry], since: Date?, truncated: Bool, now: Date,
                      calendar: Calendar = .current, locale: Locale = .current) -> RunHistory {
        let today = calendar.startOfDay(for: now)
        let oldestRun = runs.map(\.startedAt).min().map(calendar.startOfDay(for:))
        var start: Date
        if truncated {
            start = oldestRun ?? today
        } else {
            if let since {
                let sinceDay = calendar.startOfDay(for: since)
                // A window that starts mid-day covers only part of that day.
                start = sinceDay < since ? (calendar.date(byAdding: .day, value: 1, to: sinceDay) ?? sinceDay) : sinceDay
            } else {
                start = calendar.date(byAdding: .day, value: -(windowDays - 1), to: today) ?? today
            }
            if let oldestRun, oldestRun < start { start = oldestRun }
        }
        if start > today { start = today }
        var days = Self.days(runs, from: start, through: today, calendar: calendar)
        // Newest first: the empty days after the last one with a run are the oldest.
        if let firstWithRun = days.lastIndex(where: { !$0.runs.isEmpty }) {
            for index in days.indices where index > firstWithRun { days[index].beforeFirstRun = true }
        } else {
            for index in days.indices where days[index].date != today { days[index].beforeFirstRun = true }
        }
        return RunHistory(rows: fold(days, today: today, calendar: calendar, locale: locale), truncated: truncated)
    }

    /// Every calendar day from `start` through `end`, newest first, each with the runs that
    /// started on it in `calendar`'s zone. Steps by calendar day, so a day that is 23 or 25 hours
    /// long (a clock change) is still one day. A run dated after `end` (a clock that ran ahead)
    /// counts on `end`.
    static func days(_ runs: [RunLedgerEntry], from start: Date, through end: Date, calendar: Calendar) -> [Day] {
        let first = calendar.startOfDay(for: start)
        let last = calendar.startOfDay(for: end)
        var byDay: [Date: [RunLedgerEntry]] = [:]
        for run in runs {
            let key = min(calendar.startOfDay(for: run.startedAt), last)
            guard key >= first else { continue }
            byDay[key, default: []].append(run)
        }
        var out: [Day] = []
        var day = first
        // A guard against a calendar that never reaches `last`; the window is two weeks.
        for _ in 0 ..< 400 {
            guard day <= last else { break }
            out.append(Day(date: day, runs: (byDay[day] ?? []).sorted { $0.startedAt > $1.startedAt }))
            guard let next = calendar.date(byAdding: .day, value: 1, to: day) else { break }
            day = calendar.startOfDay(for: next)
        }
        return out.reversed()
    }

    /// `days` (newest first) as rows: neighbouring days of one foldable kind become one stretch.
    /// Today is never part of a stretch.
    static func fold(_ days: [Day], today: Date, calendar: Calendar = .current,
                     locale: Locale = .current) -> [Row] {
        var groups: [[Day]] = []
        for day in days {
            if let previous = groups.last?.last, previous.date != today, day.date != today,
               previous.kind.foldable, previous.kind == day.kind {
                groups[groups.count - 1].append(day)
            } else {
                groups.append([day])
            }
        }
        return groups.map { row($0, today: today, calendar: calendar, locale: locale) }
    }

    static func row(_ days: [Day], today: Date, calendar: Calendar, locale: Locale) -> Row {
        var counts = Counts()
        for day in days { counts.add(day.counts) }
        let isToday = days.count == 1 && days[0].date == today
        let label: String
        if days.count == 1 {
            label = dayLabel(days[0].date, today: today, calendar: calendar, locale: locale)
        } else {
            let style = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
                .weekday(.abbreviated).month(.abbreviated).day()
            label = "\(days[days.count - 1].date.formatted(style)) – \(days[0].date.formatted(style))"
        }
        let leading = !isToday && days.allSatisfy(\.beforeFirstRun)
        return Row(days: days, isToday: isToday, label: label,
                   sentence: leading ? "No runs on record." : sentence(counts, isToday: isToday, dayCount: days.count),
                   counts: counts)
    }

    // MARK: Words

    /// "Today", "Yesterday", else "Tue, Mar 3" in the reader's own language.
    static func dayLabel(_ date: Date, today: Date, calendar: Calendar, locale: Locale) -> String {
        if calendar.isDate(date, inSameDayAs: today) { return "Today" }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: today),
           calendar.isDate(date, inSameDayAs: yesterday) { return "Yesterday" }
        let style = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
        return date.formatted(style.weekday(.abbreviated).month(.abbreviated).day())
    }

    /// The row's line: what happened, and, when nothing got through, that first.
    static func sentence(_ counts: Counts, isToday: Bool, dayCount: Int) -> String {
        if counts.total == 0 {
            if isToday { return "No runs yet today." }
            return dayCount == 1 ? "No run got through: no run started this day."
                                 : "No run got through: no run started on these days."
        }
        guard counts.finished == 0 else { return phrase(counts) }
        let lead = isToday ? "Nothing has got through yet today: " : "No run got through: "
        let causes = counts.failed.count + counts.skipped.count
        if causes == 1 {
            let failed = counts.failedCount > 0
            let cause = (failed ? counts.failed.keys.first : counts.skipped.keys.first) ?? ""
            let ended = failed ? "failed" : "skipped"
            if counts.total == 1 { return lead + "its one run \(ended) (\(cause))." }
            return lead + "all \(counts.total) \(ended) (\(cause))."
        }
        return lead + phrase(counts) + "."
    }

    /// "6 finished · 3 failed (2 usage limit reached, 1 network problem) · 1 skipped (over budget)".
    static func phrase(_ counts: Counts) -> String {
        var parts: [String] = []
        if counts.finished > 0 { parts.append("\(counts.finished) finished") }
        if counts.failedCount > 0 { parts.append("\(counts.failedCount) failed (\(causeList(counts.failed)))") }
        if counts.skippedCount > 0 { parts.append("\(counts.skippedCount) skipped (\(causeList(counts.skipped)))") }
        return parts.joined(separator: " · ")
    }

    /// One cause on its own; several with how many each, most first.
    static func causeList(_ causes: [String: Int]) -> String {
        if causes.count == 1, let only = causes.keys.first { return only }
        return causes.sorted { $0.value != $1.value ? $0.value > $1.value : $0.key < $1.key }
            .map { "\($0.value) \($0.key)" }
            .joined(separator: ", ")
    }

    static func mark(_ entry: RunLedgerEntry) -> Mark {
        if entry.outcome == "ok" { return .finished }
        return entry.isSkip ? .skipped : .failed
    }

    /// Why a run didn't finish, in the words the run rows use, as a phrase inside a sentence.
    static func cause(_ entry: RunLedgerEntry) -> String {
        if entry.isSkip {
            return DisplayName.skipReason(entry.outcome).map(lowerFirst) ?? notRecorded
        }
        guard let failureClass = entry.failureClass, !failureClass.isEmpty, failureClass != "ok" else {
            return notRecorded
        }
        return lowerFirst(DisplayName.failureClass(failureClass).title)
    }

    static let notRecorded = "reason not recorded"

    /// "Network problem" → "network problem"; a name ("Claude …") or an initialism keeps its capital.
    static func lowerFirst(_ text: String) -> String {
        guard let first = text.first, text.count > 1 else { return text }
        let second = text[text.index(after: text.startIndex)]
        guard second.isLowercase || second == "'" || second == "’", !text.hasPrefix("Claude") else { return text }
        return first.lowercased() + text.dropFirst()
    }
}
