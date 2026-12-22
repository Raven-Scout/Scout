import Foundation

/// The Control Center's one status line: whether Scout is all right, and
/// whether the owner has to do anything about it.
///
/// It reads the facts the page used to report in separate places (the run
/// list, run health, connector alerts and the power state) and says the worst
/// of them once. Pure: `compose` takes every fact and the clock as arguments.
struct ControlCenterStatus: Equatable {
    enum Level: Equatable {
        /// Nothing to report.
        case ok
        /// Worth knowing; it clears by itself or can wait.
        case notice
        /// Something stays broken until the owner acts.
        case problem
        /// The run list and run health haven't been read yet: no verdict.
        case loading
    }

    let level: Level
    /// One short line. It says whether the reader has to do anything.
    let sentence: String
    /// The owner has something to do; the sentence says what.
    let needsAction: Bool

    /// Shown until the first read: neither "all well" nor a warning.
    static let loadingSentence = "Checking on Scout…"

    /// The run-health finding for runs held by a Claude usage limit.
    static let pausedFindingID = "runs.paused"

    /// - Parameters:
    ///   - loaded: the run list and the run ledger have each been read once.
    ///     Until then nothing here is known, and the status says so.
    ///   - runs: every run on record, newest first.
    ///   - todayRuns: the runs of today (`NowStripView.todayRuns`).
    ///   - health: run health from the ledger; nil when the ledger has none.
    ///   - firstSeen: when each finding was first seen (`RunLedgerService.firstSeen`).
    ///   - ledgerRuns: the ledger's rows, for when a usage limit lifts.
    ///   - connectorAlerts: the alerts the owner hasn't acknowledged.
    ///   - onBattery: the Mac is running on battery now.
    static func compose(
        loaded: Bool,
        runs: [Run],
        todayRuns: [Run],
        health: RunHealth?,
        firstSeen: [String: Date] = [:],
        ledgerRuns: [RunLedgerEntry] = [],
        signInMode: ClaudeSignIn.Status.Mode? = nil,
        connectorAlerts: [ConnectorAlert] = [],
        onBattery: Bool = false,
        now: Date = Date(),
        calendar: Calendar = .current,
        locale: Locale = .current
    ) -> ControlCenterStatus {
        guard loaded else {
            return ControlCenterStatus(level: .loading, sentence: loadingSentence, needsAction: false)
        }
        func at(_ date: Date) -> String { clock(date, now: now, calendar: calendar, locale: locale) }

        let pause = Self.pause(runs: runs, health: health, ledgerRuns: ledgerRuns, now: now)
        // Said only once a run was missed while the Mac is on battery.
        let missed = onBattery ? Self.missedRun(health, firstSeen: firstSeen, now: now) : nil
        let battery = "The Mac is on battery, and runs can be missed while it sleeps: plug it in."

        // What a usage-limit pause says, without its closing clause.
        func pauseLead(_ pause: Pause) -> String {
            let hit = pause.hitAt.map { " at \(at($0))" } ?? ""
            return pause.until.map {
                "Scout is paused until \(at($0)): you reached your Claude plan's usage limit\(hit)."
            } ?? "Scout is paused: you reached your Claude plan's usage limit\(hit). It starts again by itself once the limit resets."
        }

        // 1. Run health is red for a reason other than a usage limit.
        if let red = redProblem(health, paused: pause != nil, firstSeen: firstSeen, ledgerRuns: ledgerRuns,
                                signInMode: signInMode, now: now) {
            // Paused, and what is red doesn't itself stop the runs: the pause is
            // the news (the Health page leads with it too), and the rest is
            // named as waiting, without a count the Health page might not match.
            if let pause, !(health?.findings ?? []).contains(where: {
                $0.severity == "red" && HealthVerdict.blocking.contains($0.id)
            }) {
                return ControlCenterStatus(
                    level: .notice,
                    sentence: "\(pauseLead(pause)) Other things on the Health page need you: open Details.",
                    needsAction: true)
            }
            var line: String
            if let title = red.title {
                line = stripped(title)
                if red.more > 0 { line += ", and \(red.more) more problem\(red.more == 1 ? "" : "s")" }
            } else {
                // The engine's own sentence stays on the Health page.
                line = RunOutcomeDisplay.overall(.red)
                if red.more > 0 { line += ": \(red.more + 1) problems are on the Health page" }
            }
            line += ". "
            line += missed != nil ? battery : (red.more > 0 ? "Open Details to fix them." : "Open Details to fix it.")
            return ControlCenterStatus(level: .problem, sentence: line, needsAction: true)
        }

        // The newest run that ended one way or another.
        let last = runs.first { $0.status != .running && $0.status != .orphaned }

        // 2. The last run was held back: every later run stops the same way.
        if let last, last.status.isSafetySkip || last.status == .skippedRuntime {
            let reason = last.status.skipReason.map { ": \(lowerFirst($0))" } ?? ""
            return ControlCenterStatus(
                level: .problem,
                sentence: "\(last.displayName) was held back at \(at(last.startedAt))\(reason). Open Details to fix it.",
                needsAction: true)
        }

        // 3. Failed runs: today's, the last run, and the newest overnight run.
        let failed = failedRuns(runs: runs, todayRuns: todayRuns, last: last, now: now)
        let hard = failed.filter { !clearsByItself($0) }
        if let newest = hard.first {
            let line = hard.count == 1
                ? "\(failure(newest, at: at)). Open Details to see why."
                : "\(hard.count) runs failed, most recently \(newest.displayName) at \(at(newest.startedAt)). Open Details to see why."
            return ControlCenterStatus(level: .problem, sentence: line, needsAction: true)
        }

        // 4. Held by a usage limit: it lifts by itself.
        if let pause {
            return ControlCenterStatus(level: .notice, sentence: "\(pauseLead(pause)) Nothing to fix.",
                                       needsAction: false)
        }

        // 5. A connector is down.
        let alerts = ConnectorAlertBanner.ordered(connectorAlerts)
        if let head = alerts.first, head.level == .critical {
            let more = alerts.count - 1
            let name = stripped(Problem(connectorAlert: head).title)
            let line = more == 0
                ? "\(name), so Scout runs without it. Choose Connectors for the fix."
                : "\(name) and \(more) more connector\(more == 1 ? " has a problem" : "s have problems"), so Scout runs without them. Choose Connectors for the fix."
            return ControlCenterStatus(level: .problem, sentence: line, needsAction: true)
        }

        // 6. A schedule missed its time while the Mac is on battery.
        if let missed {
            let title = stripped(RunOutcomeDisplay.plainProblem(missed, now: now).title)
            return ControlCenterStatus(level: .notice, sentence: "\(title). \(battery)", needsAction: true)
        }

        // 7. Failures that clear by themselves.
        if let newest = failed.first {
            let line = failed.count == 1
                ? "\(failure(newest, at: at)). Scout tries again at the next scheduled time: nothing to do."
                : "\(failed.count) runs failed for reasons that clear by themselves, most recently \(newest.displayName) at \(at(newest.startedAt)). Nothing to do."
            return ControlCenterStatus(level: .notice, sentence: line, needsAction: false)
        }

        // 8. A connector is having trouble but still answers.
        if let head = alerts.first {
            let more = alerts.count - 1
            let name = stripped(Problem(connectorAlert: head).title)
            let line = more == 0
                ? "\(name). Scout keeps running: nothing to do unless it lasts."
                : "\(name), and so \(more == 1 ? "does 1 more connector" : "do \(more) more connectors"). Scout keeps running: nothing to do unless it lasts."
            return ControlCenterStatus(level: .notice, sentence: line, needsAction: false)
        }

        let lastRun = lastRunClause(last, at: at)

        // 9. Run health has something worth a look.
        let worthALook = worthALookCount(health, firstSeen: firstSeen, now: now)
        if worthALook > 0 {
            let things = worthALook == 1 ? "1 thing on the Health page is" : "\(worthALook) things on the Health page are"
            return ControlCenterStatus(level: .notice,
                                       sentence: joined("Scout is running, and \(things) worth a look.", lastRun),
                                       needsAction: false)
        }

        // 10. A run is going now.
        if let live = runs.first(where: { $0.status == .running && !$0.isWaitingForLock })
            ?? runs.first(where: { $0.status == .running }) {
            let line = live.isWaitingForLock
                ? "\(live.displayName) is waiting for another run to finish."
                : "Scout is running \(live.displayName) now. It started at \(at(live.startedAt))."
            return ControlCenterStatus(level: .ok, sentence: line, needsAction: false)
        }

        // 11. The ledger was read but has no run health to go by.
        if health == nil {
            return ControlCenterStatus(
                level: .notice,
                sentence: joined(lastRun, "Scout couldn't check the health of its scheduled runs: open Details."),
                needsAction: false)
        }

        // 12. Only runs that never said how they ended.
        if last == nil, let stray = runs.first {
            return ControlCenterStatus(
                level: .notice,
                sentence: "Scout's last run, \(stray.displayName), started at \(at(stray.startedAt)) and didn't finish.",
                needsAction: false)
        }

        guard last != nil else {
            return ControlCenterStatus(level: .ok, sentence: "Scout is set up and hasn't run yet.", needsAction: false)
        }
        return ControlCenterStatus(level: .ok, sentence: joined("Scout is running normally.", lastRun),
                                   needsAction: false)
    }

