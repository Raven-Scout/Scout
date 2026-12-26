import Foundation

/// One list of what's wrong with Scout, sorted into the five Health groups (`HealthGroup`), and one
/// headline for it, shared by every health surface: the Health page, Settings ▸ Engine, the Doctor
/// window and the menu bar (UI audit R1, Health groups step 1). They used to tell three stories
/// ("Nothing needs fixing", "35 warnings", an amber "Ready" with no reason) from the same doctor report.
///
/// Warnings the engine groups (`warning_groups`, #505) are one issue each,
/// with their files behind a disclosure, so 34 scripts that read the
/// knowledge base the same way count once, not 34 times.
///
/// The engine ranks its warnings by risk (`warning_triage`, UI audit R13): warnings
/// list high risk first, and each carries what the owner needs to mark it reviewed.
/// A reviewed warning is in `reviewed`, never in `issues` or any count.
nonisolated struct HealthSummary: Equatable, Sendable {
    /// How loud the engine was about an item: an error or red finding, a warning, a note.
    nonisolated enum Severity: Int, CaseIterable, Comparable, Sendable {
        case problem, warning, note
        static func < (a: Self, b: Self) -> Bool { a.rawValue < b.rawValue }

        /// A run-health finding's severity; one this build doesn't know is a warning, shown, not hidden.
        init(engine: String) {
            switch engine {
            case "red": self = .problem
            case "note": self = .note
            default: self = .warning
            }
        }
    }

    nonisolated struct Issue: Equatable, Sendable, Identifiable {
        nonisolated enum Source: Equatable, Sendable { case runs, install }

        let id: String
        let severity: Severity
        let source: Source
        /// One line, in the owner's words where the engine gives them.
        let title: String
        var fix: String? = nil
        /// A failed run's own error line.
        var detail: String? = nil
        /// The run's log, as the engine wrote it (absolute, or vault-relative from `scoutctl runs`).
        var log: String? = nil
        /// The files a grouped warning stands for.
        var items: [String] = []
        /// When a run-health finding began, ISO-8601.
        var since: String? = nil
        /// The engine's risk for an install warning; nil for anything else or an older engine.
        var risk: DoctorReport.Risk? = nil
        /// Why it has that risk.
        var riskReason: String? = nil
        /// What marking it reviewed (or showing it again) takes; nil when it can't be reviewed.
        var review: Review? = nil
        /// When the owner reviewed it (only in `reviewed`).
        var reviewedAt: Date? = nil
        /// Who has to act.
        var group: HealthGroup = .waiting
        /// The engine's stable check id; nil from an older engine.
        var check: String? = nil
        /// The engine's fix, as a verb (`HealthPlainWords.action`).
        var action: HealthAction? = nil
        /// The run-health finding this issue is, for the page's card and its words.
        var finding: RunHealth.Finding? = nil
        /// The kind an install line is worded by (`HealthPlainWords.issueKind`); nil when no table knows it.
        var kind: String? = nil
    }

    /// The warning `scoutctl bootstrap review-warning` acts on, at the fingerprint the owner saw.
    nonisolated struct Review: Equatable, Sendable, Hashable {
        let id: String
        let fingerprint: String
    }

    /// Every item by group (broken first); within a group, scheduled runs before the install,
    /// and install warnings highest risk first.
    let issues: [Issue]
    /// Warnings the owner marked reviewed, highest risk first. They count for nothing.
    let reviewed: [Issue]

    /// `runHealth` defaults to the doctor's own block; the Health page passes the run
    /// ledger's, evaluated by the same engine code a moment later, and its rows (`runs`).
    init(doctor: DoctorReport?, runHealth: RunHealth?? = nil, runs: [RunLedgerEntry] = [], now: Date = Date()) {
        var issues: [Issue] = []
        let findings = (runHealth ?? doctor?.runHealth)?.findings ?? []
        for (i, f) in findings.enumerated() {
            var issue = Issue(id: "\(f.id).\(i)", severity: Severity(engine: f.severity), source: .runs, title: f.summary,
                              fix: f.fix.isEmpty ? nil : f.fix, detail: f.detail, log: f.log, since: f.since)
            issue.group = HealthGroup.of(f, runs: runs, now: now)
            issue.check = f.check
            issue.action = f.action
            issue.finding = f
            issues.append(issue)
        }
        /// The engine's item for a line: a warning by its triage id, any line by its text.
        func item(_ source: String, _ text: String, id: String? = nil) -> DoctorReport.DoctorItem? {
            doctor?.item(source, text, id: id)
        }
        /// An install line's kind, group, check and action, from its item when the engine sent one.
        func classified(_ issue: Issue, _ item: DoctorReport.DoctorItem?, engineID: String?, text: String) -> Issue {
            var issue = issue
            issue.kind = HealthPlainWords.issueKind(engineID: engineID, check: item?.check, text: text)
            issue.group = HealthGroup.resolve(engine: item?.group, kind: issue.kind ?? engineID ?? "", severity: issue.severity)
            issue.check = item?.check
            issue.action = item?.action
            return issue
        }

        // A line the run health shown here already reports (its item's `covered_by` is one of these
        // findings' checks, spec §4.6.1) is shown once, as the finding: never a card, a count or a
        // headline of its own. Without that finding here (no run health, a ledger that lags) the line
        // shows. Its index stays its id.
        let shown = RunHealth.checks(runHealth ?? doctor?.runHealth)
        func covered(_ item: DoctorReport.DoctorItem?) -> Bool { item?.coveredBy.map(shown.contains) ?? false }
        for (i, text) in (doctor?.errors ?? []).enumerated() where !covered(item("error", text)) {
            let issue = Issue(id: "error.\(i)", severity: .problem, source: .install, title: text)
            issues.append(classified(issue, item("error", text), engineID: nil, text: text))
        }
        let groups = Dictionary((doctor?.warningGroups ?? []).map { ($0.summary, $0) }, uniquingKeysWith: { a, _ in a })
        let triage = doctor?.warningTriage ?? []
        let open = Dictionary(triage.filter { $0.reviewedAt == nil }.map { ($0.summary, $0) },
                              uniquingKeysWith: { a, _ in a })
        for (i, text) in (doctor?.warnings ?? []).enumerated()
        where !covered(item("warning", text, id: open[text]?.id)) {
            var issue: Issue
            var engineID: String?
            if let entry = open[text] {
                issue = Self.issue(kind: entry.kind, summary: text, items: entry.items, id: "warning.\(i)")
                issue.risk = entry.risk
                issue.riskReason = entry.reason
                // A run-protection warning can't be reviewed: no button for it.
                issue.review = entry.reviewable ? Review(id: entry.id, fingerprint: entry.fingerprint) : nil
                engineID = entry.id
            } else if let group = groups[text] {
                issue = Self.issue(for: group, id: "warning.\(i)")
                engineID = group.kind
            } else {
                issue = Issue(id: "warning.\(i)", severity: .warning, source: .install, title: text)
            }
            issues.append(classified(issue, item("warning", text, id: open[text]?.id), engineID: engineID, text: text))
        }
        for (i, text) in (doctor?.notes ?? []).enumerated() where !covered(item("note", text)) {
            let issue = Issue(id: "note.\(i)", severity: .note, source: .install, title: text)
            issues.append(classified(issue, item("note", text), engineID: nil, text: text))
        }
        let order: (Issue.Source) -> Int = { $0 == .runs ? 0 : 1 }
        let rank: (Issue) -> Int = { ($0.risk ?? .medium).rawValue }
        self.issues = issues.enumerated().sorted { a, b in
            (a.element.group.rawValue, order(a.element.source), rank(a.element), a.offset)
                < (b.element.group.rawValue, order(b.element.source), rank(b.element), b.offset)
        }.map(\.element)
        self.reviewed = triage.enumerated().compactMap { i, entry in
            guard let at = entry.reviewedAt, !covered(item("warning", entry.summary, id: entry.id)) else { return nil }
            var issue = Self.issue(kind: entry.kind, summary: entry.summary, items: entry.items, id: "reviewed.\(i)")
            issue.risk = entry.risk
            issue.riskReason = entry.reason
            issue.review = Review(id: entry.id, fingerprint: entry.fingerprint)
            issue.reviewedAt = at
            issue = classified(issue, item("warning", entry.summary, id: entry.id), engineID: entry.id, text: entry.summary)
            return issue
        }
    }

    // MARK: Counts and the headline

    /// How many cards `group` holds on the Health page: its items, with those about one event
    /// counted once (`HealthPanelModel.merged`), so every surface counts what the page shows.
    func count(_ group: HealthGroup) -> Int {
        HealthPanelModel.merged(issues.filter { $0.group == group }.map(Self.card)).count
    }

    /// Issues of one severity, for the Doctor window, which lists the engine's own words by severity.
    func issues(_ severity: Severity, from source: Issue.Source? = nil) -> [Issue] {
        issues.filter { $0.severity == severity && (source == nil || $0.source == source) }
    }

    /// Red while something is broken, amber while something waits for the owner or has a quick fix.
    var severity: DoctorReport.Severity {
        count(.broken) > 0 ? .red : count(.waiting) + count(.fix) > 0 ? .yellow : .green
    }

    /// The page's card for an issue: its finding, or the install line under its kind.
    static func card(_ issue: Issue) -> HealthPanelModel.Card {
        issue.finding.map { .finding($0) } ?? .issue(issue, kind: issue.kind)
    }

    /// An issue's title as its Health card words it.
    static func plainTitle(_ issue: Issue) -> String {
        HealthPlainWords.words(for: card(issue), context: .init(group: issue.group)).title
    }

    /// The one sentence saying why: the first counted item, in its card's words. Notes and the
    /// folded groups never give the reason.
    var reason: String? { issues.first { !$0.group.isFolded }.map(Self.plainTitle) }

    /// The one line every health surface leads with (spec §4.1).
    var headline: String {
        Self.headline(broken: issues.first { $0.group == .broken }.map(Self.plainTitle),
                      waiting: count(.waiting), fixes: count(.fix))
    }

    /// "Scout isn't working: …", else "2 things wait for you · 1 quick fix", else
    /// "Scout is running · 1 quick fix", else "Scout is running normally". Never a count of notes.
    static func headline(broken: String?, waiting: Int, fixes: Int) -> String {
        if let broken { return "Scout isn't working: \(broken)" }
        let quick = fixes > 0 ? PlainText.count(fixes, "quick fix", "quick fixes") : nil
        if waiting > 0 {
            let lead = "\(PlainText.count(waiting, "thing")) \(waiting == 1 ? "waits" : "wait") for you"
            return [lead, quick].compactMap { $0 }.joined(separator: " · ")
        }
        if let quick { return "Scout is running · \(quick)" }
        return "Scout is running normally"
    }

    /// The menu bar's "Ready" with what waits: "Ready · 2 wait for you", else "Ready · 1 quick fix";
    /// nil when nothing is counted.
    var readyTitle: String? {
        let waiting = count(.waiting), fixes = count(.fix)
        if waiting > 0 { return "Ready · \(waiting) \(waiting == 1 ? "waits" : "wait") for you" }
        if fixes > 0 { return "Ready · \(PlainText.count(fixes, "quick fix", "quick fixes"))" }
        return nil
    }

    /// The colour for a headline, the same red / amber / green every surface uses.
    var tone: ScoutStatus.Tone { Self.tone(severity) }

    /// The colour for a verdict, the same red / amber / green every surface uses.
    static func tone(_ severity: DoctorReport.Severity) -> ScoutStatus.Tone {
        switch severity {
        case .red: .err
        case .yellow: .warn
        case .green: .ok
        }
    }

    /// The worse of the engine's own severity and the issues'.
    func overall(doctor: DoctorReport.Severity?) -> DoctorReport.Severity {
        guard let doctor else { return severity }
        return doctor.rank >= severity.rank ? doctor : severity
    }

    // MARK: Grouped warnings

    /// A group the app knows gets a short title and its fix; any other keeps the engine's text.
    static func issue(for group: DoctorReport.WarningGroup, id: String) -> Issue {
        issue(kind: group.kind, summary: group.summary, items: group.items, id: id)
    }

    /// A privacy warning the app knows (grouped, or one file of a kind) gets a short title and its
    /// fix; any other keeps the engine's text. The risk chip says how much it matters (R13).
    static func issue(kind: String, summary: String, items: [String], id: String) -> Issue {
        let n = items.count
        let title: String, fix: String?
        switch kind {
        case "privacy.script-raw-kb-read":
            title = "\(n) script\(n == 1 ? "" : "s") in your Scout folder \(n == 1 ? "reads" : "read") the knowledge base directly, without Scout's privacy labels"
            fix = "Have each read through `scoutctl kb files` and `scoutctl kb read`, so a private note never reaches a shared channel."
        case "privacy.script-raw-kb-read.internal":
            title = "\(n) script\(n == 1 ? "" : "s") in your Scout folder \(n == 1 ? "reads" : "read") the knowledge base directly, but \(n == 1 ? "mentions" : "mention") no way to send what \(n == 1 ? "it reads" : "they read")"
            fix = "Check \(n == 1 ? "it only feeds" : "they only feed") checks inside your Scout folder, then mark this reviewed. Or have \(n == 1 ? "it" : "them") read through `scoutctl kb files`."
        case "privacy.runner-no-reader":
            title = "\(n) run script\(n == 1 ? "" : "s") in your Scout folder \(n == 1 ? "doesn't" : "don't") mark their reads as unattended"
            fix = "Add `export SCOUT_DATA_DIR=\"<your Scout folder>\"`, `export SCOUT_MODE=\"<run-name>\"` and `export SCOUT_READER=autonomous` to each before it starts Claude."
        default:
            title = summary
            fix = nil
        }
        return Issue(id: id, severity: .warning, source: .install, title: title, fix: fix, items: items)
    }
}

extension DoctorReport.Severity {
    /// green < yellow < red, so two verdicts can be compared.
    nonisolated var rank: Int {
        switch self {
        case .green: 0
        case .yellow: 1
        case .red: 2
        }
    }
}
