import Foundation
import Testing
@testable import Scout

/// Health's run history: a row per day in the Mac's own zone, only the empty days before the first
/// run folded together, and a day nothing got through on always its own row that says so.
@Suite("Health — run history by day")
struct RunHistoryTests {
    static func calendar(_ zone: String) -> Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: zone)!
        return calendar
    }
    static let newYork = calendar("America/New_York")
    static let tokyo = calendar("Asia/Tokyo")
    static let locale = Locale(identifier: "en_US")

    /// A wall-clock time in `calendar`'s zone.
    static func at(_ month: Int, _ day: Int, _ hour: Int, _ minute: Int = 0, in calendar: Calendar = newYork) -> Date {
        calendar.date(from: DateComponents(year: 2031, month: month, day: day, hour: hour, minute: minute))!
    }

    static func run(_ start: Date, _ outcome: String = "ok", failure: String? = "ok") -> RunLedgerEntry {
        RunLedgerEntry(slot: "morning-briefing", startedAt: start, finishedAt: start.addingTimeInterval(300),
                       outcome: outcome, failureClass: failure, log: "scout-\(Int(start.timeIntervalSince1970)).log")
    }
    static func failed(_ start: Date, _ failureClass: String) -> RunLedgerEntry { run(start, "failed", failure: failureClass) }
    static func skipped(_ start: Date) -> RunLedgerEntry { run(start, "skipped_budget", failure: nil) }

    static func build(_ runs: [RunLedgerEntry], since: Date?, now: Date, truncated: Bool = false,
                      calendar: Calendar = newYork) -> RunHistory {
        RunHistory.build(runs: runs, since: since, truncated: truncated, now: now, calendar: calendar, locale: locale)
    }

    // MARK: Days in local time

    @Test("runs either side of local midnight fall on their own days")
    func acrossMidnight() {
        let late = Self.at(3, 4, 23, 30), early = Self.at(3, 5, 0, 30)
        let days = RunHistory.days([Self.run(late), Self.run(early)], from: Self.at(3, 4, 0), through: Self.at(3, 5, 12),
                                   calendar: Self.newYork)
        #expect(days.count == 2)
        #expect(days[0].date == Self.newYork.startOfDay(for: early))
        #expect(days[0].runs.map(\.startedAt) == [early])
        #expect(days[1].runs.map(\.startedAt) == [late])
    }

    @Test("a change of time zone regroups the same runs by the new zone's days")
    func timeZoneChange() {
        // 23:30 and 00:30 in New York are 13:30 and 14:30 of one day in Tokyo.
        let late = Self.at(3, 4, 23, 30), early = Self.at(3, 5, 0, 30)
        let runs = [Self.run(late), Self.run(early)]
        let there = RunHistory.days(runs, from: late, through: early, calendar: Self.tokyo)
        #expect(there.filter { !$0.runs.isEmpty }.count == 1)
        #expect(there.first { !$0.runs.isEmpty }?.runs.count == 2)
        let here = RunHistory.days(runs, from: late, through: early, calendar: Self.newYork)
        #expect(here.filter { !$0.runs.isEmpty }.count == 2)
    }

    @Test("a day the clocks change on is still one day")
    func clockChange() {
        // Clocks go forward in New York on the second Sunday of March: a 23-hour day.
        let days = RunHistory.days([Self.run(Self.at(3, 9, 23, 30))], from: Self.at(3, 7, 12), through: Self.at(3, 11, 12),
                                   calendar: Self.newYork)
        #expect(days.count == 5)
        #expect(Set(days.map(\.date)).count == 5)
        #expect(days.first { !$0.runs.isEmpty }?.date == Self.newYork.startOfDay(for: Self.at(3, 9, 12)))
    }

    // MARK: Days nothing got through on (Review Focus 2)

    @Test("a day with no run at all is its own row that says so")
    func dayWithNoRuns() {
        let history = Self.build([Self.run(Self.at(3, 4, 8)), Self.run(Self.at(3, 6, 8))],
                                 since: Self.at(3, 4, 0), now: Self.at(3, 6, 20))
        #expect(history.rows.count == 3)
        let gap = history.rows[1]
        #expect(gap.id == Self.newYork.startOfDay(for: Self.at(3, 5, 12)))
        #expect(gap.counts.total == 0)
        #expect(gap.noRunGotThrough)
        #expect(gap.sentence == "No run got through: no run started this day.")
    }

    @Test("days nothing got through on are never folded, even when alike")
    func noFoldingOfEmptyOrFailedDays() {
        let runs = [Self.run(Self.at(3, 2, 8)),
                    Self.failed(Self.at(3, 3, 8), "oauth_expired"), Self.failed(Self.at(3, 3, 12), "oauth_expired"),
                    Self.failed(Self.at(3, 4, 8), "oauth_expired"), Self.failed(Self.at(3, 4, 12), "oauth_expired"),
                    Self.run(Self.at(3, 7, 8))]
        let history = Self.build(runs, since: Self.at(3, 2, 0), now: Self.at(3, 7, 20))
        // Today, two empty days, two failed days, one good day: six rows.
        #expect(history.rows.count == 6)
        #expect(history.rows.allSatisfy { !$0.isStretch })
        let failedDays = history.rows.filter { $0.counts.failedCount == 2 }
        #expect(failedDays.count == 2)
        let cause = RunHistory.lowerFirst(DisplayName.failureClass("oauth_expired").title)
        for row in failedDays {
            #expect(row.noRunGotThrough)
            #expect(row.sentence == "No run got through: all 2 failed (\(cause)).")
        }
        #expect(history.rows.filter { $0.counts.total == 0 }.count == 2)
    }

    @Test("days before the window's first run say nothing is on record, fold together, and aren't red")
    func beforeFirstRun() {
        let history = Self.build([Self.run(Self.at(3, 5, 8)), Self.run(Self.at(3, 6, 8))],
                                 since: Self.at(3, 1, 0), now: Self.at(3, 6, 20))
        // Today · Mar 5 · Mar 1–4 folded.
        #expect(history.rows.map(\.days.count) == [1, 1, 4])
        let leading = history.rows[2]
        #expect(leading.beforeFirstRun)
        #expect(!leading.noRunGotThrough)
        #expect(leading.sentence == "No runs on record.")
    }

    @Test("with no run in the window, only today stands apart and the rest is one quiet row")
    func noRunsAtAll() {
        let history = Self.build([], since: Self.at(3, 1, 0), now: Self.at(3, 6, 20))
        #expect(history.rows.map(\.days.count) == [1, 5])
        #expect(history.rows[0].sentence == "No runs yet today.")
        #expect(history.rows[1].sentence == "No runs on record.")
        #expect(!history.rows[1].noRunGotThrough)
    }

    @Test("today with no run yet doesn't claim nothing got through")
    func todayNotYet() {
        let history = Self.build([Self.run(Self.at(3, 5, 8))], since: Self.at(3, 5, 0), now: Self.at(3, 6, 6))
        let today = history.rows[0]
        #expect(today.isToday && today.label == "Today")
        #expect(today.sentence == "No runs yet today.")
        #expect(!today.noRunGotThrough)
        #expect(history.rows[1].label == "Yesterday")
    }

    // MARK: Stretches

    @Test("every day with runs is its own row, even when alike; today stands alone")
    func noFolding() {
        var runs: [RunLedgerEntry] = []
        for day in 2 ... 4 { runs += [Self.run(Self.at(3, day, 8)), Self.run(Self.at(3, day, 18))] }
        runs += [Self.run(Self.at(3, 5, 8)), Self.failed(Self.at(3, 5, 12), "network")]
        runs += [Self.run(Self.at(3, 6, 8)), Self.failed(Self.at(3, 6, 12), "network")]
        runs += [Self.run(Self.at(3, 7, 8)), Self.run(Self.at(3, 7, 18))]
        let history = Self.build(runs, since: Self.at(3, 2, 0), now: Self.at(3, 7, 20))
        // Today · Mar 6 · Mar 5 (both went wrong the same way) · Mar 4 · Mar 3 · Mar 2 (all quiet).
        #expect(history.rows.map(\.days.count) == [1, 1, 1, 1, 1, 1])
        #expect(history.rows[0].isToday)
        #expect(history.rows.allSatisfy { !$0.label.contains("–") })
        #expect(history.rows[5].sentence == "2 finished")
        #expect(history.rows[5].marks == [.finished, .finished])
    }

    @Test("a truncated ledger doesn't claim the days before its oldest run were empty")
    func truncated() {
        let history = Self.build([Self.run(Self.at(3, 5, 8)), Self.run(Self.at(3, 6, 8))], since: nil,
                                 now: Self.at(3, 6, 20), truncated: true)
        #expect(history.truncated)
        #expect(history.rows.flatMap(\.days).count == 2)
    }

    @Test("a window that starts mid-day leaves that day out unless a run is on it")
    func partialFirstDay() {
        let since = Self.at(3, 3, 10)
        let empty = Self.build([Self.run(Self.at(3, 5, 8))], since: since, now: Self.at(3, 5, 20))
        #expect(empty.rows.flatMap(\.days).last?.date == Self.newYork.startOfDay(for: Self.at(3, 4, 12)))
        let withRun = Self.build([Self.run(Self.at(3, 3, 11)), Self.run(Self.at(3, 5, 8))], since: since,
                                 now: Self.at(3, 5, 20))
        #expect(withRun.rows.flatMap(\.days).last?.date == Self.newYork.startOfDay(for: since))
    }

    // MARK: Words

    @Test("the counts read as one plain line")
    func phrase() {
        let counts = RunHistory.Counts(finished: 6, failed: ["usage limit reached": 2, "network problem": 1],
                                       skipped: ["over budget": 1])
        #expect(RunHistory.phrase(counts)
                == "6 finished · 3 failed (2 usage limit reached, 1 network problem) · 1 skipped (over budget)")
        let one = RunHistory.Counts(finished: 0, failed: ["network problem": 1])
        #expect(RunHistory.sentence(one, isToday: false, dayCount: 1) == "No run got through: its one run failed (network problem).")
        let skips = RunHistory.Counts(finished: 0, skipped: ["over budget": 7])
        #expect(RunHistory.sentence(skips, isToday: false, dayCount: 1) == "No run got through: all 7 skipped (over budget).")
        let mixed = RunHistory.Counts(finished: 0, failed: ["network problem": 1], skipped: ["over budget": 2])
        #expect(RunHistory.sentence(mixed, isToday: true, dayCount: 1)
                == "Nothing has got through yet today: 1 failed (network problem) · 2 skipped (over budget).")
    }

    @Test("causes are the run rows' own words, lowered only where that reads right")
    func causes() {
        #expect(RunHistory.lowerFirst("Network problem") == "network problem")
        #expect(RunHistory.lowerFirst("Couldn't sign in to Claude") == "couldn't sign in to Claude")
        #expect(RunHistory.lowerFirst("Claude plan limit") == "Claude plan limit")
        #expect(RunHistory.lowerFirst("API key missing") == "API key missing")
        #expect(RunHistory.cause(Self.skipped(Self.at(3, 3, 8))) == "over budget")
        #expect(RunHistory.cause(Self.run(Self.at(3, 3, 8), "failed", failure: nil)) == RunHistory.notRecorded)
        #expect(RunHistory.mark(Self.skipped(Self.at(3, 3, 8))) == .skipped)
    }

    @Test("a long line wraps between its parts, never inside a bracket")
    func keepsGroupsTogether() {
        let line = "9 finished · 2 skipped (1 another app was writing, 1 over budget)"
        let kept = RunHistoryRowView.keepingGroupsTogether(line)
        #expect(kept.hasPrefix("9 finished · 2 skipped ("))
        #expect(kept.contains("(1\u{00A0}another\u{00A0}app\u{00A0}was\u{00A0}writing,\u{00A0}1\u{00A0}over\u{00A0}budget)"))
        #expect(RunHistoryRowView.keepingGroupsTogether("3 finished") == "3 finished")
    }

    @Test("the bar's marks and its +N fit beside the date without reaching the sentence")
    func marksFit() {
        let widest = CGFloat(RunHistoryRowView.maxMarks) * RunHistoryRowView.markPitch + 22  // "+99"
        #expect(widest <= RunHistoryRowView.marksWidth)
    }

    @Test("a usage limit's reset names the day only when it isn't the run's own")
    func resetsText() {
        let run = Self.at(3, 7, 19, 7)
        let sameDay = RunLedgerRow.resetsText(Self.at(3, 7, 19, 40), finished: run, calendar: Self.newYork, locale: Self.locale)
        #expect(sameDay == "Usage limit resets at 7:40\u{202F}PM" || sameDay == "Usage limit resets at 7:40 PM")
        let nextDay = RunLedgerRow.resetsText(Self.at(3, 8, 7), finished: run, calendar: Self.newYork, locale: Self.locale)
        #expect(nextDay.hasPrefix("Usage limit resets Sat, Mar 8 at 7:00"), "\(nextDay)")
    }

    @Test("every day of the shared fixture's window has a row")
    func fixture() throws {
        let ledger = try RunLedgerContractTests.fixture()
        let now = try #require(ledger.runs.map(\.finishedAt).max())
        let history = RunHistory.build(runs: ledger.runs, since: ledger.since, truncated: ledger.truncated, now: now)
        #expect(history.rows.reduce(0) { $0 + $1.counts.total } == ledger.runs.count)
        let days = history.rows.flatMap(\.days).map(\.date)
        for (newer, older) in zip(days, days.dropFirst()) {
            #expect(Calendar.current.date(byAdding: .day, value: -1, to: newer).map { Calendar.current.startOfDay(for: $0) } == older)
        }
    }
}