    // MARK: - Facts

    /// Runs held by a Claude usage limit, when it lifts and when it was hit.
    struct Pause: Equatable {
        let until: Date?
        let hitAt: Date?
    }

    /// nil unless a usage limit is holding the runs now. The engine's
    /// `runs.paused` finding speaks first; then the ledger's newest run, when
    /// a usage limit stopped it and hasn't lifted; and with no run health at
    /// all, the run list's own usage-limit run with no finished run after it.
    static func pause(runs: [Run], health: RunHealth?, ledgerRuns: [RunLedgerEntry], now: Date) -> Pause? {
        let dayAgo = now.addingTimeInterval(-24 * 3600)
        let limited = runs.first { $0.startedAt >= dayAgo && $0.status == .rateLimited }
        if let finding = health?.findings.first(where: { $0.id == pausedFindingID }) {
            let until = parse(finding.until)
            if let until, until <= now { return nil }
            return Pause(until: until, hitAt: limited?.startedAt ?? parse(finding.since))
        }
        if let newest = ledgerRuns.filter({ !$0.isSkip }).max(by: { $0.finishedAt < $1.finishedAt }),
           newest.runStatus == .rateLimited, let lifts = newest.resetsAt, lifts > now {
            return Pause(until: lifts, hitAt: newest.startedAt)
        }
        if health == nil, let limited,
           !runs.contains(where: { $0.status == .success && $0.startedAt > limited.startedAt }) {
            return Pause(until: nil, hitAt: limited.startedAt)
        }
        return nil
    }

