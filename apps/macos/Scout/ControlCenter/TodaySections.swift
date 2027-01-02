import Combine
import SwiftUI

// The Today page's sections under the status line. Each is thin: what it
// says comes from a plain type (`TodayNeedsYou`, `TodaySince`,
// `TodayBriefing`, `TodayNext`) fed with what the app already holds.

/// A section's small uppercase label, with an optional quieter note beside it.
struct TodaySectionHeader: View {
    let title: String
    var note: String? = nil

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(title.uppercased())
                .font(DS.font(.caption, weight: .medium))
                .tracking(0.06 * 11)
                .foregroundStyle(DS.Ink.p4)
            if let note {
                Text(note)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }
}

/// A section's one quiet line when it has nothing to list, or isn't read yet.
private struct TodayQuietLine: View {
    let text: String

    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .dsFont(.body, .serif)
            .foregroundStyle(DS.Ink.p3)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

// MARK: - Needs you

/// The decisions waiting for the owner, one row per page that holds some.
/// Not drawn at all when there are none.
struct TodayNeedsYouSection: View {
    @EnvironmentObject var state: AppState
    @Environment(\.openSettings) private var openSettings

    static let accessibilityIdentifier = "today-needs-you"

    var body: some View {
        // The badge counts are `AppState`'s own published values; the Health
        // count and the Lab's parts come from these services.
        Observing(state.runLedgerService, state.engineHealth, state.labService, state.sessionLogService) { content }
    }

    @ViewBuilder private var content: some View {
        let rows = Self.rows(state)
        if !rows.isEmpty {
            VStack(alignment: .leading, spacing: 0) {
                TodaySectionHeader(title: "Needs you")
                    .padding(.bottom, 8)
                ForEach(rows) { row in
                    HStack(alignment: .firstTextBaseline, spacing: 14) {
                        Text(row.sentence)
                            .dsFont(.body, .serif)
                            .foregroundStyle(DS.Ink.p1)
                            .fixedSize(horizontal: false, vertical: true)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        Button(row.button) { open(row.destination) }
                            .buttonStyle(.ds(.secondary, size: .small))
                    }
                    .padding(.vertical, 6)
                    .overlay(alignment: .top) { EditorialRule() }
                }
            }
            .editorialCard(padding: 16)
            .accessibilityIdentifier(Self.accessibilityIdentifier)
        }
    }

    private func open(_ destination: TodayNeedsYou.Destination) {
        switch destination {
        case .settings: HelpActions.showEngineSettings(openSettings)
        case .health: state.requestedSidebar = .health
        case .changes: state.requestedSidebar = .changes
        case .lab: state.requestedSidebar = .lab
        case .sessions: state.requestedSidebar = .sessions
        case .agentProposals:
            // The review sheet over this window; Settings ▸ Engine's Agent copies when the app may review none.
            if !state.openAgentInboxReview() { HelpActions.showEngineSettings(openSettings) }
        }
    }

    /// The rows from the counts the sidebar shows and the health the app holds.
    static func rows(_ state: AppState, now: Date = Date()) -> [TodayNeedsYou.Row] {
        let ledger = state.runLedgerService
        let paused = TodayRunsSection.pause(state, now: now) != nil
        let lab = state.labService.list?.needsYou
        return TodayNeedsYou.rows(
            healthFindings: TodayNeedsYou.healthNeeds(ledger: ledger.ledger, doctor: state.engineHealth.doctor,
                                                      paused: paused),
            sessions: state.sessionsNeedsYouCount,
            lab: state.labBadge,
            labProposals: lab?.proposals ?? 0,
            labCloseProposals: lab?.closeProposals ?? 0,
            changes: state.changesNeedsYouCount,
            engineNeedsAttention: state.engineNeedsAttention,
            agentProposals: state.agentInbox.badge,
            agentInboxCheck: state.agentInbox.needsYouCheck)
    }
}

// MARK: - Since you last looked

/// The runs that changed the notes since the owner last looked, under the
/// latest run's headline paragraph. This view also keeps the last-looked
/// time: it reads it once when the page appears and moves it forward only
/// while the page is on screen, in the front window, with its history read.
struct TodaySinceSection: View {
    @EnvironmentObject var state: AppState
    @Environment(\.controlActiveState) private var activeState
    /// The window this appearance reports on; nil until the page appears.
    @State private var visit: TodayLastLooked.Visit?
    @State private var showsWholeHeadline = false

