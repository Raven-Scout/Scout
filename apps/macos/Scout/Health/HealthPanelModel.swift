import Foundation

/// Everything the Health page shows, worked out from the run ledger and the
/// doctor's notes. Pure, so it is tested without a view.
nonisolated struct HealthPanelModel: Equatable, Sendable {
    nonisolated struct FindingGroup: Equatable, Sendable, Identifiable {
        let group: RunOutcomeDisplay.Group
        let findings: [RunHealth.Finding]
        var id: Int { group.rawValue }
    }

    /// One line per run, already in the owner's words.
    nonisolated struct RunLine: Equatable, Sendable, Identifiable {
        let id: String
        let title: String
        let finished: Date
        let outcome: String
        let reason: String?
        /// What to do, for a run that needs the owner (from its `Problem`).
        let fix: String?
        /// "6 min", "1 h 30 min"; nil when the row has no length (a skip).
        let length: String?
        /// "Claude Code · sonnet"; nil when the row names neither.
        let agent: String?
        let protection: String?
        let integrity: String?
        let tone: Tone
        /// The run's log file name under `.scout-logs/`.
        let log: String?
        let resetsAt: Date?
        /// The run's failure class: a run that couldn't sign in offers the sign-in that fixes it
        /// (`ClaudeSignIn.signInFlow(failureClass:mode:)`), none for `auth_race`.
        var failureClass: String? = nil
    }

    enum Tone: Equatable, Sendable { case ok, skipped, warning, problem }

    /// One card on the page: a run-health finding, one of the engine's own problems and warnings
    /// (with the kind it is worded and grouped by, `HealthPlainWords.issueKind`), or several of
    /// those that are about one event.
    nonisolated enum Card: Equatable, Sendable, Identifiable {
        case finding(RunHealth.Finding)
        case issue(HealthSummary.Issue, kind: String? = nil)
        case merged(Merge, [Card])

        var id: String {
            switch self {
            case .finding(let finding): "finding:\(finding.id)"
            case .issue(let issue, _): "issue:\(issue.id)"
            case .merged(let merge, _): "merged:\(merge.rawValue)"
            }
        }

        /// Broken until the owner acts: a red finding, or an engine error.
        var isProblem: Bool {
            switch self {
            case .finding(let finding): finding.severity == "red"
            case .issue(let issue, _): issue.severity == .problem
            case .merged(_, let parts): parts.contains(where: \.isProblem)
            }
        }

        /// The engine's kind for the card: a finding's id before any ":", an engine warning's kind.
        /// nil for a merged card, and for a warning the engine gave no id.
        var kind: String? {
            switch self {
            case .finding(let finding): HealthPlainWords.kind(finding.id)
            case .issue(_, let kind): kind
            case .merged: nil
            }
        }

        /// The findings and warnings the card stands for: itself, or a merged card's parts.
        var parts: [Card] {
            if case .merged(_, let parts) = self { return parts }
            return [self]
        }
    }

    /// Cards that are about one event and are shown as one. Each names the engine kinds it joins;
    /// only cards the page has already put in the same group are joined.
    nonisolated enum Merge: String, CaseIterable, Sendable {
        /// A usage-limit pause and the runs the same limit stopped before it.
        case pause
        /// Scout's own code: a change waiting for review and attempts to send one that were stopped.
        case ownCode
        /// Runs that ended without recording how.
        case unrecorded
        /// Helper scripts that read notes without privacy labels, whatever their risk.
        case scripts

        var kinds: [String] {
            switch self {
            case .pause: [HealthVerdict.pausedFindingID, "runs.recurring"]
            case .ownCode: ["engine.review_pending", "engine.push_refused"]
            case .unrecorded: ["slot.fired_silent"]
            case .scripts: ["privacy.script-raw-kb-read", "privacy.script-raw-kb-read.internal"]
            }
        }

        /// Whether a card of each kind has to be there (two different findings about one event),
        /// or any two cards of these kinds will do (the same finding, raised more than once).
        var needsEveryKind: Bool {
            switch self {
            case .pause, .ownCode: true
            case .unrecorded, .scripts: false
            }
        }
    }

    /// The cards of one group, in the order the page lists them.
    nonisolated struct CardGroup: Equatable, Sendable, Identifiable {
        let group: HealthGroup
        let cards: [Card]
        var id: Int { group.rawValue }
    }

    enum Filter: String, CaseIterable, Identifiable, Sendable {
        case all, problems
        var id: String { rawValue }
        var title: String { self == .all ? "All runs" : "Needs attention" }
    }

    /// The sentence at the top of the page.
    let verdict: HealthVerdict
    /// Every card, sorted by who has to act (`HealthGroup`): run findings worst first, then the
    /// engine's own. A group with no cards is left out.
    let cardGroups: [CardGroup]
    let severity: DoctorReport.Severity?
    let headline: String
    let summary: String
    /// Red and yellow findings, worst first (notes go in `everythingElse`).
    let groups: [FindingGroup]
    /// The engine's own problems and warnings (doctor install checks), grouped by kind,
    /// so the page lists what Settings counts (UI audit R1).
    let engineIssues: [HealthSummary.Issue]
    /// Engine warnings the owner marked reviewed (UI audit R13): listed apart, counted nowhere.
    let reviewedIssues: [HealthSummary.Issue]
    /// The same, as cards the page words like any other.
    let reviewedCards: [Card]
    /// Run-health notes, then the doctor's informational notes.
    let everythingElse: [String]
    let runs: [RunLine]

    /// `doctor` adds the engine's own warnings and its notes; the run findings come from the ledger.
    /// `doctorError` is why the engine's own check has no report (nil while it simply hasn't answered).
    init(ledger: RunLedger?, doctor: DoctorReport? = nil, doctorError: String? = nil, filter: Filter = .all,
         now: Date = Date()) {
        let health = ledger?.health
        let shared = HealthSummary(doctor: doctor, runHealth: .some(health))
        severity = health.map { _ in shared.severity }
        headline = Self.headline(runs: health?.severity, shared: shared)
        let findings = health?.findings ?? []
        var grouped: [RunOutcomeDisplay.Group: [RunHealth.Finding]] = [:]
        for finding in findings { grouped[.init(severity: finding.severity), default: []].append(finding) }
        groups = [RunOutcomeDisplay.Group.red, .yellow].compactMap { g in
            grouped[g].map { FindingGroup(group: g, findings: $0) }
        }
        engineIssues = shared.issues.filter { $0.source == .install && $0.severity != .note }
        reviewedIssues = shared.reviewed
        everythingElse = (grouped[.note] ?? []).map(RunOutcomeDisplay.noteLine) + (doctor?.notes ?? [])
        let entries = ledger?.runs ?? []
        summary = Self.summary(entries)
        runs = entries
            .filter { filter == .all || $0.needsAttention }
            .map(Self.line)

        let engineIDs = Self.engineIDs(doctor)
        let findingCards: [Card] = groups.flatMap { group in group.findings.map { Card.finding($0) } }
        let issueCards: [Card] = engineIssues.map { issue in
            Card.issue(issue, kind: HealthPlainWords.issueKind(engineID: engineIDs[issue.id], text: issue.title))
        }
        let cards = findingCards + issueCards
        var sorted: [HealthGroup: [Card]] = [:]
        for card in cards { sorted[Self.group(for: card, runs: entries, now: now), default: []].append(card) }
        sorted = sorted.mapValues(Self.merged)
        cardGroups = HealthGroup.allCases.compactMap { g in sorted[g].map { CardGroup(group: g, cards: $0) } }
        reviewedCards = reviewedIssues.map { issue in
            Card.issue(issue, kind: HealthPlainWords.issueKind(engineID: issue.review?.id, text: issue.title))
        }
        let needsYou = sorted[.needsYou] ?? []
        verdict = HealthVerdict.compose(
            ledger: ledger,
            engineCheck: doctor != nil ? .done : doctorError != nil ? .failed : .pending,
            needsYou: needsYou.count,
            hasProblem: needsYou.contains(where: \.isProblem),
            otherCards: sorted.values.reduce(0) { $0 + $1.count } - needsYou.count,
            now: now)
    }

    /// Where a card goes: by its engine kind (`HealthGroup.group(forFindingID:)`), except that anything
    /// broken until the owner acts is never folded away, whatever the table says. Failures that keep
    /// coming back are left alone only when the run history shows a Claude usage limit stopped every
    /// one of them (`runs`, the ledger rows): any other cause, or one that can't be told, needs a look.
    static func group(for card: Card, runs: [RunLedgerEntry] = [], now: Date = Date()) -> HealthGroup {
        if card.isProblem { return .needsYou }
        switch card {
        case .finding(let finding):
            if finding.id == "runs.recurring", !HealthPlainWords.recurringIsUsageLimit(runs, now: now) { return .needsYou }
            return HealthGroup.group(forFindingID: finding.id)
        case .issue(let issue, let kind):
            return HealthGroup.group(forFindingID: kind ?? issue.id)
        case .merged(_, let parts):
            return parts.first.map { group(for: $0, runs: runs, now: now) } ?? .needsYou
        }
    }

    /// `cards` with those about one event joined into one (`Merge`), at the place of the first.
    /// Called on the cards of one group, so a card that needs the owner is never joined to one
    /// that doesn't.
    static func merged(_ cards: [Card]) -> [Card] {
        var out = cards
        for merge in Merge.allCases {
            let at = out.indices.filter { i in out[i].kind.map(merge.kinds.contains) ?? false }
            guard at.count >= 2, let first = at.first else { continue }
            if merge.needsEveryKind, Set(at.compactMap { out[$0].kind }).count < merge.kinds.count { continue }
            out[first] = .merged(merge, at.map { out[$0] })
            for i in at.dropFirst().reversed() { out.remove(at: i) }
        }
        return out
    }

    /// The engine's own id for each install warning, keyed by the id `HealthSummary` gives the issue
    /// (`warning.<its place in the doctor's list>`): the id the engine ranks it under, else the kind
    /// of the group it stands for. A warning with neither has no entry, so no table knows it.
    static func engineIDs(_ doctor: DoctorReport?) -> [String: String] {
        guard let doctor else { return [:] }
        let ranked = Dictionary(doctor.warningTriage.filter { $0.reviewedAt == nil }.map { ($0.summary, $0.id) },
                                uniquingKeysWith: { a, _ in a })
        let grouped = Dictionary(doctor.warningGroups.map { ($0.summary, $0.kind) }, uniquingKeysWith: { a, _ in a })
        var out: [String: String] = [:]
        for (i, text) in doctor.warnings.enumerated() {
            if let id = ranked[text] ?? grouped[text] { out["warning.\(i)"] = id }
        }
        return out
    }

    /// The runs' verdict, then the count every health surface shows: "Scheduled runs need a look · 2 warnings".
    /// Healthy runs beside engine warnings say both, never a bare "healthy" (R1). When the engine's
    /// own problem makes the overall verdict worse than the runs' (`HealthSummary.overall`), the
    /// headline names the engine, as Settings and the Doctor window do: never "Scheduled runs are
    /// healthy · 1 problem" beside Settings' "Needs attention" (T4 review).
    static func headline(runs: DoctorReport.Severity?, shared: HealthSummary) -> String {
        guard let runs else { return RunOutcomeDisplay.overall(nil) }
        let count = shared.attentionLabel.map { " · \($0)" } ?? ""
        if shared.overall(doctor: runs) == .red, runs != .red {
            return "Scout's engine needs attention" + count
        }
        return RunOutcomeDisplay.overall(runs) + count
    }

    static func summary(_ entries: [RunLedgerEntry]) -> String {
        guard !entries.isEmpty else { return "No scheduled runs in the last two weeks." }
        let finished = entries.filter { $0.outcome == "ok" }.count
        let skipped = entries.filter(\.isSkip).count
        let failed = entries.count - finished - skipped
        var parts = ["\(finished) finished"]
        if failed > 0 { parts.append("\(failed) failed") }
        if skipped > 0 { parts.append("\(skipped) skipped") }
        let runs = entries.count == 1 ? "1 run" : "\(entries.count) runs"
        return "\(runs) in the last two weeks: " + parts.joined(separator: ", ") + "."
    }

    static func line(_ e: RunLedgerEntry) -> RunLine {
        let tone: Tone = {
            if e.outcome == "ok" {
                return RunOutcomeDisplay.integrityIsConcern(e.integrity) || RunOutcomeDisplay.sandboxIsConcern(e.sandbox)
                    ? .warning : .ok
            }
            if e.isSkip { return e.needsAttention ? .warning : .skipped }
            return .problem
        }()
        let agentName: String? = e.agentRuntime.map { $0 == "claude-code" ? "Claude Code" : DisplayName.humanize($0) }
        let problem = e.problem
        let agent = [agentName, e.model].compactMap { $0 }.joined(separator: " · ")
        return RunLine(
            id: e.id,
            title: DisplayName.ledgerRun(slot: e.slot, mode: e.mode, runner: e.runner, startedAt: e.startedAt) ?? DisplayName.slotKey(e.slot),
            finished: e.finishedAt,
            outcome: e.displayStatus,
            reason: problem?.impact,
            fix: tone == .problem || tone == .warning ? problem?.fix : nil,
            length: e.isSkip ? nil : length(e.awakeSeconds ?? e.durationSeconds),
            agent: agent.isEmpty ? nil : agent,
            // Only worth a line when it isn't the normal "on" / "clean".
            protection: RunOutcomeDisplay.sandboxIsConcern(e.sandbox)
                ? RunOutcomeDisplay.sandbox(e.sandbox, source: e.sandboxSource) : nil,
            integrity: RunOutcomeDisplay.integrityIsConcern(e.integrity) ? RunOutcomeDisplay.integrity(e.integrity) : nil,
            tone: tone,
            log: e.log,
            resetsAt: e.resetsAt,
            failureClass: e.failureClass
        )
    }

    static func length(_ seconds: Int?) -> String? {
        guard let seconds, seconds > 0 else { return nil }
        let minutes = max(1, Int((Double(seconds) / 60).rounded()))
        if minutes < 60 { return "\(minutes) min" }
        let h = minutes / 60, m = minutes % 60
        return m == 0 ? "\(h) h" : "\(h) h \(m) min"
    }
}
