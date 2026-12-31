import Combine
import SwiftUI

/// The Today page: in one screen, whether Scout is all right, what it needs
/// from the owner, what it did since they last looked, and what happens next.
/// Top to bottom: the date, the status line (`ControlCenterStatus`), "Needs
/// you" (`TodayNeedsYou`), the Runs card (`TodayRuns`: the next run with a
/// countdown and Run now, the runs after it, the latest runs), then "Since you
/// last looked" (`TodaySince`) beside "Today's focus" (`TodayBriefing`).
///
/// The rest of the machinery the page used to lead with (the heatmap, the full
/// run history and its detail panel, usage and connectors) lives on Health
/// (`HealthEveryRunView`, `HealthMachinerySections`); the Runs card links there.
struct ControlCenterView: View {
    @EnvironmentObject var state: AppState
    /// The page's width, for `sectionsSideBySide(pageWidth:)`.
    @State private var pageWidth: CGFloat?

    /// From this page width "Since you last looked" and "Today's focus" sit
    /// side by side, so the page fits one screen; below it they stack. Every
    /// real window is wider (the page gets 849 pt at the minimum window).
    static let sectionsBesideFrom: CGFloat = 760

    nonisolated static func sectionsSideBySide(pageWidth: CGFloat?) -> Bool {
        guard let pageWidth else { return true }
        return pageWidth >= sectionsBesideFrom
    }

    /// The Runs card's link to the full history on Health.
    static let healthLinkTitle = "See runs on Health"

    var body: some View {
        mainSurface
            // The headline and the focus lines link to notes, as on Action Items.
            .environment(\.openKBNote, StableAction { [state] in state.requestOpenKBNote($0) })
            .task { await loadTodayIfNeeded() }
            .onReceive(DayTick.shared.objectWillChange) { _ in Task { await loadTodayIfNeeded() } }
    }

    /// Today's action items, through the service the Action Items page reads
    /// (it parses off the main thread and follows the file). Asked for only
    /// when the service doesn't already hold today's.
    private func loadTodayIfNeeded() async {
        let today = ActionItemsDay.today()
        let service = state.actionItemsDocumentService
        guard Self.needsTodayLoad(service.state, today: today) else { return }
        await service.load(date: today)
    }

    /// True unless the service already holds an answer for today's file.
    static func needsTodayLoad(_ documentState: ActionItemsDocumentService.State, today: Date) -> Bool {
        switch documentState {
        case .idle, .failed: return true
        case .loading(let date), .missing(let date, _):
            return ActionItemsDay.stem(for: date) != ActionItemsDay.stem(for: today)
        case .loaded(let document):
            return ActionItemsDay.stem(for: document.date) != ActionItemsDay.stem(for: today)
        }
    }

    @ViewBuilder
    private var mainSurface: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 0) {
                    header
                    // One sentence for what the power, connector and run-health
                    // banners, the Now / Today / Next tiles and the Signals card
                    // each said. Only the line follows those services, not the page.
                    ControlCenterStatusLine()
                    // The fallback sign-in scheduled runs keep is in its last 30 days (#894).
                    // It stays a banner: its button is offered nowhere else.
                    if !state.engineGatesTabs {
                        ClaudeSignInRenewalBanner(service: state.claudeSignIn) { state.requestClaudeSignIn(.token) }
                        // Asked once, and only of an owner who hasn't answered in setup.
                        UsageCountQuestionBanner(service: state.usageCount)
                    }
                }
                TodayNeedsYouSection()
                // The next run, near the top, where the old Control Center had it.
                TodayRunsSection(sideBySide: Self.sectionsSideBySide(pageWidth: pageWidth))
                if Self.sectionsSideBySide(pageWidth: pageWidth) {
                    HStack(alignment: .top, spacing: 16) {
                        TodaySinceSection()
                        TodayFocusSection()
                    }
                } else {
                    TodaySinceSection()
                    TodayFocusSection()
                }
            }
            .frame(maxWidth: 1180, alignment: .leading)
            .padding(.horizontal, 42)
            .padding(.top, 28)
            .padding(.bottom, 40)
            .frame(maxWidth: .infinity, alignment: .center)
        }
        .background(DS.Paper.base)
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { pageWidth = $0 }
    }

    // MARK: - Header

    private var header: some View {
        // `DayTick`: the date moves at midnight.
        Observing(DayTick.shared) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text("Today")
                    .dsFont(.display, .serif, weight: .medium)
                    .foregroundStyle(DS.Ink.p1)
                Text(Self.dateLine(Date()))
                    .dsFont(.title, .serif)
                    .foregroundStyle(DS.Ink.p3)
                Spacer()
            }
            .accessibilityElement(children: .combine)
            .accessibilityAddTraits(.isHeader)
        }
        .padding(.bottom, 12)
        .overlay(alignment: .bottom) { EditorialRule() }
        .padding(.bottom, 18)
    }

    /// "Tuesday, March 3", in the reader's own calendar and language.
    static func dateLine(_ date: Date, calendar: Calendar = .current, locale: Locale = .current) -> String {
        date.formatted(Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
            .weekday(.wide).month(.wide).day())
    }

}