    static let accessibilityIdentifier = "today-since"
    /// A headline longer than this is cut to a few lines behind "More".
    static let longHeadline = 320

    private var lastLooked: TodayLastLooked { TodayLastLooked(defaults: state.defaults) }

    private var history: TodaySince.History {
        TodaySince.history(state.runLedgerService.state, lastLedger: state.runLedgerService.ledger)
    }

    private var historyRead: Bool {
        if case .loaded = history { return true }
        return false
    }

    var body: some View {
        Observing(state.runLedgerService, state.actionItemsDocumentService, MinuteTick.shared, DayTick.shared) {
            content
                .onChange(of: historyRead) { _, _ in markSeen() }
        }
        .onAppear { beginVisit() }
        // Back in front after a while away is a new look, with a new window.
        .onChange(of: activeState) { _, active in
            if active != .inactive { beginVisit() } else { markSeen() }
        }
        .onReceive(MinuteTick.shared.objectWillChange) { _ in markSeen() }
        .onDisappear { markSeen() }
    }

    /// Reads the window to report on, before anything marks the page seen.
    /// Coming back within a few minutes keeps the window (`TodayLastLooked`).
    private func beginVisit() {
        let next = lastLooked.beginVisit()
        if visit?.since != next.since { visit = next }
        markSeen()
    }

    /// Moves the last-looked time to now, when the page really is in front
    /// of the owner. The window being reported on (`visit`) doesn't move.
    private func markSeen() {
        guard visit != nil else { return }
        lastLooked.markSeen(shown: TodayLastLooked.isShown(historyRead: historyRead,
                                                           windowActive: activeState != .inactive))
    }

    @ViewBuilder private var content: some View {
        let since = TodaySince.compose(history: history, visit: visit)
        let briefing = TodayBriefing.compose(state.actionItemsDocumentService.state, today: ActionItemsDay.today())
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                TodaySectionHeader(title: since.heading)
                Spacer(minLength: 0)
                Button("All runs") { state.requestedSidebar = .health }
                    .buttonStyle(.ds(.link, size: .small))
                    .help("Open the Health page")
            }
            if let headline = briefing.headline {
                headlineBlock(headline)
            }
            switch since.content {
            case .loading:
                TodayQuietLine(TodaySince.loadingText)
            case .unavailable:
                TodayQuietLine(TodaySince.unavailableText)
            case .nothing:
                TodayQuietLine(since.nothingText)
            case .rows(let rows, let more):
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(rows) { row in runRow(row) }
                }
                if more > 0 {
                    Text(more == 1 ? "and 1 more run that saved changes" : "and \(more) more runs that saved changes")
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .editorialCard(padding: 16)
        .accessibilityIdentifier(Self.accessibilityIdentifier)
    }

    private func headlineBlock(_ headline: String) -> some View {
        let long = headline.count > Self.longHeadline
        return VStack(alignment: .leading, spacing: 4) {
            Text("What the latest run found")
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
            InlineMarkdownText(headline)
                .dsFont(.body, .serif)
                .foregroundStyle(DS.Ink.p1)
                .lineLimit(long && !showsWholeHeadline ? 4 : nil)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            if long {
                Button(showsWholeHeadline ? "Less" : "More") { showsWholeHeadline.toggle() }
                    .buttonStyle(.ds(.link, size: .small))
            }
        }
        .padding(.bottom, 2)
    }

    private func runRow(_ row: TodaySince.Row) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Text(row.time)
                .font(DS.font(.caption, .mono))
                .foregroundStyle(DS.Ink.p3)
                .frame(minWidth: 96, alignment: .leading)
            // One text, so a narrow column wraps it instead of cutting it.
            (Text(row.name).font(DS.font(.label, weight: .medium)).foregroundStyle(DS.Ink.p1)
                + Text("  " + row.detail).font(DS.font(.label)).foregroundStyle(DS.Ink.p3))
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.vertical, 6)
        .overlay(alignment: .top) { EditorialRule() }
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Today's focus

/// The ranked focus lines from today's action items, and where the rest is.
struct TodayFocusSection: View {
    @EnvironmentObject var state: AppState

    static let accessibilityIdentifier = "today-focus"

    var body: some View {
        Observing(state.actionItemsDocumentService, DayTick.shared) { content }
    }

