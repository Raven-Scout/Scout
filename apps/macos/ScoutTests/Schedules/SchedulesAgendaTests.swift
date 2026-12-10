import Foundation
import Testing
@testable import Scout

/// The Schedules page's list: every schedule once, at its next start, grouped
/// by day; and no start promised while a usage limit holds the runs.

private let weekdays = ["Mon", "Tue", "Wed", "Thu", "Fri"]

private func slot(_ key: String, at time: String, days: [String] = weekdays, type: SlotType = .consolidation,
                  tz: String? = nil) -> Slot {
    Slot(key: key, type: type, runner: "run-scout.sh", firesAtLocal: time, weekdays: days,
         missedWindowHours: 4, onMiss: .fire, cooldownMinutes: 60, budgetUsd: nil, tz: tz, runtime: .local)
}

private var utc: Calendar {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "UTC")!
    return calendar
}

/// A 24-hour clock, so times read "08:00".
private let british = Locale(identifier: "en_GB")

/// 1970-01-01 was a Thursday. `day` 0 is that Thursday, 1 the Friday, 2 the Saturday.
private func at(day: Int = 0, _ hour: Int, _ minute: Int = 0) -> Date {
    Date(timeIntervalSince1970: TimeInterval(day * 86_400 + hour * 3600 + minute * 60))
}

/// Thursday, 09:00.
private let now = at(9)

@Suite("Schedules — when each schedule next starts")
@MainActor
struct SchedulesNextStartTests {
    @Test("later today, or the next of its days once today's time has passed")
    func nextOfItsDays() {
        #expect(SchedulesAgenda.nextStart(of: slot("midday", at: "11:00"), after: now, calendar: utc) == at(11))
        #expect(SchedulesAgenda.nextStart(of: slot("morning", at: "08:00"), after: now, calendar: utc) == at(day: 1, 8))
        #expect(SchedulesAgenda.nextStart(of: slot("weekend", at: "08:30", days: ["Sat", "Sun"]), after: now, calendar: utc)
                == at(day: 2, 8, 30))
        // Friday's last run of the week is followed by Monday's.
        #expect(SchedulesAgenda.nextStart(of: slot("morning", at: "08:00"), after: at(day: 1, 9), calendar: utc)
                == at(day: 4, 8))
    }

    @Test("a once-a-week schedule whose time has just passed comes round a week on")
    func weekOn() {
        let thursdays = slot("weekly", at: "08:00", days: ["Thu"])
        #expect(SchedulesAgenda.nextStart(of: thursdays, after: now, calendar: utc) == at(day: 7, 8))
        // At its own minute it is starting, not still to come.
        #expect(SchedulesAgenda.nextStart(of: thursdays, after: at(8), calendar: utc) == at(day: 7, 8))
        #expect(SchedulesAgenda.nextStart(of: thursdays, after: at(7, 59), calendar: utc) == at(8))
    }

    @Test("no days, or a time that isn't one, never starts")
    func neverStarts() {
        #expect(SchedulesAgenda.nextStart(of: slot("no-days", at: "08:00", days: []), after: now, calendar: utc) == nil)
        #expect(SchedulesAgenda.nextStart(of: slot("broken", at: "soon"), after: now, calendar: utc) == nil)
    }

    @Test("a schedule with its own time zone starts by that zone's clock and weekday")
    func ownTimeZone() {
        // Sunday 23:30 UTC is already Monday 08:30 in Tokyo: this Monday's
        // 08:00 there has passed, so the next is a week on (Sunday 23:00 UTC).
        let sundayNight = at(day: 3, 23, 30)
        let tokyo = slot("tokyo", at: "08:00", days: ["Mon"], tz: "Asia/Tokyo")
        #expect(SchedulesAgenda.nextStart(of: tokyo, after: sundayNight, calendar: utc) == at(day: 10, 23))
        // The same schedule on the Mac's own clock starts on Monday morning.
        let local = slot("local", at: "08:00", days: ["Mon"])
        #expect(SchedulesAgenda.nextStart(of: local, after: sundayNight, calendar: utc) == at(day: 4, 8))
        // A zone the Mac doesn't know falls back to its own.
        let unknown = slot("unknown", at: "08:00", days: ["Mon"], tz: "Nowhere/Land")
        #expect(SchedulesAgenda.nextStart(of: unknown, after: sundayNight, calendar: utc) == at(day: 4, 8))
    }

    @Test("a time the clocks skip on a changeover day still gets a start that day")
    func springForward() throws {
        var newYork = Calendar(identifier: .gregorian)
        newYork.timeZone = TimeZone(identifier: "America/New_York")!
        // Saturday 7 March 2026, noon; the clocks skip 02:00 to 03:00 that night.
        let saturday = try #require(newYork.date(from: DateComponents(year: 2026, month: 3, day: 7, hour: 12)))
        let everyDay = slot("early", at: "02:30", days: ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])
        let start = try #require(SchedulesAgenda.nextStart(of: everyDay, after: saturday, calendar: newYork))
        #expect(start > saturday)
        #expect(newYork.component(.day, from: start) == 8)
    }

    @Test("weekday tokens match the schedule's spelling")
    func weekdayToken() {
        #expect(SchedulesAgenda.weekdayToken(for: at(0), calendar: utc) == "Thu")
        #expect(SchedulesAgenda.weekdayToken(for: at(day: 3, 0), calendar: utc) == "Sun")
        #expect(SchedulesAgenda.weekdayToken(for: at(day: 4, 0), calendar: utc) == "Mon")
    }
}

