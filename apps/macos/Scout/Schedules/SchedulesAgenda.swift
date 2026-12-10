import Foundation

/// What the Schedules page lists: every schedule once, at its next start,
/// grouped by the day that start falls on, soonest first. Only what is still
/// to come: how earlier runs went is the Health page's to say. While runs are
/// held (a usage limit), or the page can't tell yet whether they are, no
/// start is promised: the schedules are listed by time of day instead. Pure:
/// the schedules, the clock and the calendar are arguments.
struct SchedulesAgenda: Equatable {
    /// Whether a usage limit is holding the runs.
    enum Hold: Equatable {
        case none
        /// The run history isn't read yet, so the page can't tell.
        case unknown
        /// Held, until `until` when that is known.
        case held(until: Date?)
    }

    struct Row: Equatable, Identifiable {
        let slot: Slot
        /// When it next starts. nil while no start is promised, and for a
        /// schedule that can't start: no days chosen, or a time that isn't one.
        let nextStart: Date?

        var id: String { slot.key }
    }

    enum Group: Equatable {
        /// Schedules whose next start falls on this day (its first moment).
        case day(Date)
        /// Every schedule by time of day, no start promised (see `Hold`).
        case byTimeOfDay
        /// Schedules that have no next start.
        case notRunning
    }

    struct Section: Equatable, Identifiable {
        let group: Group
        let rows: [Row]

        var id: String {
            switch group {
            case .day(let day): "day-\(Int(day.timeIntervalSinceReferenceDate))"
            case .byTimeOfDay: "by-time-of-day"
            case .notRunning: "not-running"
            }
        }
    }

    let sections: [Section]
    /// The schedule that starts soonest. nil while no start is promised, and
    /// when nothing is going to start.
    let next: Row?

    /// The schedules' keys in the order the page lists them.
    var keys: [String] { sections.flatMap { $0.rows.map(\.slot.key) } }

    // MARK: - Composing

    static func compose(slots: [Slot], now: Date, calendar: Calendar = .current, hold: Hold = .none) -> SchedulesAgenda {
        let byTime = SchedulesOrder.byTimeOfDay(slots)
        if hold != .none {
            let rows = byTime.map { Row(slot: $0, nextStart: nil) }
            return SchedulesAgenda(sections: rows.isEmpty ? [] : [Section(group: .byTimeOfDay, rows: rows)], next: nil)
        }
        let rows = byTime.map { Row(slot: $0, nextStart: nextStart(of: $0, after: now, calendar: calendar)) }
        // Soonest first; two that start at the same moment keep `byTime`'s
        // order, which is by name.
        let coming = rows.enumerated().filter { $0.element.nextStart != nil }
            .sorted {
                let (a, b) = ($0.element.nextStart ?? .distantFuture, $1.element.nextStart ?? .distantFuture)
                return a == b ? $0.offset < $1.offset : a < b
            }
            .map(\.element)
        var sections: [Section] = []
        for row in coming {
            guard let start = row.nextStart else { continue }
            let day = calendar.startOfDay(for: start)
            if let last = sections.last, last.group == .day(day) {
                sections[sections.count - 1] = Section(group: last.group, rows: last.rows + [row])
            } else {
                sections.append(Section(group: .day(day), rows: [row]))
            }
        }
        let stopped = rows.filter { $0.nextStart == nil }
        if !stopped.isEmpty { sections.append(Section(group: .notRunning, rows: stopped)) }
        return SchedulesAgenda(sections: sections, next: coming.first)
    }

    /// The first start of `slot` after `now`: its time of day on the next of
    /// its weekdays, read in the schedule's own time zone when it names one.
    /// nil when it has no days or its time isn't a time.
    static func nextStart(of slot: Slot, after now: Date, calendar: Calendar = .current) -> Date? {
        let minute = SchedulesOrder.minuteOfDay(slot.firesAtLocal)
        let days = Set(slot.weekdays)
        guard minute != Int.max, !days.isEmpty else { return nil }
        var zoned = calendar
        if let name = slot.tz, let zone = TimeZone(identifier: name) { zoned.timeZone = zone }
        let today = zoned.startOfDay(for: now)
        // Eight days: today's time may have passed, and the same weekday comes
        // round again a week on.
        for offset in 0...7 {
            guard let day = zoned.date(byAdding: .day, value: offset, to: today),
                  days.contains(weekdayToken(for: day, calendar: zoned)) else { continue }
            var parts = zoned.dateComponents([.year, .month, .day], from: day)
            parts.hour = minute / 60
            parts.minute = minute % 60
            if let start = zoned.date(from: parts), start > now { return start }
        }
        return nil
    }

    /// The day as schedules spell it: "Mon" … "Sun".
    static func weekdayToken(for date: Date, calendar: Calendar) -> String {
        ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"][calendar.component(.weekday, from: date) - 1]
    }

    // MARK: - Words

    /// What a kind of run does, in a few plain words.
    static func what(_ type: SlotType) -> String {
        switch type {
        case .briefing: "today's action items"
        case .consolidation: "catches up on changes"
        case .dreaming: "tidies notes"
        case .research: "news on your topics"
        case .manual: ""
        }
    }

