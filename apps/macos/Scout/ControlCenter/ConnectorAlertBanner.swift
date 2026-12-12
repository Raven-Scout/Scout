import SwiftUI

/// A banner visible only when `ConnectorHealthService.activeAlerts` is
/// non-empty. Click → popover with each alert's reason and fix, an
/// "Acknowledge" per alert and "Acknowledge all" (`ConnectorAlertList`).
/// Acking dismisses the alert in-app; the underlying alert still fires in
/// scheduled-run Slack DMs until the connector recovers.
///
/// The Control Center no longer draws the banner: its status line names the
/// worst alert and opens the same list (`ControlCenterStatusLine`).
struct ConnectorAlertBanner: View {
    @EnvironmentObject var state: AppState
    @State private var showPopover: Bool = false

    var body: some View {
        // The services this reads; AppState re-publishes none of their changes.
        Observing(state.connectorHealthService) { observedBody }
    }

    @ViewBuilder private var observedBody: some View {
        let alerts = state.connectorHealthService.activeAlerts
        if alerts.isEmpty {
            EmptyView()
        } else {
            bannerView(alerts: Self.ordered(alerts))
        }
    }

    /// Critical alerts make an error banner; warnings alone a warning one, so
    /// a connector that is only degraded doesn't read like one that is down
    /// (UI audit R10, #28).
    private func bannerView(alerts: [ConnectorAlert]) -> some View {
        let head = Problem(connectorAlert: alerts[0])
        let more = alerts.count - 1
        let title = more > 0 ? "\(head.title) (+\(more) more)" : head.title
        // The whole banner is one click target that opens the details.
        return Button {
            showPopover = true
        } label: {
            DSBanner(tone: Self.isCritical(alerts) ? .error : .warning, accessibilityTitle: title) {
                DSBannerText(title: title, message: head.impact)
                Label("Show details", systemImage: "chevron.right")
                    .labelStyle(.titleAndIcon)
                    .font(DS.font(.label, weight: .medium))
                    .foregroundStyle(DS.Accent.ink)
                    .padding(.top, 2)
            }
            .contentShape(RoundedRectangle(cornerRadius: DS.bannerCornerRadius))
        }
        .buttonStyle(.plainHit) // ds-guard: hit area — the whole banner opens the details
        .accessibilityHint("Shows every connector problem")
        .popover(isPresented: $showPopover, arrowEdge: .bottom) {
            ConnectorAlertList(alerts: alerts, service: state.connectorHealthService) { showPopover = false }
        }
        .padding(.bottom, 16)
    }

    /// True when any alert is critical: only then is the banner red.
    static func isCritical(_ alerts: [ConnectorAlert]) -> Bool {
        alerts.contains { $0.level == .critical }
    }

    /// Critical alerts first (otherwise as given), so the banner names the worst.
    static func ordered(_ alerts: [ConnectorAlert]) -> [ConnectorAlert] {
        alerts.enumerated().sorted { a, b in
            let ra = a.element.level == .critical ? 0 : 1
            let rb = b.element.level == .critical ? 0 : 1
            return (ra, a.offset) < (rb, b.offset)
        }.map(\.element)
    }
}

/// Every active connector alert with its reason and fix, an "Acknowledge" per
/// alert and "Acknowledge all". Shown in a popover, from the Control Center's
/// status line. Acknowledging hides an alert in the app until that connector
/// has a new problem.
struct ConnectorAlertList: View {
    let alerts: [ConnectorAlert]
    /// Passed in, not read from the environment: the list sits in a popover.
    let service: ConnectorHealthService
    /// Closes the popover, after "Acknowledge all".
    let close: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if alerts.count > 1 {
                HStack {
                    Text("\(alerts.count) connector problems")
                        .font(DS.font(.label, weight: .semibold))
                        .foregroundStyle(DS.Ink.p1)
                    Spacer()
                    Button("Acknowledge all") {
                        for alert in alerts {
                            service.acknowledge(fingerprint: alert.fingerprint)
                        }
                        close()
                    }
                    .buttonStyle(.ds(.secondary, size: .small))
                    .help("Hide these alerts until a connector has a new problem")
                }
                .padding(14)
                EditorialRule()
            }
            // A long list scrolls instead of growing past the screen.
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(alerts, id: \.fingerprint) { alert in
                        VStack(alignment: .leading, spacing: 4) {
                            // Per-connector fix (claude.ai, gh, the Chrome extension…)
                            // from `DisplayName.connectorFix`; the roster's own
                            // command-level advice is behind Details.
                            ProblemView(problem: Problem(connectorAlert: alert), style: .inline)
                            Button("Acknowledge") {
                                service.acknowledge(fingerprint: alert.fingerprint)
                            }
                            .buttonStyle(.ds(.link, size: .small))
                            .padding(.top, 4)
                        }
                        .padding(.bottom, 8)
                    }
                }
                .padding(14)
            }
            .frame(maxHeight: 420)
        }
        .frame(width: 360)
    }
}
