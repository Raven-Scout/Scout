import Foundation

/// Everything the Health page shows, worked out from the run ledger and the
/// doctor's report. Pure, so it is tested without a view.
nonisolated struct HealthPanelModel: Equatable, Sendable {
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

    /// The sentence at the top of the page.
    let verdict: HealthVerdict
    /// Every card, sorted by who has to act (`HealthGroup`): run findings first, then the
    /// engine's own lines. A group with no cards is left out.
    let cardGroups: [CardGroup]
    let summary: String
    /// Engine warnings the owner marked reviewed (UI audit R13): listed apart, counted nowhere.
    let reviewedIssues: [HealthSummary.Issue]
    /// The same, as cards the page words like any other.
    let reviewedCards: [Card]

    /// `doctor` adds the engine's own errors, warnings and notes; the run findings come from the ledger.
    /// `doctorError` is why the engine's own check has no report (nil while it simply hasn't answered).
    /// The runs themselves are the page's run history (`RunHistory`); a run's line (`line(_:)`) is
    /// built only when its day is opened.
    init(ledger: RunLedger?, doctor: DoctorReport? = nil, doctorError: String? = nil, now: Date = Date()) {
        let entries = ledger?.runs ?? []
        // The same items, groups and counts Settings, the Doctor window and the menu bar show (§4.6.5).
        let shared = HealthSummary(doctor: doctor, runHealth: .some(ledger?.health), runs: entries, now: now)
        reviewedIssues = shared.reviewed
        summary = Self.summary(entries)

        var sorted: [HealthGroup: [Card]] = [:]
        for issue in shared.issues { sorted[issue.group, default: []].append(HealthSummary.card(issue)) }
        sorted = sorted.mapValues(Self.merged)
        cardGroups = HealthGroup.allCases.compactMap { g in sorted[g].map { CardGroup(group: g, cards: $0) } }
        reviewedCards = reviewedIssues.map(HealthSummary.card)
        verdict = HealthVerdict.compose(
            ledger: ledger,
            engineCheck: doctor != nil ? .done : doctorError != nil ? .failed : .pending,
            broken: shared.issues.first { $0.group == .broken }.map(HealthSummary.plainTitle),
            waiting: shared.count(.waiting),
            fixes: shared.count(.fix),
            now: now)
    }

    /// Where a card goes (`HealthGroup`): the engine's group, else the app's fallback table. A merged
    /// card goes where its first part does; its parts were joined inside one group.
    static func group(for card: Card, runs: [RunLedgerEntry] = [], now: Date = Date()) -> HealthGroup {
        switch card {
        case .finding(let finding):
            return HealthGroup.of(finding, runs: runs, now: now)
        case .issue(let issue, _):
            return issue.group
        case .merged(_, let parts):
            return parts.first.map { group(for: $0, runs: runs, now: now) } ?? .waiting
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