// MARK: - Rail cards

/// Small card header of the usage and connector cards (on Health now).
struct RailCardHeader: View {
    let title: String
    var body: some View {
        Text(title.uppercased())
            .font(DS.font(.caption, weight: .medium))
            .tracking(0.06 * 11)
            .foregroundStyle(DS.Ink.p4)
            .padding(.bottom, 10)
    }
}

/// One signal row backed by computed state. The whole card was previously
/// hard-coded — every signal here is now derived from the live services so
/// rows appear/disappear as conditions actually change.
///
/// The page no longer draws the Signals card: `ControlCenterStatus` says the
/// worst of these once, at the top. The rules stay here.
struct ControlCenterSignal: Identifiable, Equatable {
    enum Severity: Equatable { case ok, warn, err }
    /// Where the row's button goes.
    enum Action: Equatable {
        case openHealth
        var title: String { "Open Health" }
    }
    let id: String
    let severity: Severity
    let tag: String
    let body: String
    var action: Action? = nil
}

private typealias Signal = ControlCenterSignal

struct SignalsRailCard: View {
    @EnvironmentObject var state: AppState

    var body: some View {
        // The services this reads; AppState re-publishes none of their changes.
        // `MinuteTick`: the signals' relative times and 24/36-hour windows.
        Observing(state.sessionLogService, state.scheduleService, state.scoutUsageService,
                  MinuteTick.shared) { observedBody }
    }

    @ViewBuilder private var observedBody: some View {
        VStack(alignment: .leading, spacing: 0) {
            RailCardHeader(title: "Signals")
            let signals = computeSignals()
            if signals.isEmpty {
                Text("All clear.")
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
                    .italic()
                    .padding(.top, 2)
            } else {
                ForEach(Array(signals.enumerated()), id: \.element.id) { idx, signal in
                    if idx > 0 { divider }
                    signalRow(signal)
                }
            }
        }
        .editorialCard(padding: 16)
    }

    private var divider: some View {
        EditorialRule().padding(.vertical, 8)
    }

