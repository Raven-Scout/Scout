import SwiftUI

/// Settings > Action Items: the default view plus the options of the page's
/// View menu, all kept in `scout-display.json` in the vault root (#52).
struct ActionItemsDisplaySection: View {
    @EnvironmentObject var service: DisplayProfileService

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            SettingsCard {
                SettingsRow(
                    title: "Default view",
                    help: "What the Daily Briefing opens in. The view switch on the page only changes the current view."
                ) {
                    picker(\.defaultView, ActionItemsViewMode.allCases) { $0.displayName }
                }
                SettingsRow(
                    title: "Sort",
                    help: "List and Board: order of action items in each section and column. Workstreams keeps its own order."
                ) {
                    picker(\.sort, ActionItemsDisplay.Sort.allCases) { $0.displayName }
                }
                SettingsRow(
                    title: "Group",
                    help: "List: by section, or one list of open action items. Each row keeps its priority dot."
                ) {
                    picker(\.grouping, ActionItemsDisplay.Grouping.allCases) { $0.displayName }
                }
                SettingsRow(
                    title: "Density",
                    help: "List and Board: Compact hides the summary line under each action item."
                ) {
                    picker(\.density, ActionItemsDisplay.Density.allCases) { $0.displayName }
                }
                SettingsRow(title: "References", help: "List and Board: Linear, GitHub, Slack and other links on action item rows.") {
                    SettingsToggle(isOn: service.binding(\.fields.refs))
                }
                SettingsRow(title: "Snooze date", help: "List and Board: the snooze date on action item rows.") {
                    SettingsToggle(isOn: service.binding(\.fields.snooze))
                }
                SettingsRow(title: "Comment count", help: "List and Board: how many comments an action item has, on its row.") {
                    SettingsToggle(isOn: service.binding(\.fields.comments))
                }
                SettingsRow(title: "Planned time", help: "List: the /scout-plan block, estimate and actual time on a row.") {
                    SettingsToggle(isOn: service.binding(\.fields.plan))
                }
                SettingsRow(title: "Done range", help: "Workstreams: how far back the Done list goes. Clicking the range above the Done list changes it too.") {
                    Picker("", selection: service.binding(\.topics.doneRange)) {
                        ForEach(DoneRange.allCases, id: \.self) { Text($0.label.capitalizedFirst).tag($0) }
                    }
                    .labelsHidden()
                    .labelledBySettingsRow()
                    .pickerStyle(.menu)
                    .fixedSize()
                }
            }
            Text("Saved in \(path)")
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p4)
            if let warning {
                Text(warning)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.warn)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func picker<V: Hashable & Identifiable>(
        _ keyPath: WritableKeyPath<ActionItemsDisplay, V>,
        _ options: [V],
        label: @escaping (V) -> String
    ) -> some View {
        Picker("", selection: service.binding(keyPath)) {
            ForEach(options) { Text(label($0)).tag($0) }
        }
        .labelsHidden()
        .labelledBySettingsRow()
        .pickerStyle(.menu)
        .fixedSize()
    }

    private var path: String {
        (service.fileURL.path as NSString).abbreviatingWithTildeInPath
    }

    private var warning: String? {
        var lines: [String] = []
        switch service.status {
        case .ok(let warnings) where !warnings.isEmpty:
            lines.append("Ignored in the file: " + warnings.joined(separator: "; ") + ".")
        case .unreadable(let reason):
            lines.append("Can't read the file: \(reason). Fix or delete it to save changes again.")
        case .unsupportedSchema(let found):
            lines.append("Written by a newer Scout (schema \(found)). Changes here won't be saved.")
        case .ok:
            break
        }
        if let error = service.writeError {
            lines.append("Couldn't save: \(error)")
        }
        return lines.isEmpty ? nil : lines.joined(separator: "\n")
    }
}

private extension String {
    /// "last 7 days" → "Last 7 days".
    var capitalizedFirst: String { prefix(1).uppercased() + dropFirst() }
}