/// The page is built once per change of what it reads, not once per render.
@MainActor
@Suite("Health — page cache")
struct HealthPageCacheTests {
    @Test func buildsOncePerChange() throws {
        let cache = HealthPageCache()
        let ledger = try RunLedgerContractTests.fixture()
        let now = try #require(ledger.runs.map(\.finishedAt).max())
        let checked = now
        let first = cache.data(ledger: ledger, doctor: nil, doctorError: nil, checked: checked, now: now,
                               calendar: RunHistoryTests.newYork)
        _ = cache.data(ledger: ledger, doctor: nil, doctorError: nil, checked: checked, now: now.addingTimeInterval(1),
                       calendar: RunHistoryTests.newYork)
        #expect(cache.builds == 1)
        // A re-read of the run history.
        let again = cache.data(ledger: ledger, doctor: nil, doctorError: nil, checked: checked.addingTimeInterval(300),
                               now: now, calendar: RunHistoryTests.newYork)
        #expect(cache.builds == 2)
        #expect(again.history == first.history)
        // The engine's own check answering.
        _ = cache.data(ledger: ledger, doctor: DoctorReport(severity: .green, errors: [], warnings: []), doctorError: nil,
                       checked: checked.addingTimeInterval(300), now: now, calendar: RunHistoryTests.newYork)
        #expect(cache.builds == 3)
        // The Mac moved to another zone.
        _ = cache.data(ledger: ledger, doctor: DoctorReport(severity: .green, errors: [], warnings: []), doctorError: nil,
                       checked: checked.addingTimeInterval(300), now: now, calendar: RunHistoryTests.tokyo)
        #expect(cache.builds == 4)
    }
}

