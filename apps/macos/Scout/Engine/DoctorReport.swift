import Foundation

/// `scoutctl bootstrap doctor` result. Engines ≥ 0.10.0 emit JSON (`--json`);
/// older adopted engines print `severity: …` / `warning: …` / `error: …`
/// lines, which the app still understands so adoption works before upgrade.
nonisolated struct DoctorReport: Equatable, Sendable, Decodable {
    nonisolated enum Severity: String, Decodable, Sendable { case green, yellow, red }
    let severity: Severity
    let errors: [String]
    let warnings: [String]
    /// The run-health block (engines that emit `run_health`); nil for older
    /// engines, legacy text, a missing vault, or a block this app can't read.
    let runHealth: RunHealth?
    /// Informational lines (write protection, privacy checks, sign-in, …);
    /// empty for engines that don't emit them.
    let notes: [String]
    /// Warnings that stand for many files of one kind (UI audit R1, engine #505):
    /// each `summary` is one of `warnings`, verbatim. Empty for older engines.
    let warningGroups: [WarningGroup]
    /// Every warning ranked by risk, open or reviewed by the owner (UI audit R13). A reviewed
    /// one is in neither `warnings` nor `warningGroups`. Empty for older engines.
    let warningTriage: [TriageEntry]
    /// One entry per error, warning and note line, with its stable check id, the group it
    /// belongs to and its action (Health groups, step 1). nil for older engines; an entry this
    /// build can't read is left out, and its line still shows.
    let items: [DoctorItem]?

    /// One doctor line, classified by the engine. A warning's `id` is its `warning_triage` id.
    nonisolated struct DoctorItem: Equatable, Sendable, Decodable {
        nonisolated struct Review: Equatable, Sendable, Decodable {
            let reviewable: Bool
            let fingerprint: String?
            let reviewedAt: Date?

            private enum CodingKeys: String, CodingKey { case reviewable, fingerprint, reviewedAt = "reviewed_at" }

            init(reviewable: Bool, fingerprint: String?, reviewedAt: Date? = nil) {
                self.reviewable = reviewable; self.fingerprint = fingerprint; self.reviewedAt = reviewedAt
            }

            init(from decoder: Decoder) throws {
                let c = try decoder.container(keyedBy: CodingKeys.self)
                reviewable = (try? c.decodeIfPresent(Bool.self, forKey: .reviewable)) ?? false
                fingerprint = try? c.decodeIfPresent(String.self, forKey: .fingerprint)
                reviewedAt = RunLedgerTime.parse(try? c.decodeIfPresent(String.self, forKey: .reviewedAt))
            }
        }

        let id: String
        let check: String?
        let group: String?
        let severity: String?
        let action: HealthAction?
        /// The line, verbatim as it is in `errors`, `warnings` or `notes`.
        let text: String
        let items: [String]
        /// `error`, `warning` or `note`.
        let source: String
        let review: Review?
        /// The run-health check that already reports the same condition (spec §4.6.1), e.g.
        /// `gates.probe_unsafe`: the line is shown once, as that finding. nil when nothing covers it,
        /// and from an older engine that sends no `covered_by`.
        let coveredBy: String?

        private enum CodingKeys: String, CodingKey {
            case id, check, group, severity, action, text, items, source, review, coveredBy = "covered_by"
        }

        init(id: String, check: String? = nil, group: String? = nil, severity: String? = nil, action: HealthAction? = nil,
             text: String, items: [String] = [], source: String, review: Review? = nil, coveredBy: String? = nil) {
            self.id = id; self.check = check; self.group = group; self.severity = severity; self.action = action
            self.text = text; self.items = items; self.source = source; self.review = review; self.coveredBy = coveredBy
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            text = try c.decode(String.self, forKey: .text)
            source = try c.decode(String.self, forKey: .source)
            check = try? c.decodeIfPresent(String.self, forKey: .check)
            group = try? c.decodeIfPresent(String.self, forKey: .group)
            severity = try? c.decodeIfPresent(String.self, forKey: .severity)
            action = try? c.decodeIfPresent(HealthAction.self, forKey: .action)
            items = (try? c.decodeIfPresent([String].self, forKey: .items)) ?? []
            review = try? c.decodeIfPresent(Review.self, forKey: .review)
            coveredBy = (try? c.decodeIfPresent(String.self, forKey: .coveredBy)).flatMap { $0.isEmpty ? nil : $0 }
        }
    }

    nonisolated struct WarningGroup: Equatable, Sendable, Decodable {
        /// e.g. `privacy.script-raw-kb-read`.
        let kind: String
        let summary: String
        /// The files the warning stands for (vault-relative).
        let items: [String]
    }

    /// How much a warning matters: high (privacy or run protection; a script that could send
    /// what it reads), medium, or low (a checker whose output stays in the vault).
    nonisolated enum Risk: Int, Comparable, Sendable, CaseIterable {
        case high, medium, low
        static func < (a: Risk, b: Risk) -> Bool { a.rawValue < b.rawValue }
        /// A risk this build doesn't know ranks as medium: shown, never buried.
        init(engine raw: String) {
            switch raw {
            case "high": self = .high
            case "low": self = .low
            default: self = .medium
            }
        }
        var title: String {
            switch self {
            case .high: return "High risk"
            case .medium: return "Medium risk"
            case .low: return "Low risk"
            }
        }
    }

    /// One row of `warning_triage` (engine `scout/doctor_triage.py`).
    nonisolated struct TriageEntry: Equatable, Sendable, Decodable {
        /// What `scoutctl bootstrap review-warning` takes.
        let id: String
        let kind: String
        let risk: Risk
        /// Why it has that risk, in the engine's words; nil when there's nothing to add.
        let reason: String?
        /// The warning's text, verbatim as it is (or was) in `warnings`.
        let summary: String
        let items: [String]
        /// What a review holds: the warning's files or text as the owner saw them.
        let fingerprint: String
        /// When the owner marked it reviewed; nil while it is open.
        let reviewedAt: Date?
        /// False for a warning about run protection itself (a privacy-check count, write protection):
        /// the engine never lets a review hide it. A missing key reads as false.
        let reviewable: Bool

        private enum CodingKeys: String, CodingKey {
            case id, kind, risk, reason, summary, items, fingerprint, reviewable, reviewedAt = "reviewed_at"
        }

        init(id: String, kind: String, risk: Risk, reason: String? = nil, summary: String, items: [String] = [],
             fingerprint: String, reviewedAt: Date? = nil, reviewable: Bool = true) {
            self.id = id; self.kind = kind; self.risk = risk; self.reason = reason; self.summary = summary
            self.items = items; self.fingerprint = fingerprint; self.reviewedAt = reviewedAt
            self.reviewable = reviewable
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            kind = (try? c.decodeIfPresent(String.self, forKey: .kind)) ?? ""
            risk = Risk(engine: (try? c.decodeIfPresent(String.self, forKey: .risk)) ?? "")
            reason = try? c.decodeIfPresent(String.self, forKey: .reason)
            summary = try c.decode(String.self, forKey: .summary)
            items = (try? c.decodeIfPresent([String].self, forKey: .items)) ?? []
            fingerprint = try c.decode(String.self, forKey: .fingerprint)
            reviewedAt = RunLedgerTime.parse(try? c.decodeIfPresent(String.self, forKey: .reviewedAt))
            reviewable = (try? c.decodeIfPresent(Bool.self, forKey: .reviewable)) ?? false
        }
    }

    init(severity: Severity, errors: [String], warnings: [String], runHealth: RunHealth? = nil, notes: [String] = [],
         warningGroups: [WarningGroup] = [], warningTriage: [TriageEntry] = [], items: [DoctorItem]? = nil) {
        self.severity = severity; self.errors = errors; self.warnings = warnings; self.runHealth = runHealth
        self.notes = notes; self.warningGroups = warningGroups; self.warningTriage = warningTriage
        self.items = items
    }

    private enum CodingKeys: String, CodingKey {
        case severity, errors, warnings, notes, items, runHealth = "run_health", warningGroups = "warning_groups"
        case warningTriage = "warning_triage"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        severity = try c.decode(Severity.self, forKey: .severity)
        errors = try c.decode([String].self, forKey: .errors)
        warnings = try c.decode([String].self, forKey: .warnings)
        // A run_health this build can't decode (a future severity, a changed
        // shape) costs only that block — never the install health beside it.
        runHealth = try? c.decodeIfPresent(RunHealth.self, forKey: .runHealth)
        notes = (try? c.decodeIfPresent([String].self, forKey: .notes)) ?? []
        // Like run_health: a groups block this build can't read costs only the grouping.
        warningGroups = (try? c.decodeIfPresent([WarningGroup].self, forKey: .warningGroups)) ?? []
        // One entry this build can't read costs that entry only: its warning still shows, unranked.
        let triage = (try? c.decodeIfPresent([LossyTriage].self, forKey: .warningTriage)) ?? []
        warningTriage = triage.compactMap(\.value)
        // The same: an item this build can't read costs that item; its line still shows, by the old rules.
        items = (try? c.decodeIfPresent([LossyItem].self, forKey: .items))?.compactMap(\.value)
    }

    /// The engine's item for a line: a warning by its open triage id, any line by its text.
    func item(_ source: String, _ text: String, id: String? = nil) -> DoctorItem? {
        let items = self.items ?? []
        if let id, let hit = items.first(where: { $0.id == id }) { return hit }
        return items.first { $0.source == source && $0.text == text }
    }

    /// Whether the run health a surface shows already reports this line's condition (spec §4.6.1):
    /// the item's `covered_by` names a check among `shown` (`RunHealth.checks`). Then the line is no
    /// card and no count of its own, only the finding. The doctor saying so is not enough: when the
    /// surface's run health lacks that finding (a ledger that failed to load or lags), the line shows.
    /// A line with no item (an older engine) is never covered.
    func isCovered(_ source: String, _ text: String, shown: Set<String>) -> Bool {
        let id = source == "warning" ? warningTriage.first { $0.summary == text && $0.reviewedAt == nil }?.id : nil
        return item(source, text, id: id)?.coveredBy.map(shown.contains) ?? false
    }

    /// The errors and warnings that are the owner's to see beside the doctor's own run health: those
    /// it doesn't already report.
    var openErrors: [String] { errors.filter { !isCovered("error", $0, shown: RunHealth.checks(runHealth)) } }
    var openWarnings: [String] { warnings.filter { !isCovered("warning", $0, shown: RunHealth.checks(runHealth)) } }

    private nonisolated struct LossyTriage: Decodable, Sendable {
        let value: TriageEntry?
        init(from decoder: Decoder) throws { value = try? TriageEntry(from: decoder) }
    }

    private nonisolated struct LossyItem: Decodable, Sendable {
        let value: DoctorItem?
        init(from decoder: Decoder) throws { value = try? DoctorItem(from: decoder) }
    }

    /// JSON is read from `stdout` only. The legacy text form is split across
    /// both streams — the engine prints `severity:` / `warning:` lines to
    /// stdout but every `error:` line to stderr (`typer.echo(..., err=True)`)
    /// — so the text fallback reads stdout's lines, then stderr's.
    static func parse(stdout: Data, stderr: Data) -> DoctorReport? {
        if let json = try? JSONDecoder().decode(DoctorReport.self, from: stdout) { return json }
        guard let text = String(data: stdout, encoding: .utf8) else { return nil }
        let errText = String(decoding: stderr, as: UTF8.self)
        var severity: Severity?
        var errors: [String] = [], warnings: [String] = []
        for raw in text.split(separator: "\n") + errText.split(separator: "\n") {
            let line = raw.trimmingCharacters(in: .whitespaces)
            if line.hasPrefix("severity: ") { severity = Severity(rawValue: String(line.dropFirst("severity: ".count))) }
            else if line.hasPrefix("warning: ") { warnings.append(String(line.dropFirst("warning: ".count))) }
            else if line.hasPrefix("error: ") { errors.append(String(line.dropFirst("error: ".count))) }
        }
        guard let severity else { return nil }
        return DoctorReport(severity: severity, errors: errors, warnings: warnings)
    }
}

