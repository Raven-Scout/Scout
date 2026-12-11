import SwiftUI

/// The foot of the Health page: connectors and usage, one line each, closed. Opened, each shows
/// the card that used to sit on Today (the connector grid with any connector problems beside
/// it, and the usage card). A closed section builds nothing below its line.
struct HealthMachinerySections: View {
    @EnvironmentObject var state: AppState
    @State private var connectorsOpen = false
    @State private var usageOpen = false

    static let connectorsTitle = "Connectors"
    static let usageTitle = "Usage"

    var body: some View {
        // The services this reads; AppState re-publishes none of their changes.
        Observing(state.connectorHealthService, state.scoutUsageService) { observedBody }
    }

    @ViewBuilder private var observedBody: some View {
        let alerts = ConnectorAlertBanner.ordered(state.connectorHealthService.activeAlerts)
        let usage = state.scoutUsageService
        VStack(alignment: .leading, spacing: 4) {
            EditorialRule().padding(.bottom, 6)
            section(Self.connectorsTitle, line: Self.connectorLine(alerts), warn: !alerts.isEmpty,
                    isOpen: $connectorsOpen) {
                HStack(alignment: .top, spacing: 20) {
                    if !alerts.isEmpty {
                        ConnectorAlertList(alerts: alerts, service: state.connectorHealthService) {}
                            .editorialCard(padding: 0)
                    }
                    ConnectorHealthRailCard()
                        .frame(maxWidth: 420, alignment: .leading)
                }
            }
            section(Self.usageTitle, line: Self.usageLine(usage.summary, error: usage.lastError), warn: false,
                    isOpen: $usageOpen) {
                UsageRailCard()
                    .frame(maxWidth: 420, alignment: .leading)
            }
        }
    }

    private func section<Content: View>(_ title: String, line: String, warn: Bool, isOpen: Binding<Bool>,
                                        @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Button {
                isOpen.wrappedValue.toggle()
            } label: {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    Image(systemName: isOpen.wrappedValue ? "chevron.down" : "chevron.right")
                        .font(DS.font(.caption2, weight: .medium))
                        .foregroundStyle(DS.Ink.p4)
                        .frame(width: 10)
                    Text(title)
                        .font(DS.font(.body, weight: .medium))
                        .foregroundStyle(DS.Ink.p2)
                        .frame(width: 100, alignment: .leading)
                    Text(line)
                        .font(DS.font(.body))
                        .foregroundStyle(warn ? DS.Status.warn : DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.vertical, 5)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("\(title): \(line)")
            .accessibilityValue(isOpen.wrappedValue ? "expanded" : "collapsed")
            .accessibilityAddTraits(.isButton)
            if isOpen.wrappedValue {
                content()
                    .padding(.leading, 22)
                    .padding(.bottom, 8)
            }
        }
    }

    /// The connectors' line: the worst problem and how many more, or that there are none.
    static func connectorLine(_ alerts: [ConnectorAlert]) -> String {
        guard let head = alerts.first else { return "No connector problems in recent runs." }
        let title = Problem(connectorAlert: head).title
        let more = alerts.count - 1
        return more > 0 ? "\(title) (and \(more) more)" : title
    }

    /// The usage line: what Scout's own runs cost today and this week, or why that isn't known.
    static func usageLine(_ summary: UsageSummary?, error: String?) -> String {
        if let summary {
            return "Today \(UsageFormat.shortCost(summary.today)) · this week \(UsageFormat.shortCost(summary.week))"
        }
        return error == nil ? "Not read yet." : "Not available right now."
    }
}