    /// A schedule or the scheduler that missed its time, once the finding has
    /// lasted (`RunOutcomeDisplay.bannerGrace`): the first read after a wake
    /// can see a scheduler that only looks behind.
    static func missedRun(_ health: RunHealth?, firstSeen: [String: Date], now: Date) -> RunHealth.Finding? {
        health?.findings.first { finding in
            RunOutcomeDisplay.isGraced(finding.id)
                && RunOutcomeDisplay.Group(severity: finding.severity) != .note
                && lasted(finding, firstSeen: firstSeen, now: now)
        }
    }

    private static func lasted(_ finding: RunHealth.Finding, firstSeen: [String: Date], now: Date) -> Bool {
        guard RunOutcomeDisplay.isGraced(finding.id) else { return true }
        guard let seen = firstSeen[finding.id] else { return false }
        return now.timeIntervalSince(seen) >= RunOutcomeDisplay.bannerGrace
    }

    /// The red run-health problem in the app's own words (nil when only the
    /// engine has words for it), and how many more there are. The usage-limit
    /// finding is left out (it is a notice, not a problem), and so is a
    /// schedule that is only behind because of it.
    private static func redProblem(_ health: RunHealth?, paused: Bool, firstSeen: [String: Date],
                                   ledgerRuns: [RunLedgerEntry], signInMode: ClaudeSignIn.Status.Mode?,
                                   now: Date) -> (title: String?, more: Int)? {
        guard let health, health.severity == .red else { return nil }
        let kept = health.findings.filter { finding in
            if finding.id == pausedFindingID { return false }
            if paused, finding.id.hasPrefix("slot.stale:") { return false }
            return true
        }
        if kept.count < health.findings.count,
           !kept.contains(where: { RunOutcomeDisplay.Group(severity: $0.severity) == .red }) {
            return nil
        }
        let judged = RunHealth(severity: health.severity, evaluatedAt: health.evaluatedAt, lastOkAt: health.lastOkAt,
                               findings: kept, slots: health.slots)
        guard let banner = RunOutcomeDisplay.banner(judged, firstSeen: firstSeen, now: now, runs: ledgerRuns,
                                                    mode: signInMode) else { return nil }
        let shown = kept.filter {
            RunOutcomeDisplay.Group(severity: $0.severity) != .note && lasted($0, firstSeen: firstSeen, now: now)
        }
        let title = banner.problem.title
        // `overall(.red)` is the banner's own fallback when no finding speaks.
        let plain = !isEngineWorded(title, findings: kept, now: now) && title != RunOutcomeDisplay.overall(.red)
        return (plain ? title : nil, max(0, shown.count - 1))
    }