@Suite("Schedules — one list of what is to come")
@MainActor
struct SchedulesAgendaTests {
    static let listed = [
        slot("evening", at: "19:00"),
        slot("weekend", at: "08:30", days: ["Sat", "Sun"], type: .briefing),
        slot("morning", at: "08:00", type: .briefing),
        slot("broken", at: "soon"),
        slot("midday", at: "11:00"),
        slot("no-days", at: "07:00", days: []),
    ]

    @Test("each schedule is listed once, under the day of its next start, soonest first")
    func groupedByDay() {
        let agenda = SchedulesAgenda.compose(slots: Self.listed, now: now, calendar: utc)
        #expect(agenda.sections.map(\.group) == [
            .day(at(0)), .day(at(day: 1, 0)), .day(at(day: 2, 0)), .notRunning,
        ])
        #expect(agenda.sections.map { $0.rows.map(\.slot.key) } == [
            ["midday", "evening"], ["morning"], ["weekend"], ["no-days", "broken"],
        ])
        #expect(agenda.keys == ["midday", "evening", "morning", "weekend", "no-days", "broken"])
        #expect(Set(agenda.keys).count == Self.listed.count)
        #expect(agenda.next?.slot.key == "midday")
        #expect(agenda.next?.nextStart == at(11))
        #expect(Set(agenda.sections.map(\.id)).count == agenda.sections.count)
    }

    @Test("only what is still to come: this morning's run is listed at its next start, not its last")
    func nothingFromThePast() {
        let agenda = SchedulesAgenda.compose(slots: Self.listed, now: now, calendar: utc)
        for row in agenda.sections.flatMap(\.rows) {
            if let start = row.nextStart { #expect(start > now, "\(row.slot.key)") }
        }
    }

    @Test("two schedules starting at the same moment go by name")
    func sameMomentByName() {
        let pair = [slot("zebra", at: "11:00"), slot("apple", at: "11:00")]
        #expect(SchedulesAgenda.compose(slots: pair, now: now, calendar: utc).keys == ["apple", "zebra"])
        #expect(SchedulesAgenda.compose(slots: pair.reversed(), now: now, calendar: utc).keys == ["apple", "zebra"])
    }

    @Test("a time changed in the schedule moves the row when the list is next composed")
    func changedTimeMovesTheRow() {
        let before = SchedulesAgenda.compose(slots: [slot("morning", at: "08:00")], now: now, calendar: utc)
        let after = SchedulesAgenda.compose(slots: [slot("morning", at: "09:15")], now: now, calendar: utc)
        #expect(before.next?.nextStart == at(day: 1, 8))
        #expect(after.next?.nextStart == at(9, 15))
        #expect(after.sections.map(\.group) == [.day(at(0))])
    }

    @Test("while a usage limit holds the runs no start is promised: one group, by time of day")
    func heldPromisesNothing() {
        for hold in [SchedulesAgenda.Hold.held(until: at(15)), .held(until: nil), .unknown] {
            let agenda = SchedulesAgenda.compose(slots: Self.listed, now: now, calendar: utc, hold: hold)
            #expect(agenda.sections.map(\.group) == [.byTimeOfDay])
            #expect(agenda.keys == ["no-days", "morning", "weekend", "midday", "evening", "broken"])
            #expect(agenda.next == nil)
            #expect(agenda.sections.flatMap(\.rows).allSatisfy { $0.nextStart == nil })
        }
    }

    @Test("an empty schedule has nothing to list, held or not")
    func emptySchedule() {
        #expect(SchedulesAgenda.compose(slots: [], now: now, calendar: utc).sections.isEmpty)
        #expect(SchedulesAgenda.compose(slots: [], now: now, calendar: utc, hold: .held(until: nil)).sections.isEmpty)
    }
}

