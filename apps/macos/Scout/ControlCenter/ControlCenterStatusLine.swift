import SwiftUI

/// The top of the Control Center page: `ControlCenterStatus` as one line, with
/// "Details" (the Health page) and, while a connector alert is active,
/// "Connectors" (each alert's reason, its fix and Acknowledge).
struct ControlCenterStatusLine: View {
    @EnvironmentObject var state: AppState
    @State private var showsConnectors = false

    static let accessibilityIdentifier = "control-center-status"

    var body: some View {
        // The services the sentence reads; AppState re-publishes none of their
        // changes. `MinuteTick`: "today", "tomorrow" and a limit that lifts.
        Observing(state.sessionLogService, state.runLedgerService, state.connectorHealthService,
                  state.powerStateService, state.scoutUsageService, MinuteTick.shared) { line }
    }

    @ViewBuilder private var line: some View {
        let status = Self.status(state)
        let alerts = ConnectorAlertBanner.ordered(state.connectorHealthService.activeAlerts)
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Circle()
                .fill(Self.color(status.level))
                .frame(width: 9, height: 9)
                .alignmentGuide(.firstTextBaseline) { $0[.bottom] - 1 }
                .accessibilityHidden(true)
            Text(status.sentence)
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityIdentifier(Self.accessibilityIdentifier)
            if !alerts.isEmpty {
                Button("Connectors") { showsConnectors = true }
                    .buttonStyle(.ds(.link, size: .small))
                    .help("Show every connector problem and its fix")
                    .popover(isPresented: $showsConnectors, arrowEdge: .bottom) {
                        ConnectorAlertList(alerts: alerts, service: state.connectorHealthService) {
                            showsConnectors = false
                        }
                    }
            }
            Button("Details") { state.requestedSidebar = .health }
                .buttonStyle(.ds(.link, size: .small))
                .help("Open the Health page")
        }
        .padding(.bottom, 4)
    }

    /// The status from the live services, at `now`.
    static func status(_ state: AppState, now: Date = Date()) -> ControlCenterStatus {
        let runs = state.sessionLogService.runs
        let ledger = state.runLedgerService
        var onBattery = false
        if case .onBattery = state.powerStateService.state { onBattery = true }
        return ControlCenterStatus.compose(
            // The app reads the run list before it first asks for the ledger,
            // so a ledger that has answered means both have been read.
            loaded: ledger.state != .loading,
            runs: runs,
            todayRuns: NowStripView.todayRuns(runs, today: state.scoutUsageService.summary?.today, now: now),
            health: ledger.health,
            firstSeen: ledger.firstSeen,
            ledgerRuns: ledger.ledger?.runs ?? [],
            signInMode: state.claudeSignInMode,
            connectorAlerts: state.connectorHealthService.activeAlerts,
            onBattery: onBattery,
            now: now)
    }

    static func color(_ level: ControlCenterStatus.Level) -> Color {
        switch level {
        case .ok: return DS.Status.ok
        case .notice: return DS.Status.warn
        case .problem: return DS.Status.err
        case .loading: return DS.Ink.p4
        }
    }
}
