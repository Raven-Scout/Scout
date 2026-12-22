import SwiftUI

/// Settings > Action Items: which view the page opens with, how its rows are
/// ordered and what a closed row shows, all kept in `scout-display.json` in the
/// vault root (#52). The file's grouping and Done-range values belonged to
/// views that are gone: they are read and kept but not offered here.
struct ActionItemsDisplaySection: View {
    @EnvironmentObject var service: DisplayProfileService

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            SettingsCard {
                SettingsRow(
                    title: "Default view",
                    help: "What Action Items opens with. The List / Board switch on the page changes it until you quit."
                ) {
                    // A file that says "topics" opens the List, so it reads as List here.
                    Picker("", selection: defaultView) {
                        ForEach(ActionItemsViewMode.offeredCases) { Text($0.displayName).tag($0) }
                    }
                    .labelsHidden()
                    .labelledBySettingsRow()
                    .pickerStyle(.menu)
                    .fixedSize()
                }
                SettingsRow(
                    title: "Sort",
                    help: "The order of items in each section or column. Focus keeps Scout's order."
                ) {
                    picker(\.sort, ActionItemsDisplay.Sort.allCases) { $0.displayName }
                }
                SettingsRow(
                    title: "Density",
                    help: "Compact drops the line of detail under each title."
                ) {
                    picker(\.density, ActionItemsDisplay.Density.allCases) { $0.displayName }
                }
                SettingsRow(title: "References", help: "Linear, GitHub, Slack and other links on a closed row.") {
                    SettingsToggle(isOn: service.binding(\.fields.refs))
                }
                SettingsRow(title: "Snooze date", help: "The snooze date on a closed row.") {
                    SettingsToggle(isOn: service.binding(\.fields.snooze))
                }
                SettingsRow(title: "Comment count", help: "How many comments an item has, on a closed row.") {
                    SettingsToggle(isOn: service.binding(\.fields.comments))
                }
                SettingsRow(title: "Planned time", help: "The /scout-plan block, estimate and actual time on a row.") {
                    SettingsToggle(isOn: service.binding(\.fields.plan))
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

    private var defaultView: Binding<ActionItemsViewMode> {
        let stored = service.binding(\.defaultView)
        return Binding(get: { stored.wrappedValue.offered }, set: { stored.wrappedValue = $0 })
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