@Suite("Schedules — the list's words")
@MainActor
struct SchedulesAgendaWordingTests {
    private func title(_ group: SchedulesAgenda.Group, hold: SchedulesAgenda.Hold = .none) -> String {
        SchedulesAgenda.title(group, now: now, hold: hold, calendar: utc, locale: british)
    }

    @Test("days are words: today and tomorrow by name, later days by weekday and date")
    func dayTitles() {
        #expect(title(.day(at(0))) == "Today, Thursday")
        #expect(title(.day(at(day: 1, 0))) == "Tomorrow, Friday")
        let saturday = title(.day(at(day: 2, 0)))
        #expect(saturday.contains("Saturday"))
        #expect(saturday.contains("3"))
        #expect(!saturday.contains("Today") && !saturday.contains("Tomorrow"))
        #expect(title(.notRunning) == "Not running")
    }

    @Test("a held list is headed with when runs start again")
    func heldTitles() {
        #expect(title(.byTimeOfDay, hold: .held(until: at(15))) == "Paused until 15:00")
        #expect(title(.byTimeOfDay, hold: .held(until: at(day: 1, 7))) == "Paused until 07:00 tomorrow")
        #expect(title(.byTimeOfDay, hold: .held(until: nil)) == "Paused until your Claude usage limit resets")
        // Not known yet: no claim either way.
        #expect(title(.byTimeOfDay, hold: .unknown) == "Every schedule")
    }

    @Test("the page's first line names the next run, its time and how long until then")
    func nextSentence() {
        func row(_ key: String, _ start: Date) -> SchedulesAgenda.Row {
            SchedulesAgenda.Row(slot: slot(key, at: "08:00"), nextStart: start)
        }
        func sentence(_ row: SchedulesAgenda.Row?) -> String? {
            SchedulesAgenda.nextSentence(row, now: now, calendar: utc, locale: british)
        }
        let name = DisplayName.slotKey("morning-briefing")
        #expect(sentence(row("morning-briefing", at(9, 35))) == "Next: \(name) at 09:35, in 35 minutes.")
        #expect(sentence(row("morning-briefing", at(day: 1, 8))) == "Next: \(name) tomorrow at 08:00.")
        #expect(sentence(row("morning-briefing", at(day: 2, 8, 30))) == "Next: \(name) on Saturday at 08:30.")
        #expect(sentence(nil) == nil)
        #expect(sentence(SchedulesAgenda.Row(slot: slot("broken", at: "soon"), nextStart: nil)) == nil)
    }

