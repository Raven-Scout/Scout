import SwiftUI

/// "Your other tools": every tool connected to Claude that Scout doesn't read, and a way to add one after seeing
/// what Scout would read from it (#321). The same view in Settings ▸ Engine and on setup's last step. Nothing runs
/// until the owner presses Check, because the check contacts every connected tool.
struct ToolConnectSection: View {
    @ObservedObject var service: ToolConnectService

    /// The parts the owner unticked, and the values typed, for the tool that is open.
    @State private var left: Set<String> = []
    @State private var inputs: [String: [String: String]] = [:]

    @Environment(\.openURL) private var openURL

    static let intro = "Scout can also read other tools you connected to Claude. It only ever reads from them, and "
        + "you see what it would read before you add one."

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            SettingsCard {
                SettingsRow(title: "Your other tools", help: Self.intro) {
                    Button(checkTitle) { Task { await service.check() } }
                        .buttonStyle(.ds(.secondary, size: .small))
                        .disabled(service.work != nil)
                        .accessibilityHint("Asks Claude Code which tools are connected. Adds nothing.")
                }
                if let looked = service.looked {
                    opened(looked.server, looked.look)
                } else if let servers = service.servers {
                    list(servers)
                }
            }
            if let message = service.message {
                Text(verbatim: message)
                    .font(DS.font(.caption))
                    .foregroundStyle(service.failed ? DS.Status.err : DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                    .padding(.horizontal, 4)
                    .accessibilityLabel(Text(verbatim: service.failed ? "Problem: \(message)" : message))
            }
        }
    }

    private var checkTitle: String {
        if service.work == .checking { return "Checking…" }
        return service.servers == nil ? "Check" : "Check again"
    }

    @ViewBuilder private func list(_ servers: [ToolConnect.Server]) -> some View {
        if servers.isEmpty {
            note("Scout already reads every tool you connected to Claude.")
        }
        ForEach(servers) { server in
            SettingsRow(title: server.title, help: server.help) {
                if server.canLook {
                    Button(service.work == .looking(server.name) ? "Looking…" : "See what it reads") {
                        left = []
                        inputs = [:]
                        Task { await service.look(at: server) }
                    }
                    .buttonStyle(.ds(.secondary, size: .small))
                    .disabled(service.work != nil)
                    .accessibilityHint("Shows what Scout would read from \(server.title). Adds nothing.")
                }
            }
        }
        HStack {
            Button("Open Claude's connector page") { openURL(ConnectorDetection.connectorsPage) }
                .buttonStyle(.dsLink)
            Spacer()
        }
        .padding(.vertical, 10)
    }

    @ViewBuilder private func opened(_ server: ToolConnect.Server, _ look: ToolConnect.Look) -> some View {
        switch look {
        case .nothing(let why, let isProblem):
            note(why, color: isProblem ? DS.Status.warn : DS.Ink.p2)
            HStack {
                Button("Back to the list") { service.close() }.buttonStyle(.dsLink)
                Spacer()
            }
            .padding(.bottom, 10)
        case .offers(let offers, let skipped):
            VStack(alignment: .leading, spacing: 12) {
                Text(verbatim: "What Scout would read from \(server.title)")
                    .font(DS.font(.body, weight: .semibold))
                    .foregroundStyle(DS.Ink.p1)
                    .accessibilityAddTraits(.isHeader)
                ForEach(offers) { offer in part(offer) }
                ForEach(skipped, id: \.name) { s in
                    Text(verbatim: "Left out. \(s.text)").font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                }
                if offers.contains(where: \.restricts) {
                    Text(verbatim: "Claude sessions in your Scout folder will then only be able to read from \(server.title), not send or change anything in it.")
                        .font(DS.font(.caption)).foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                HStack(spacing: 10) {
                    Button(service.work == .adding(server.name) ? "Adding…" : "Add to Scout") {
                        let keys = Set(offers.map(\.key)).subtracting(left)
                        Task { await service.add(keys, inputs: inputs) }
                    }
                    .buttonStyle(.ds(.primary, size: .small))
                    .disabled(service.work != nil || offers.allSatisfy { left.contains($0.key) })
                    Button("Back to the list") { service.close() }
                        .buttonStyle(.dsLink)
                        .disabled(service.work != nil)
                    Spacer()
                }
            }
            .padding(.vertical, 12)
        }
    }

    private func part(_ offer: ToolConnect.Offer) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle(isOn: Binding(get: { !left.contains(offer.key) },
                                 set: { on in if on { left.remove(offer.key) } else { left.insert(offer.key) } })) {
                Text(verbatim: offer.name).font(DS.font(.body, weight: .medium)).foregroundStyle(DS.Ink.p1)
            }
            .toggleStyle(.checkbox)
            .disabled(service.work != nil)
            VStack(alignment: .leading, spacing: 4) {
                if !offer.scans.isEmpty { line("Each run reads: \(offer.scans)") }
                if !offer.looksUp.isEmpty { line("When needed, it looks up: \(offer.looksUp)") }
                ForEach(offer.needs, id: \.self) { need in
                    SettingsInput(text: value(offer.key, need), placeholder: ToolConnectService.label(need),
                                  accessibilityLabel: "\(offer.name): \(ToolConnectService.label(need))")
                        .frame(maxWidth: 280)
                }
                DisclosureGroup("The tools it may use") {
                    Text(verbatim: offer.tools.joined(separator: "\n"))
                        .font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .font(DS.font(.caption))
            }
            .padding(.leading, 20)
        }
        .accessibilityElement(children: .contain)
    }

    private func value(_ key: String, _ need: String) -> Binding<String> {
        Binding(get: { inputs[key]?[need] ?? "" }, set: { inputs[key, default: [:]][need] = $0 })
    }

    private func line(_ text: String) -> some View {
        Text(verbatim: text).font(DS.font(.caption)).foregroundStyle(DS.Ink.p2)
            .fixedSize(horizontal: false, vertical: true)
    }

    private func note(_ text: String, color: Color = DS.Ink.p2) -> some View {
        Text(verbatim: text).font(DS.font(.caption)).foregroundStyle(color)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.vertical, 10)
    }
}