@MainActor
@Suite("Health — run rows, every run, connectors and usage")
struct HealthMachineryTests {
    @Test("Show log asks whether the log is there when clicked")
    func logOnClick() {
        let dir = URL(fileURLWithPath: "/vault/.scout-logs")
        #expect(RunLedgerRow.existingLog("a.log", in: dir) { _ in true } == dir.appendingPathComponent("a.log"))
        #expect(RunLedgerRow.existingLog("a.log", in: dir) { _ in false } == nil)
        #expect(RunLedgerRow.existingLog(nil, in: dir) { _ in true } == nil)
        #expect(RunLedgerRow.existingLog("a.log", in: nil) { _ in true } == nil)
    }

    @Test("a history run or a notification's run opens the right run")
    func runForFocus() {
        let a = Run.make(startedAt: Date(timeIntervalSince1970: 1_000), logPath: URL(fileURLWithPath: "/l/scout-a.log"))
        let b = Run.make(type: .dreaming, startedAt: Date(timeIntervalSince1970: 2_000),
                         logPath: URL(fileURLWithPath: "/l/dreaming-b.log"))
        #expect(HealthEveryRunView.run(for: .init(log: "dreaming-b.log"), in: [a, b])?.id == b.id)
        #expect(HealthEveryRunView.run(for: .init(runID: a.id), in: [a, b])?.id == a.id)
        #expect(HealthEveryRunView.run(for: .init(log: "gone.log"), in: [a, b]) == nil)
        #expect(HealthEveryRunView.run(for: .init(day: Date()), in: [a, b]) == nil)
    }

    @Test("connectors and usage say one line each, and never a figure they don't have")
    func lines() {
        #expect(HealthMachinerySections.connectorLine([]) == "No connector problems in recent runs.")
        #expect(HealthMachinerySections.usageLine(nil, error: nil) == "Not read yet.")
        #expect(HealthMachinerySections.usageLine(nil, error: "no engine") == "Not available right now.")
    }
}
