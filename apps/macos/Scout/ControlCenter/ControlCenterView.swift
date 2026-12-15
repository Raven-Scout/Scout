import Combine
import SwiftUI

/// The Control Center page: in one screen, whether Scout is all right, what it needs
/// from the owner, what it did since they last looked, and what happens next.
/// Top to bottom: the date, the status line (`ControlCenterStatus`), "Needs
/// you" (`TodayNeedsYou`), "Since you last looked" (`TodaySince`) beside
/// "Today's focus" (`TodayBriefing`), and the Next line (`TodayNext`).
///
/// The machinery the page used to lead with (the schedule card, the heatmap,
/// the runs list and its detail panel, usage and connectors) is behind the
/// "Runs, usage and connectors" link at the bottom until the Health page
/// takes it over.
///
/// CC-8: run detail opens as a right-side panel (preserving the runs list)
/// and can be expanded to fill the main area on demand. ⌘⇧F toggles
/// expand/collapse, ⌘. closes.
struct ControlCenterView: View {
    @EnvironmentObject var state: AppState
    @State private var dayFilter: Date? = nil
    @State private var detail: DetailPresentation? = nil
    /// The page's width, for `railBelow(pageWidth:)` and `sectionsSideBySide(pageWidth:)`.
    @State private var pageWidth: CGFloat?
    /// The runs list, heatmap, usage and connectors are shown under the page.
    /// Open until the owner closes it, and kept across visits (`machineryKey`).
    @State private var showsMachinery = true

    /// From this page width "Since you last looked" and "Today's focus" sit
    /// side by side, so the page fits one screen; below it they stack. Every
    /// real window is wider (the page gets 849 pt at the minimum window).
    static let sectionsBesideFrom: CGFloat = 760

    nonisolated static func sectionsSideBySide(pageWidth: CGFloat?) -> Bool {
        guard let pageWidth else { return true }
        return pageWidth >= sectionsBesideFrom
    }

    static let machineryTitle = "Runs, usage and connectors"
    /// Whether the machinery is open, in the app's defaults.
    static let machineryKey = "today.showsMachinery"

    /// Open unless the owner has closed it: an unset key means open.
    nonisolated static func machineryShown(_ defaults: UserDefaults) -> Bool {
        defaults.object(forKey: machineryKey) as? Bool ?? true
    }

    private func setMachinery(_ shown: Bool) {
        showsMachinery = shown
        state.defaults.set(shown, forKey: Self.machineryKey)
    }

    /// Below this page width the rail moves under the main column. Beside it,
    /// a 320 pt rail left the main column about 450 pt at the minimum window,
    /// which cut its values to a few letters (UI audit C6).
    static let railBesideFrom: CGFloat = 1000

    nonisolated static func railBelow(pageWidth: CGFloat?) -> Bool {
        guard let pageWidth else { return false }
        return pageWidth < railBesideFrom
    }

    /// How the right-side detail panel is being shown — collapsed (alongside
    /// the rail), side (alongside the primary column), or full (overlays the
    /// whole main area).
    enum DetailPresentation: Equatable {
        case side(Run)
        case full(Run)

        var run: Run {
            switch self {
            case .side(let r): return r
            case .full(let r): return r
            }
        }
        var isFull: Bool { if case .full = self { return true } else { return false } }
    }

    /// True while a `.side` run-detail panel is open. The side panel is rendered
    /// inside `primaryColumn` next to the Sessions list (issue #54), so the rail
    /// hides in this mode — it's mutually exclusive with the side detail.
    private var isShowingSideDetail: Bool {
        if case .side = detail { return true } else { return false }
    }