    /// A section's heading: "Today, Wednesday", "Tomorrow, Thursday",
    /// "Saturday, Dec 12". While runs are held it says when they start again.
    static func title(_ group: Group, now: Date, hold: Hold = .none, calendar: Calendar = .current,
                      locale: Locale = .current) -> String {
        switch group {
        case .byTimeOfDay:
            guard case .held(let until) = hold else { return "Every schedule" }
            guard let until else { return "Paused until your Claude usage limit resets" }
            return "Paused until \(ControlCenterStatus.clock(until, now: now, calendar: calendar, locale: locale))"
        case .notRunning:
            return "Not running"
        case .day(let day):
            let style = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
            let weekday = day.formatted(style.weekday(.wide))
            if calendar.isDate(day, inSameDayAs: now) { return "Today, \(weekday)" }
            if let tomorrow = calendar.date(byAdding: .day, value: 1, to: now), calendar.isDate(day, inSameDayAs: tomorrow) {
                return "Tomorrow, \(weekday)"
            }
            return day.formatted(style.weekday(.wide).month(.abbreviated).day())
        }
    }

    /// A start's time of day in the reader's own clock format: "11:00", "8:30 AM".
    static func clock(_ date: Date, calendar: Calendar = .current, locale: Locale = .current) -> String {
        date.formatted(Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone).hour().minute())
    }

    /// A schedule's own time of day ("08:30" in the file) in the reader's
    /// clock format, for a row with no next start. nil when it isn't a time.
    static func clock(timeOfDay: String, calendar: Calendar = .current, locale: Locale = .current) -> String? {
        SlotDraft.date(fromFiresAt: timeOfDay, calendar: calendar).map { clock($0, calendar: calendar, locale: locale) }
    }

    /// The time a row leads with.
    static func clock(for row: Row, calendar: Calendar = .current, locale: Locale = .current) -> String {
        if let start = row.nextStart { return clock(start, calendar: calendar, locale: locale) }
        return clock(timeOfDay: row.slot.firesAtLocal, calendar: calendar, locale: locale) ?? "No time"
    }

    /// How long until `date`, to the minute: "in 35 minutes", "in 2 hours",
    /// "in 1 hour 5 minutes"; `short` gives "in 35 min", "in 2 h 5 min".
    static func countdown(to date: Date, now: Date, short: Bool = false) -> String {
        let minutes = max(1, Int((date.timeIntervalSince(now) / 60).rounded(.up)))
        let (hours, rest) = (minutes / 60, minutes % 60)
        func unit(_ n: Int, _ long: String, _ brief: String) -> String {
            short ? "\(n) \(brief)" : "\(n) \(long)\(n == 1 ? "" : "s")"
        }
        var parts: [String] = []
        if hours > 0 { parts.append(unit(hours, "hour", "h")) }
        if rest > 0 || hours == 0 { parts.append(unit(rest, "minute", "min")) }
        return "in " + parts.joined(separator: " ")
    }

    /// The page's first line: "Next: Morning consolidation at 11:00, in 35
    /// minutes.", "Next: Morning briefing tomorrow at 08:00.", "Next: Weekend
    /// briefing on Saturday at 08:30." nil when nothing is going to start.
    static func nextSentence(_ row: Row?, now: Date, calendar: Calendar = .current, locale: Locale = .current) -> String? {
        guard let row, let start = row.nextStart else { return nil }
        let name = DisplayName.slotKey(row.slot.key)
        let time = clock(start, calendar: calendar, locale: locale)
        if calendar.isDate(start, inSameDayAs: now) {
            return "Next: \(name) at \(time), \(countdown(to: start, now: now))."
        }
        if let tomorrow = calendar.date(byAdding: .day, value: 1, to: now), calendar.isDate(start, inSameDayAs: tomorrow) {
            return "Next: \(name) tomorrow at \(time)."
        }
        let style = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
        return "Next: \(name) on \(start.formatted(style.weekday(.wide))) at \(time)."
    }

    /// What the page says in place of "Next:" while a usage limit holds the
    /// runs; nil when none does, or the page can't tell yet.
    static func heldSentence(_ hold: Hold, now: Date, calendar: Calendar = .current, locale: Locale = .current) -> String? {
        guard case .held(let until) = hold else { return nil }
        guard let until else { return "Paused: runs start again when your Claude usage limit resets." }
        return "Paused: runs start again at \(ControlCenterStatus.clock(until, now: now, calendar: calendar, locale: locale))."
    }

    /// The small note at the end of a row. The next run counts down; a run on
    /// a later day, or any run while no start is promised, says which days it
    /// runs; one that can't start says why.
    static func note(for row: Row, in group: Group, isNext: Bool, now: Date, calendar: Calendar = .current) -> String? {
        if let start = row.nextStart {
            if isNext, calendar.isDate(start, inSameDayAs: now) { return countdown(to: start, now: now, short: true) }
            if calendar.isDate(start, inSameDayAs: now) { return nil }
            return WeekdaysFormatter.label(for: row.slot.weekdays)
        }
        if row.slot.weekdays.isEmpty { return "No days chosen" }
        if group == .byTimeOfDay { return WeekdaysFormatter.label(for: row.slot.weekdays) }
        return "Its time needs fixing"
    }
}
