import SwiftUI

/// Settings ▸ General ▸ Tools: what setup's Connectors step asked, changeable afterwards. Somebody who connects
/// Slack a week later turns it on here; before, that took editing scout-config.yaml.
struct ConnectorToolsSection: View {
    @ObservedObject var service: ConnectorToolsService
    /// The tool being turned on that still needs something from the owner.
    @State private var asking: String?
    @State private var inputs: [String: String] = [:]
    @Environment(\.openURL) private var openURL

    static let inputLabels: [String: (label: String, placeholder: String)] = [
        "user_slack_id": ("Slack member ID", "U0123456789"),
        "github_username": ("GitHub username", "alex"),
        "github_repos": ("GitHub repos to watch (comma-separated)", "example-org/app,example-org/api"),
    ]

    var body: some View {
        SettingsCard {
            SettingsRow(title: "Tools Scout reads",
                        help: "Connect a tool to Claude first, then turn it on here. The next run reads it.") {
                HStack(spacing: 8) {
                    Button("Connect a tool…") { openURL(ConnectorDetection.connectorsPage) }
                        .buttonStyle(.ds(.secondary, size: .small))
                        .accessibilityHint("Opens Claude's connector settings in your browser.")
                    Button(service.work == .checking ? "Checking…" : "Check again") { Task { await service.refresh() } }
                        .buttonStyle(.ds(.secondary, size: .small))
                        .disabled(service.work != nil)
                }
            }
            if let note = service.note {
                Text(note).font(DS.font(.caption)).foregroundStyle(DS.Status.warn)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.bottom, 12)
            }
            ForEach(service.tools?.rows ?? []) { tool in
                SettingsRow(title: tool.name, help: service.work == .changing(tool.key) ? "Changing…" : tool.help) {
                    SettingsToggle(isOn: Binding(get: { tool.on || asking == tool.key }, set: { change(tool, to: $0) }))
                        .disabled(service.work != nil)
                }
                if asking == tool.key { questions(tool) }
            }
        }
        .task { if service.tools == nil { await service.refresh() } }
    }

    private func change(_ tool: ConnectorTools.Tool, to on: Bool) {
        if on, !tool.inputs.isEmpty {
            inputs = tool.inputs
            asking = tool.key
        } else if asking == tool.key {
            asking = nil   // turned back off before it was saved
        } else {
            Task { await service.set(tool, on: on) }
        }
    }

    private func questions(_ tool: ConnectorTools.Tool) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(tool.inputs.keys.sorted(), id: \.self) { name in
                let words = Self.inputLabels[name] ?? (name, "")
                TextField(words.label, text: Binding(get: { inputs[name] ?? "" }, set: { inputs[name] = $0 }),
                          prompt: Text(words.placeholder))
                    .textFieldStyle(.roundedBorder)
                    .accessibilityLabel(words.label)
                Text(words.label).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3).accessibilityHidden(true)
            }
            if tool.key == "slack" {
                Text("In Slack, open your profile, press ⋮, then Copy member ID. Without it, Scout can't look for your mentions.")
                    .font(DS.font(.caption)).foregroundStyle(DS.Ink.p3).fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 8) {
                Button("Turn on \(tool.name)") {
                    let given = inputs
                    asking = nil
                    Task { await service.set(tool, on: true, inputs: given) }
                }
                .buttonStyle(.ds(.primary, size: .small))
                Button("Cancel") { asking = nil }.buttonStyle(.ds(.secondary, size: .small))
            }
        }
        .padding(.vertical, 12)
    }
}