/// `run_health` from `scoutctl bootstrap doctor --json` (spec §4.3): are the
/// scheduled runs themselves healthy, as distinct from the install. Unknown
/// keys are ignored; `findings[].severity` stays a string so a new value
/// (beyond yellow/red/note) never fails the decode.
nonisolated struct RunHealth: Equatable, Sendable, Decodable {
    nonisolated struct Finding: Equatable, Sendable, Decodable {
        let id: String
        let severity: String
        let since: String?
        let summary: String
        let fix: String
        let source: String
        /// The failing run's own error line, verbatim (#445); engines before it omit the key.
        let detail: String?
        /// Absolute path of that run's log, when it is still on disk.
        let log: String?
        /// When a `runs.paused` usage limit lifts, ISO-8601 UTC.
        let until: String?
        /// A stable code for why, where the app words a finding by its cause rather than its kind
        /// (`health.Finding.cause`): `asleep_skip` for a Skip schedule's runs dropped because the Mac was
        /// asleep. nil for most findings, and from engines before it.
        let cause: String?
        /// The id's family, the part before the first ":" (`slot.stale`). nil from older engines.
        let check: String?
        /// Who has to act (`HealthGroup`): broken, waiting, fix, guarded or fyi. nil from older engines.
        let group: String?
        /// The fix, as a verb the app maps to a button; nil when there is none or from older engines.
        let action: HealthAction?

        init(id: String, severity: String, since: String?, summary: String, fix: String, source: String,
             detail: String? = nil, log: String? = nil, until: String? = nil, cause: String? = nil,
             check: String? = nil, group: String? = nil, action: HealthAction? = nil) {
            self.id = id; self.severity = severity; self.since = since; self.summary = summary; self.fix = fix
            self.source = source; self.detail = detail; self.log = log; self.until = until; self.cause = cause
            self.check = check; self.group = group; self.action = action
        }

        private enum CodingKeys: String, CodingKey {
            case id, severity, since, summary, fix, source, detail, log, until, cause, check, group, action
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            id = try c.decode(String.self, forKey: .id)
            severity = try c.decode(String.self, forKey: .severity)
            since = try c.decodeIfPresent(String.self, forKey: .since)
            summary = try c.decode(String.self, forKey: .summary)
            fix = try c.decode(String.self, forKey: .fix)
            source = try c.decode(String.self, forKey: .source)
            detail = try c.decodeIfPresent(String.self, forKey: .detail)
            log = try c.decodeIfPresent(String.self, forKey: .log)
            until = try c.decodeIfPresent(String.self, forKey: .until)
            cause = try c.decodeIfPresent(String.self, forKey: .cause)
            // New keys: one this build can't read costs only itself, never the finding.
            check = try? c.decodeIfPresent(String.self, forKey: .check)
            group = try? c.decodeIfPresent(String.self, forKey: .group)
            action = try? c.decodeIfPresent(HealthAction.self, forKey: .action)
        }
    }
    nonisolated struct SlotStatus: Equatable, Sendable, Decodable {
        let key: String
        let type: String
        /// The newer of the slot's last dispatch and last session end — shown as "last ran".
        let lastFire: String?
        private enum CodingKeys: String, CodingKey { case key, type, lastFire = "last_fire" }
    }

    let severity: DoctorReport.Severity
    let evaluatedAt: String
    let lastOkAt: String?
    let findings: [Finding]
    let slots: [SlotStatus]

    private enum CodingKeys: String, CodingKey {
        case severity, findings, slots
        case evaluatedAt = "evaluated_at", lastOkAt = "last_ok_at"
    }

    /// The first finding worth showing; `note`s are informational.
    var firstActionable: Finding? { findings.first { $0.severity != "note" } }

    /// The checks these findings report: each finding's `check`, else its id up to the first ":".
    /// Empty with no run health at all.
    static func checks(_ health: RunHealth?) -> Set<String> {
        Set((health?.findings ?? []).map { $0.check ?? String($0.id.prefix { $0 != ":" }) })
    }
}

/// What fixes a Health item, as the engine names it: a verb (`review_inbox`, `sign_in`, `update_scout`, …)
/// and what it acts on (an inbox key, a schedule, a Settings card). The app maps a kind it knows to one of
/// its own buttons and never runs a command it was sent; a kind it doesn't know gets today's button.
nonisolated struct HealthAction: Equatable, Sendable, Decodable {
    let kind: String
    let target: String?

    init(kind: String, target: String? = nil) { self.kind = kind; self.target = target }

    private enum CodingKeys: String, CodingKey { case kind, target }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = try c.decode(String.self, forKey: .kind)
        target = try? c.decodeIfPresent(String.self, forKey: .target)
    }
}