    @Test("countdowns count whole minutes, rounded up, in words")
    func countdown() {
        func until(_ seconds: TimeInterval, short: Bool = false) -> String {
            SchedulesAgenda.countdown(to: now.addingTimeInterval(seconds), now: now, short: short)
        }
        #expect(until(35 * 60) == "in 35 minutes")
        #expect(until(60) == "in 1 minute")
        #expect(until(20) == "in 1 minute")
        #expect(until(61) == "in 2 minutes")
        #expect(until(3600) == "in 1 hour")
        #expect(until(65 * 60) == "in 1 hour 5 minutes")
        #expect(until(120 * 60) == "in 2 hours")
        #expect(until(35 * 60, short: true) == "in 35 min")
        #expect(until(120 * 60, short: true) == "in 2 h")
        #expect(until(130 * 60, short: true) == "in 2 h 10 min")
    }

    @Test("held runs say when they start again; otherwise there is no held sentence")
    func heldSentence() {
        func sentence(_ hold: SchedulesAgenda.Hold) -> String? {
            SchedulesAgenda.heldSentence(hold, now: now, calendar: utc, locale: british)
        }
        #expect(sentence(.none) == nil)
        #expect(sentence(.unknown) == nil)
        #expect(sentence(.held(until: at(15))) == "Paused: runs start again at 15:00.")
        #expect(sentence(.held(until: nil)) == "Paused: runs start again when your Claude usage limit resets.")
    }

    @Test("a row's note: a countdown on the next run, the days on a later one, why on one that can't start")
    func rowNotes() {
        func note(_ row: SchedulesAgenda.Row, _ group: SchedulesAgenda.Group, next: Bool = false) -> String? {
            SchedulesAgenda.note(for: row, in: group, isNext: next, now: now, calendar: utc)
        }
        let today = SchedulesAgenda.Group.day(at(0))
        let midday = SchedulesAgenda.Row(slot: slot("midday", at: "11:00"), nextStart: at(11))
        #expect(note(midday, today, next: true) == "in 2 h")
        #expect(note(midday, today) == nil)
        let morning = SchedulesAgenda.Row(slot: slot("morning", at: "08:00"), nextStart: at(day: 1, 8))
        #expect(note(morning, .day(at(day: 1, 0))) == "weekdays")
        // Next, but not today: the header's sentence has the day; the row keeps its days.
        #expect(note(morning, .day(at(day: 1, 0)), next: true) == "weekdays")
        let weekend = SchedulesAgenda.Row(slot: slot("weekend", at: "08:30", days: ["Sat", "Sun"]), nextStart: nil)
        #expect(note(weekend, .byTimeOfDay) == "weekends")
        let noDays = SchedulesAgenda.Row(slot: slot("no-days", at: "07:00", days: []), nextStart: nil)
        #expect(note(noDays, .notRunning) == "No days chosen")
        #expect(note(noDays, .byTimeOfDay) == "No days chosen")
        let broken = SchedulesAgenda.Row(slot: slot("broken", at: "soon"), nextStart: nil)
        #expect(note(broken, .notRunning) == "Its time needs fixing")
    }

    @Test("a row leads with its start in the Mac's clock format, or its own time of day when no start is promised")
    func rowClock() {
        let starting = SchedulesAgenda.Row(slot: slot("midday", at: "11:00"), nextStart: at(11, 0))
        #expect(SchedulesAgenda.clock(for: starting, calendar: utc, locale: british) == "11:00")
        let held = SchedulesAgenda.Row(slot: slot("weekend", at: "08:30"), nextStart: nil)
        #expect(SchedulesAgenda.clock(for: held, calendar: utc, locale: british) == "08:30")
        let broken = SchedulesAgenda.Row(slot: slot("broken", at: "soon"), nextStart: nil)
        #expect(SchedulesAgenda.clock(for: broken, calendar: utc, locale: british) == "No time")
        // A 12-hour Mac reads 12-hour times.
        let american = SchedulesAgenda.clock(for: held, calendar: utc, locale: Locale(identifier: "en_US"))
        #expect(american.hasPrefix("8:30") && american.hasSuffix("AM"))
    }

    @Test("what each kind of run does takes five words at most")
    func kindsInAFewWords() {
        for type in SlotType.allCases where type != .manual {
            let words = SchedulesAgenda.what(type).split(separator: " ")
            #expect(!words.isEmpty && words.count <= 5, "\(type)")
        }
        #expect(SchedulesAgenda.what(.manual).isEmpty)
    }
}