    @ViewBuilder private var content: some View {
        let briefing = TodayBriefing.compose(state.actionItemsDocumentService.state, today: ActionItemsDay.today())
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                TodaySectionHeader(title: Self.title(briefing), note: briefing.carriedNote)
                Spacer(minLength: 0)
                Button("All action items") { state.requestedSidebar = .actionItems }
                    .buttonStyle(.ds(.link, size: .small))
                    .help("Open the Action Items page")
            }
            switch briefing.availability {
            case .loading:
                TodayQuietLine(TodayBriefing.loadingText)
            case .missing:
                TodayQuietLine(TodayBriefing.missingText)
            case .failed:
                TodayQuietLine(TodayBriefing.failedText)
            case .loaded:
                if briefing.focus.isEmpty {
                    TodayQuietLine(TodayBriefing.noFocusText)
                } else {
                    VStack(alignment: .leading, spacing: 8) {
                        ForEach(briefing.focus) { line in focusRow(line) }
                    }
                    if briefing.focusTotal > briefing.focus.count {
                        let more = briefing.focusTotal - briefing.focus.count
                        Text(more == 1 ? "1 more focus line is on the Action Items page"
                                       : "\(more) more focus lines are on the Action Items page")
                            .font(DS.font(.caption))
                            .foregroundStyle(DS.Ink.p3)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .editorialCard(padding: 16)
        .accessibilityIdentifier(Self.accessibilityIdentifier)
    }

    /// "Today's focus · 5" once the lines are read; no count before then.
    static func title(_ briefing: TodayBriefing) -> String {
        briefing.focus.isEmpty ? "Today's focus" : "Today's focus · \(briefing.focus.count)"
    }

    private func focusRow(_ line: TodayBriefing.FocusLine) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            if let number = line.number {
                Text("\(number)")
                    .font(DS.font(.caption, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
                    .frame(width: 18, alignment: .trailing)
            }
            InlineMarkdownText(line.text)
                .dsFont(.body, .serif)
                .foregroundStyle(DS.Ink.p1)
                .lineLimit(2)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .help("The whole line is on the Action Items page")
        }
    }
}

// MARK: - Runs

/// The Runs card: the next run, large, with how long until it and the one "Run now" menu; the
/// runs after it; and, beside them, the last few runs with how they ended. Its first line says
/// what today's runs cost against the daily budget, and a run skipped for being over budget is
/// said under it, with the offer to raise the budget. The whole history is on Health, one link away.
struct TodayRunsSection: View {
    @EnvironmentObject var state: AppState
    /// The two halves sit side by side; below `ControlCenterView.sectionsBesideFrom` they stack.
    var sideBySide = true

    static let accessibilityIdentifier = "today-runs"
    /// The next run's line, for the page tests.
    static let nextIdentifier = "today-next"
    /// Today's spend against the daily budget, for the page tests.
    static let spendIdentifier = "today-spend"

    var body: some View {
        // `MinuteTick`: the countdown, "tomorrow", and a run whose time has just passed.
        Observing(state.scheduleService, state.runLedgerService, state.sessionLogService,
                  state.scoutUsageService, state.budgetSettingsService, MinuteTick.shared) { content }
    }

    @ViewBuilder private var content: some View {
        let runs = Self.runs(state)
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                TodaySectionHeader(title: "Runs")
                if let spend = TodayBudget.spendLine(state) {
                    Text(spend)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier(Self.spendIdentifier)
                }
                Spacer(minLength: 0)
                Button(ControlCenterView.healthLinkTitle) { state.requestedSidebar = .health }
                    .buttonStyle(.ds(.link, size: .small))
                .help("The run history, every run with its details, usage and connectors")
            }
            if let skipped = TodayBudget.latestOverBudgetSkip(state.runLedgerService.ledger?.runs ?? []) {
                BudgetSkipOffer(entry: skipped)
            }
            if sideBySide {
                HStack(alignment: .top, spacing: 24) {
                    coming(runs).frame(maxWidth: .infinity, alignment: .leading)
                    Rectangle().fill(DS.Rule.soft).frame(width: 0.5).accessibilityHidden(true)
                    recent(runs).frame(maxWidth: .infinity, alignment: .leading)
                }
            } else {
                coming(runs)
                EditorialRule()
                recent(runs)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .editorialCard(padding: 16)
        .accessibilityIdentifier(Self.accessibilityIdentifier)
    }

    // MARK: Next and later

    @ViewBuilder private func coming(_ runs: TodayRuns) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                nextBlock(runs)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if !state.firingSlotKeys.isEmpty {
                    Text("Starting…")
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                }
                if !runs.next.choices.isEmpty {
                    Menu("Run now") {
                        ForEach(runs.next.choices) { choice in
                            Button(choice.name) {
                                Task { await state.fireNow(slotKey: choice.slotKey) }
                            }
                            .disabled(state.firingSlotKeys.contains(choice.slotKey))
                        }
                    }
                    .menuStyle(.button)
                    .font(DS.font(.label))
                    .fixedSize()
                    .help("Start one of the schedules now")
                }
            }
            if let error = state.fireNowError {
                // A "Run now" that didn't start says so here.
                HStack(alignment: .top, spacing: 6) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundStyle(DS.Status.warn)
                    Text(error)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                }
            }
            if !runs.later.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    Text(runs.laterHeading)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                    ForEach(runs.later) { run in
                        HStack(alignment: .firstTextBaseline, spacing: 12) {
                            Text(run.time)
                                .font(DS.font(.caption, .mono))
                                .foregroundStyle(DS.Ink.p3)
                                .frame(minWidth: 130, alignment: .leading)
                            Text(run.name)
                                .font(DS.font(.label))
                                .foregroundStyle(DS.Ink.p2)
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
            }
        }
    }

