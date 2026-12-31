import SwiftUI

/// The optional weekly usage count's switch, with the whole message behind a disclosure. Shown in
/// Settings ▸ General and, to an owner who hasn't answered yet, on setup's last step. Off until they turn it on.
struct UsageCountPanel: View {
    @ObservedObject var service: UsageCountService

    var body: some View {
        SettingsCard {
            if let status = service.status {
                SettingsRow(title: UsageCount.title, help: service.lastError ?? status.switchHelp) {
                    SettingsToggle(isOn: Binding(get: { status.enabled }, set: { on in Task { await service.set(on) } }))
                        .disabled(service.working)
                }
                DisclosureGroup("See exactly what is sent") {
                    Text(verbatim: status.message + "\n\nTo: " + status.url)
                        .font(DS.font(.caption, .mono))
                        .foregroundStyle(DS.Ink.p2)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.top, 6)
                }
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p2)
                .padding(.vertical, 10)
            } else {
                SettingsRow(title: UsageCount.title, help: service.lastError ?? "Checking…") { EmptyView() }
            }
        }
        .task { if service.status == nil { await service.refresh() } }
    }
}

/// Today's one question about the usage count, for an owner who set Scout up before it existed or skipped it in
/// setup. Either answer is stored by the engine, so it never comes back; closing it is a no.
struct UsageCountQuestionBanner: View {
    @ObservedObject var service: UsageCountService

    static let accessibilityIdentifier = "usage-count-question-banner"

    var body: some View {
        Group {
            if service.status?.mayAsk == true {
                DSBanner(tone: .info, title: UsageCount.question,
                         message: UsageCount.help + " " + UsageCount.whereToChange,
                         actions: [ProblemAction(UsageCount.yes) { answer(true) },
                                   ProblemAction(UsageCount.no) { answer(false) }],
                         onDismiss: { answer(false) })
                    .disabled(service.working)
                    .accessibilityIdentifier(Self.accessibilityIdentifier)
                    .padding(.bottom, 16)
            }
        }
        .task { if service.status == nil { await service.refresh() } }
    }

    private func answer(_ share: Bool) { Task { await service.set(share) } }
}