    var body: some View {
        ZStack(alignment: .topTrailing) {
            mainSurface
            if let detail, detail.isFull {
                fullScreenDetail(detail.run)
                    .transition(.opacity)
            }
        }
        .background(
            Group {
                Button("") { closeDetail() }
                    .keyboardShortcut(AppShortcut.closeDetail)
                Button("") { toggleExpansion() }
                    .keyboardShortcut(AppShortcut.expandDetail)
            }
            .opacity(0)
            .frame(width: 0, height: 0)
        )
        .motionAnimation(.easeInOut(duration: 0.18), value: detail)
        // The headline and the focus lines link to notes, as on Action Items.
        .environment(\.openKBNote, StableAction { [state] in state.requestOpenKBNote($0) })
        .onAppear { showsMachinery = Self.machineryShown(state.defaults) }
        .task { openPendingRunIfNeeded() }
        .task { await loadTodayIfNeeded() }
        .onReceive(DayTick.shared.objectWillChange) { _ in Task { await loadTodayIfNeeded() } }
        .onChange(of: state.pendingRunToOpen) { _, _ in openPendingRunIfNeeded() }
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
                    }
                }
                TodayNeedsYouSection()
                if Self.sectionsSideBySide(pageWidth: pageWidth) {
                    HStack(alignment: .top, spacing: 16) {
                        TodaySinceSection()
                        TodayFocusSection()
                    }
                } else {
                    TodaySinceSection()
                    TodayFocusSection()
                }
                TodayNextLine()
                    .padding(.top, 4)
                machinery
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

    /// What left the page for Health, one click away until Health has it.
    @ViewBuilder
    private var machinery: some View {
        VStack(alignment: .leading, spacing: 20) {
            EditorialRule()
            Button {
                setMachinery(!showsMachinery)
            } label: {
                Label(Self.machineryTitle, systemImage: showsMachinery ? "chevron.down" : "chevron.right")
            }
            .buttonStyle(.ds(.link, size: .small))
            .help(showsMachinery ? "Hide the runs list, usage and connectors"
                                 : "Show the schedule, the runs list, usage and connectors")
            if showsMachinery {
                if Self.railBelow(pageWidth: pageWidth) {
                    VStack(alignment: .leading, spacing: 28) {
                        primaryColumn
                            .frame(maxWidth: .infinity, alignment: .leading)
                        if !isShowingSideDetail {
                            rail
                                .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                } else {
                    HStack(alignment: .top, spacing: 28) {
                        primaryColumn
                            .frame(maxWidth: .infinity, alignment: .leading)
                        // The side run-detail is rendered inside primaryColumn next
                        // to the runs list (issue #54) so it tracks that section
                        // rather than anchoring to the top of the whole column. The
                        // rail therefore shows whenever a side detail isn't open.
                        if !isShowingSideDetail {
                            rail
                                .frame(width: 320)
                        }
                    }
                }
            }
        }
        .padding(.top, 8)
    }

    // MARK: - Detail panels

    private func sideDetail(_ run: Run) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            detailHeader(run: run, isExpanded: false)
            EditorialRule()
            RunDetailView(run: run)
        }
        .background(
            RoundedRectangle(cornerRadius: 12)  // ds-guard: not a card — the side detail panel, which floats with a shadow
                .fill(DS.Paper.raised)
                .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(DS.Rule.soft, lineWidth: 0.5))
                .shadow(color: DS.Neumorphic.shadow.opacity(0.4), radius: 8, x: -2, y: 4)
        )
        .clipShape(RoundedRectangle(cornerRadius: 12))
    }

    private func fullScreenDetail(_ run: Run) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            detailHeader(run: run, isExpanded: true)
            EditorialRule()
            RunDetailView(run: run)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
    }

    private func detailHeader(run: Run, isExpanded: Bool) -> some View {
        HStack(alignment: .center, spacing: 10) {
            Button { closeDetail() } label: {
                Image(systemName: "chevron.left")
                    .font(DS.font(.label, weight: .medium))
            }
            .buttonStyle(.plainHit)
            .foregroundStyle(DS.Ink.p3)
            .help(ShortcutLabel.help("Close", AppShortcut.closeDetail))
            .accessibilityLabel("Close run details")

            Text(run.displayName)
                .dsFont(.headline, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
            Spacer()
            Button { toggleExpansion() } label: {
                Image(systemName: isExpanded
                      ? "arrow.down.right.and.arrow.up.left"
                      : "arrow.up.left.and.arrow.down.right")
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p3)
            }
            .buttonStyle(.plainHit)
            .help(ShortcutLabel.help(isExpanded ? "Collapse" : "Expand to full screen", AppShortcut.expandDetail))
            .accessibilityLabel(isExpanded ? "Collapse run details" : "Expand run details")
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
    }

    private func closeDetail() {
        detail = nil
    }

    private func toggleExpansion() {
        guard let d = detail else { return }
        // The side panel sits beside the runs list, so the list comes back with it.
        if d.isFull { setMachinery(true) }
        detail = d.isFull ? .side(d.run) : .full(d.run)
    }

    /// Called by `SessionsListView` (via callback) when a row is tapped.
    fileprivate func openDetail(_ run: Run) {
        detail = .side(run)
    }

    /// Open a run requested from another tab and clear the intent, even when
    /// the id no longer resolves, so it can't fire later by surprise. (#43)
    private func openPendingRunIfNeeded() {
        guard let id = state.pendingRunToOpen else { return }
        state.pendingRunToOpen = nil
        if let run = state.sessionLogService.runs.first(where: { $0.id == id }) {
            // Over the whole page: the runs list it would sit beside is
            // folded away at the bottom until someone opens it.
            detail = showsMachinery ? .side(run) : .full(run)
        }
    }

    // MARK: - Header

    private var header: some View {
        // `DayTick`: the date moves at midnight.
        Observing(DayTick.shared) {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text("Control Center")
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

    /// "Wednesday, December 9", in the reader's own calendar and language.
    static func dateLine(_ date: Date, calendar: Calendar = .current, locale: Locale = .current) -> String {
        date.formatted(Date.FormatStyle(locale: locale, calendar: calendar, timeZone: calendar.timeZone)
            .weekday(.wide).month(.wide).day())
    }

    // MARK: - Columns

    private var primaryColumn: some View {
        VStack(alignment: .leading, spacing: 20) {
            UpcomingStripView()
            ActivityHeatmapView(dayFilter: $dayFilter)
            // Run list + side detail share their own row so the detail
            // panel sits beside the Runs section instead of spanning the
            // full content height from the top (issue #54).
            HStack(alignment: .top, spacing: 28) {
                SessionsListView(
                    dayFilter: dayFilter,
                    onSelect: { run in openDetail(run) },
                    selectedRunID: detail?.run.id
                )
                .frame(maxWidth: .infinity, alignment: .leading)
                if case .side(let run) = detail {
                    sideDetail(run)
                        .frame(width: 460)
                }
            }
        }
    }

    private var rail: some View {
        VStack(alignment: .leading, spacing: 20) {
            UsageRailCard()
            ConnectorHealthRailCard()
        }
    }
}

// MARK: - Rail cards

/// Small card header used throughout the rail.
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