    /// "Next" over the run's name and "6:30 PM · in 1 h 4 min", and the pause under them while
    /// one holds; why there is no next run, in one line, otherwise.
    @ViewBuilder private func nextBlock(_ runs: TodayRuns) -> some View {
        if let name = runs.nextName, let time = runs.nextTime {
            VStack(alignment: .leading, spacing: 2) {
                Text("Next")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                Text(name)
                    .dsFont(.title, .serif, weight: .medium)
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                Text([time, runs.countdown].compactMap { $0 }.joined(separator: " · "))
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p2)
                if let note = runs.pauseNote {
                    Text(note)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Status.warn)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier(Self.nextIdentifier)
        } else {
            Text(runs.next.line)
                .dsFont(.headline, .serif)
                .foregroundStyle(runs.next.kind == .paused ? DS.Ink.p1 : DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
                .accessibilityIdentifier(Self.nextIdentifier)
        }
    }

    // MARK: Recent

    @ViewBuilder private func recent(_ runs: TodayRuns) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Latest runs")
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
            if !runs.historyLoaded {
                TodayQuietLine(TodaySince.loadingText)
            } else if runs.recent.isEmpty {
                TodayQuietLine(TodayRuns.noRecentText)
            } else {
                ForEach(runs.recent) { run in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Image(systemName: RunLedgerRow.icon(run.tone))
                            .font(DS.font(.caption))
                            .foregroundStyle(RunLedgerRow.color(run.tone))
                            .frame(width: 14)
                            .accessibilityHidden(true)
                        (Text(run.name).font(DS.font(.label, weight: .medium)).foregroundStyle(DS.Ink.p1)
                            + Text("  " + run.outcome).font(DS.font(.label))
                                .foregroundStyle(run.tone == .problem ? DS.Status.err : DS.Ink.p3))
                            .fixedSize(horizontal: false, vertical: true)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        Text(run.time)
                            .font(DS.font(.caption, .mono))
                            .foregroundStyle(DS.Ink.p3)
                            .fixedSize()
                    }
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }

    static func runs(_ state: AppState, now: Date = Date()) -> TodayRuns {
        let pause = pause(state, now: now)
        return TodayRuns.compose(next: next(state, now: now), upcoming: state.scheduleService.upcoming,
                                 historyLoaded: state.runLedgerService.state != .loading,
                                 ledgerRuns: state.runLedgerService.ledger?.runs ?? [], pause: pause, now: now)
    }

    /// The usage-limit pause, once the run history has been read.
    static func pause(_ state: AppState, now: Date = Date()) -> ControlCenterStatus.Pause? {
        let ledger = state.runLedgerService
        guard ledger.state != .loading else { return nil }
        return ControlCenterStatus.pause(runs: state.sessionLogService.runs, health: ledger.health,
                                         ledgerRuns: ledger.ledger?.runs ?? [], now: now)
    }

    static func next(_ state: AppState, now: Date = Date()) -> TodayNext {
        let schedule = state.scheduleService
        return TodayNext.compose(scheduleLoaded: schedule.hasLoaded,
                                 historyLoaded: state.runLedgerService.state != .loading,
                                 upcoming: schedule.upcoming, scheduleError: schedule.lastError,
                                 pause: pause(state, now: now), now: now)
    }
}
