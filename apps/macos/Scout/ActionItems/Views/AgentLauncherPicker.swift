import SwiftUI

/// The launcher selection shared by the row and global agent bars.
struct AgentLauncherPicker: View {
    @Binding var selection: String
    let offersSession: Bool

    var body: some View {
        // Size the native picker by its selected label, rather than its longest menu entry.
        Text(AgentLauncher.label(for: AgentLauncher.choice(selection, offersSession: offersSession)))
            .padding(.horizontal, 18)
            .frame(height: DS.fieldHeight)
            .hidden()
            .accessibilityHidden(true)
            .overlay {
                Picker("Where to start the session", selection: Binding(
                    get: { AgentLauncher.choice(selection, offersSession: offersSession) }, set: { selection = $0 }
                )) {
                    Text(AgentLauncher.label(for: "code")).tag("code")
                    if offersSession {
                        Text(AgentLauncher.label(for: "session")).tag("session")
                    }
                    Text(AgentLauncher.label(for: "cli")).tag("cli")
                    Text(AgentLauncher.label(for: "chat")).tag("chat")
                    Text(AgentLauncher.label(for: "cowork")).tag("cowork")
                }
                .labelsHidden()
                .pickerStyle(.menu)
                .frame(maxWidth: .infinity)
            }
            .font(DS.font(.label, weight: .medium))
            .fixedSize()
    }
}