    /// The title is the engine's own sentence, which can name commands,
    /// settings and files: the page says it in general words instead, and
    /// the Health page has the detail.
    private static func isEngineWorded(_ title: String, findings: [RunHealth.Finding], now: Date) -> Bool {
        findings.contains { finding in
            if finding.summary == title { return true }
            guard let (kind, _) = RunOutcomeDisplay.slotFinding(finding.id),
                  !["stale", "never_fired", "fired_silent"].contains(kind) else { return false }
            return RunOutcomeDisplay.slotLine(finding, now: now) == title
        }
    }

    /// Yellow and red findings the Health page lists, without the usage-limit
    /// one and without a missed time that hasn't lasted yet.
    private static func worthALookCount(_ health: RunHealth?, firstSeen: [String: Date], now: Date) -> Int {
        (health?.findings ?? []).filter { finding in
            finding.id != pausedFindingID
                && RunOutcomeDisplay.Group(severity: finding.severity) != .note
                && lasted(finding, firstSeen: firstSeen, now: now)
        }.count
    }

    /// Failed runs worth a word, newest first: today's (the rule the run
    /// list counts with), the last run when it failed on an earlier day, and
    /// the newest overnight run of the last 36 hours when it failed or never
    /// finished.
    private static func failedRuns(runs: [Run], todayRuns: [Run], last: Run?, now: Date) -> [Run] {
        var failed = todayRuns.filter { RunOutcomeDisplay.isFailure($0.status) }
        func add(_ run: Run) {
            if !failed.contains(where: { $0.id == run.id }) { failed.append(run) }
        }
        if let last, RunOutcomeDisplay.isFailure(last.status) { add(last) }
        let cutoff = now.addingTimeInterval(-36 * 3600)
        if let overnight = runs.first(where: { $0.type == .dreaming && $0.startedAt >= cutoff }),
           [.failure, .timeout, .orphaned].contains(overnight.status) {
            add(overnight)
        }
        return failed.sorted { $0.startedAt > $1.startedAt }
    }

    /// A usage limit, a busy login, the network, a busy folder: the next run
    /// tries again and the owner has nothing to do.
    private static func clearsByItself(_ run: Run) -> Bool {
        RunOutcomeDisplay.failureClass(run).map(Problem.isSoftFailureClass) ?? false
    }

    // MARK: - Words

    /// "Morning briefing failed at 8:01 AM (Took too long)".
    private static func failure(_ run: Run, at: (Date) -> String) -> String {
        if run.status == .orphaned {
            return "\(run.displayName) started at \(at(run.startedAt)) and didn't finish"
        }
        // The reason keeps its own capitals: it can start with a name.
        let reason = RunOutcomeDisplay.failureReason(run).map { " (\($0))" } ?? ""
        return "\(run.displayName) failed at \(at(run.startedAt))\(reason)"
    }

    /// "Last run: Morning briefing at 8:02 AM." Empty when nothing has run.
    private static func lastRunClause(_ last: Run?, at: (Date) -> String) -> String {
        guard let last else { return "" }
        if let reason = last.status.skipReason {
            return "Last run: \(last.displayName), skipped at \(at(last.startedAt)) (\(lowerFirst(reason)))."
        }
        return "Last run: \(last.displayName) at \(at(last.endedAt ?? last.startedAt))."
    }

    /// A time of day in the reader's own zone, with the day when it isn't
    /// today: "8:01 AM", "7:00 AM tomorrow", "10:03 PM yesterday",
    /// "8:00 AM on Monday, Nov 16".
    static func clock(_ date: Date, now: Date, calendar: Calendar = .current, locale: Locale = .current) -> String {
        let base = Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
        let time = date.formatted(base.hour().minute())
        if calendar.isDate(date, inSameDayAs: now) { return time }
        if let tomorrow = calendar.date(byAdding: .day, value: 1, to: now), calendar.isDate(date, inSameDayAs: tomorrow) {
            return "\(time) tomorrow"
        }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: now),
           calendar.isDate(date, inSameDayAs: yesterday) {
            return "\(time) yesterday"
        }
        return "\(time) on \(date.formatted(base.weekday(.wide).month(.abbreviated).day()))"
    }

    private static func parse(_ raw: String?) -> Date? {
        guard let raw else { return nil }
        return RunLedgerTime.parse(raw) ?? ISO8601DateFormatter().date(from: raw)
    }

    private static func stripped(_ text: String) -> String {
        var out = text.trimmingCharacters(in: .whitespaces)
        while out.hasSuffix(".") { out.removeLast() }
        return out
    }

    private static func lowerFirst(_ text: String) -> String {
        text.prefix(1).lowercased() + text.dropFirst()
    }

    private static func joined(_ parts: String...) -> String {
        parts.filter { !$0.isEmpty }.joined(separator: " ")
    }
}