    private func signalRow(_ signal: Signal) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                Circle().fill(color(for: signal.severity)).frame(width: 6, height: 6)
                Text(signal.tag)
                    .font(DS.font(.caption, .mono, weight: .medium))
                    .foregroundStyle(color(for: signal.severity))
            }
            Text(signal.body)
                .font(DS.font(.body))
                .foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
            if let action = signal.action {
                Button(action.title) { perform(action) }
                    .buttonStyle(.ds(.link, size: .small))
                    .padding(.top, 2)
            }
        }
    }

    private func perform(_ action: Signal.Action) {
        switch action {
        case .openHealth: state.requestedSidebar = .health
        }
    }

    private func color(for severity: Signal.Severity) -> Color {
        switch severity {
        case .ok:   return DS.Status.ok
        case .warn: return DS.Status.warn
        case .err:  return DS.Status.err
        }
    }

    // MARK: - Signal derivation

    private func computeSignals() -> [Signal] {
        var out: [Signal] = []
        let runs = state.sessionLogService.runs
        let now = Date()

        if let limit = Self.usageLimitSignal(runs: runs, now: now) { out.append(limit) }

        // Research: only call this out if no schedule is configured. Once the
        // user adds a research schedule, the row disappears.
        let hasResearchSchedule = state.scheduleService.upcoming.contains { $0.type == .research }
        if !hasResearchSchedule {
            out.append(Signal(
                id: "research-missing",
                severity: .warn,
                tag: "RESEARCH",
                body: "Research isn't scheduled, so Scout doesn't look outward for news about your projects. Add it on the Schedules page."
            ))
        }

        // The same day and the same rule as the Today tile beside it.
        let today = NowStripView.todayRuns(runs, today: state.scoutUsageService.summary?.today, now: now)
        if let failed = Self.failedTodaySignal(todayRuns: today) { out.append(failed) }

        // Dreaming: report on the most recent dreaming run within the last
        // 36h so the message tracks reality (success vs. miss vs. failure).
        let cutoff = now.addingTimeInterval(-36 * 3600)
        let recentDreaming = runs.first { $0.type == .dreaming && $0.startedAt >= cutoff }
        if let d = recentDreaming {
            let when = d.startedAt.formatted(.relative(presentation: .named))
            switch d.status {
            case .success:
                let count = d.commits.count
                let body = count > 0
                    ? "Last run \(when) · \(count) commit\(count == 1 ? "" : "s")."
                    : "Last run \(when) · no commits."
                out.append(Signal(id: "dreaming", severity: .ok, tag: "DREAMING", body: body))
            case .running:
                out.append(Signal(
                    id: "dreaming",
                    severity: .warn,
                    tag: "DREAMING",
                    body: "Run started \(when) — still in progress."
                ))
            case .failure, .timeout, .orphaned, .rateLimited:
                out.append(Signal(
                    id: "dreaming",
                    severity: .err,
                    tag: "DREAMING",
                    body: "Last run \(when): \(d.status.displayName). Open it in the list below to see why."
                ))
            default:
                break
            }
        } else if state.scheduleService.upcoming.contains(where: { $0.type == .dreaming }) {
            // Schedule exists but nothing fired in the last 36h — likely a
            // missed window worth surfacing.
            out.append(Signal(
                id: "dreaming",
                severity: .warn,
                tag: "DREAMING",
                body: "No overnight run in the last 36 hours. Check Settings ▸ Engine to see whether scheduled runs are installed."
            ))
        }

        // The connector roster fallback is said once, on the Connector
        // health card it affects (UI audit R10, #30), not here as well.

        return out
    }

    /// A Claude usage limit in the last day, as the engine classified it: a
    /// run whose ledger `failure_class` is `rate_limited` (or, before its
    /// ledger row lands, whose runner logged "Rate limit detected"). Never a
    /// log line that merely mentions "rate" or "429": a sign-in race
    /// (`auth_race`) or a session talking about limits isn't a usage limit.
    static func usageLimitSignal(runs: [Run], now: Date) -> ControlCenterSignal? {
        let dayAgo = now.addingTimeInterval(-24 * 3600)
        guard let r = runs.first(where: { $0.startedAt >= dayAgo && $0.status == .rateLimited }) else { return nil }
        return ControlCenterSignal(
            id: "usage-limit",
            severity: .warn,
            tag: "USAGE LIMIT",
            body: "\(r.displayName) hit your Claude plan's usage limit \(r.startedAt.formatted(.relative(presentation: .named))). Scout tries again after it resets.")
    }

    /// Today's failed runs (`RunOutcomeDisplay.isFailure`, the Today tile's
    /// rule), with their reason when they share one, and the Health page,
    /// where each has its log and what to do. A day whose failures all clear
    /// by themselves (`Problem.softFailureClasses`: a usage limit, a busy
    /// login, the network, a busy folder) is amber, as the Health page has them.
    static func failedTodaySignal(todayRuns: [Run]) -> ControlCenterSignal? {
        let failed = todayRuns.filter { RunOutcomeDisplay.isFailure($0.status) }
        guard !failed.isEmpty else { return nil }
        let n = failed.count
        let reasons = Set(failed.map { RunOutcomeDisplay.failureReason($0) ?? "" })
        var body = "\(n) run\(n == 1 ? "" : "s") failed today"
        // The reason keeps its own capitals: it can start with a name ("Claude").
        if reasons.count == 1, let reason = reasons.first, !reason.isEmpty {
            body += " (\(reason))"
        }
        body += "."
        let soft = failed.allSatisfy { RunOutcomeDisplay.failureClass($0).map(Problem.isSoftFailureClass) ?? false }
        return ControlCenterSignal(id: "failures", severity: soft ? .warn : .err, tag: "FAILED RUNS",
                                   body: body, action: .openHealth)
    }
}
