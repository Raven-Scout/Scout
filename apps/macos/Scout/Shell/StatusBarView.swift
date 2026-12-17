import Combine
import SwiftUI

/// Persistent bottom strip across the main window — Scout's status, next-run
/// ETA, today's cost, and the active view label. Matches the design's
/// .statusbar language from Scout.html (the handoff bundle).
///
/// All values are derived from live AppState services; the strip silently
/// downgrades when a value is unavailable (e.g. budget not yet loaded).
struct StatusBarView: View {
    @EnvironmentObject var state: AppState
    @Environment(\.openSettings) private var openSettings
    let viewLabel: String

    @State private var now: Date = Date()
    private let tick = Timer.publish(every: 30, on: .main, in: .common).autoconnect()

    var body: some View {
        Self.chrome {
            HStack(spacing: 14) {
                health
                spacer
                // The schedule and the usage summary, observed here: AppState
                // re-publishes neither.
                Observing(state.scheduleService) { nextRun }
                spacer
                Observing(state.scoutUsageService) { todayCost }
                Spacer()
                viewItem
            }
        }
        .onReceive(tick) { now = $0 }
        // So a window test can tell where the strip starts.
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("status-bar")
    }

    /// The strip around the bar's row: 26 pt at Standard text, taller when
    /// the row is. A fixed 26 pt let the row spill upward at Largest text,
    /// over the bottom of the page, whose safe area reserved only 26 pt: the
    /// last Schedules card ended under the bar (UI audit T4 hand re-check).
    static func chrome<Row: View>(@ViewBuilder _ row: () -> Row) -> some View {
        row()
            .padding(.horizontal, 14)
            .padding(.vertical, verticalPadding)
            .frame(minHeight: minHeight)
            .background(
                LinearGradient(
                    colors: [DS.Paper.base, DS.Paper.sunk],
                    startPoint: .top,
                    endPoint: .bottom
                )
            )
            .overlay(alignment: .top) { EditorialRule(color: DS.Rule.hard) }
    }

    static let minHeight: CGFloat = 26
    /// 5, not 6: the Standard row is 16 pt, so the bar stays 26 pt there, as
    /// it looked when the fixed height squeezed a 6 pt padding to 5.
    static let verticalPadding: CGFloat = 5

    // MARK: - Cells

    /// Where the health cell's button goes for a fix, as the menu-bar panel's does.
    enum Destination: Equatable { case health, engineSettings }

    /// One case per fix (UI audit T4 review). `.setUp` has none: the panel's
    /// "Set up Scout…" opens this window, whose detail is already the setup
    /// flow while the engine isn't set up, right above this bar.
    nonisolated static func destination(for fix: ScoutStatus.Fix?) -> Destination? {
        switch fix {
        case .openHealth: .health
        case .openSettings: .engineSettings
        case .setUp, nil: nil
        }
    }

    /// `AppState.status`, the same status as the menu-bar icon and panel.
    /// When it has a fix, the cell is its button: the Health page for a problem
    /// it explains (UI audit T4), Settings ▸ Engine for a repair.
    private var health: some View {
        let status = state.status
        let color = status.tone.color
        let destination = Self.destination(for: status.fix)
        return Button {
            switch destination {
            case .health: state.requestedSidebar = .health
            case .engineSettings: HelpActions.showEngineSettings(openSettings)
            case nil: break
            }
        } label: {
            HStack(spacing: 6) {
                Circle()
                    .fill(color)
                    .frame(width: 6, height: 6)
                    .overlay(
                        Circle()
                            .strokeBorder(color.opacity(0.22), lineWidth: 2)
                            .frame(width: 10, height: 10)
                    )
                Text("Scout ·")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                Text(status.title)
                    .font(DS.font(.caption, weight: .medium))
                    .foregroundStyle(DS.Ink.p2)
                    .lineLimit(1)
                if destination != nil, let fix = status.fix {
                    Text(fix.title)
                        .font(DS.font(.caption, weight: .medium))
                        .foregroundStyle(DS.Accent.ink)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(destination == nil)
        .help(status.detail)
        .accessibilityLabel("Scout: \(status.title). \(status.detail)")
    }

    private var nextRun: some View {
        HStack(spacing: 6) {
            Text("next run")
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p4)
            Text(nextRunValue)
                .font(DS.font(.caption, .mono))
                .foregroundStyle(DS.Ink.p2)
        }
    }

    private var todayCost: some View {
        HStack(spacing: 6) {
            Text("runs today")
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p4)
            Text(todayCostValue)
                .font(DS.font(.caption, .mono))
                .foregroundStyle(DS.Ink.p2)
        }
    }

    private var viewItem: some View {
        HStack(spacing: 6) {
            Text("view")
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p4)
            Text(viewLabel)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p2)
        }
    }

    private var spacer: some View {
        Rectangle()
            .fill(DS.Rule.soft)
            .frame(width: 0.5, height: 12)
    }

    // MARK: - Derived values

    private var nextRunValue: String {
        guard let next = state.scheduleService.upcoming.first(where: { $0.type != .manual }) else {
            return "—"
        }
        let mins = max(0, Int(next.scheduledAt.timeIntervalSince(now) / 60))
        if mins < 60 { return "\(next.displayName) · \(mins)m" }
        let hh = mins / 60, mm = mins % 60
        return "\(next.displayName) · \(hh)h\(mm > 0 ? " \(mm)m" : "")"
    }

    /// Today's cost of Scout's scheduled runs, from the same engine summary as
    /// the usage card, so the two never disagree. "≥" or "unknown" when some or
    /// all runs reported no cost, instead of a $0 that was never measured.
    private var todayCostValue: String {
        guard let today = state.scoutUsageService.summary?.today else { return "—" }
        return UsageFormat.shortCost(today)
    }
}

extension ScoutStatus.Tone {
    /// The one colour per tone the icon's panel and the status bar share.
    var color: Color {
        switch self {
        case .ok:      return DS.Status.ok
        case .warn:    return DS.Status.warn
        case .err:     return DS.Status.err
        case .active:  return DS.Accent.fill
        case .neutral: return DS.Ink.p4
        }
    }
}
