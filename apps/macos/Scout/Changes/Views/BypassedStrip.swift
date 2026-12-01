import SwiftUI

/// "Changed its own rules without your OK": run commits the engine's governance backstop flagged (a rule about what
/// Scout may do, or one of those settings, changed directly instead of waiting in "Needs your OK"). Each shows what it
/// touched in plain words; one that is a change on the map opens its detail, where Undo is. Hidden when there are
/// none or the engine couldn't say.
struct BypassedStrip: View {
    let items: [GovernanceBypass]
    let changes: [ChangeRow]
    let onOpen: (String) -> Void

    static let maxShown = 5
    static func title(_ count: Int) -> String { "Changed its own rules without your OK (\(count))" }
    static let settingsNote = "A settings change: undo it in scout-config.yaml by hand."

    /// Newest first, leaving out the ones already rolled back.
    static func open(_ items: [GovernanceBypass], changes: [ChangeRow]) -> [GovernanceBypass] {
        let rolledBack = Set(changes.filter { $0.test.rolledBackBy != nil }.map(\.id))
        return items.filter { $0.change.map { !rolledBack.contains($0) } ?? true }.sorted { $0.ts > $1.ts }
    }

    /// "Touched privacy rules and who approves what".
    static func touchedLine(_ item: GovernanceBypass) -> String {
        let words = item.reasonWords
        switch words.count {
        case 0: return "Touched its own rules"
        case 1: return "Touched \(words[0])"
        default: return "Touched \(words.dropLast().joined(separator: ", ")) and \(words[words.count - 1])"
        }
    }

    var body: some View {
        let shown = Self.open(items, changes: changes)
        if !shown.isEmpty {
            VStack(alignment: .leading, spacing: 10) {
                Text(Self.title(shown.count))
                    .dsFont(.body, .serif, weight: .semibold)
                    .foregroundStyle(DS.Attention.you)
                ForEach(shown.prefix(Self.maxShown)) { item in row(item) }
                if shown.count > Self.maxShown {
                    Text("and \(shown.count - Self.maxShown) more in the list below")
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .editorialCard()
            .accessibilityElement(children: .contain)
            .accessibilityLabel(Self.title(shown.count))
        }
    }

    private func row(_ item: GovernanceBypass) -> some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: item.summary)
                    .font(DS.font(.label, weight: .semibold))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                Text(verbatim: Self.touchedLine(item))
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
                if item.change == nil {
                    Text(Self.settingsNote)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                }
            }
            Spacer(minLength: 8)
            if let change = item.change {
                Button("Open") { onOpen(change) }
                    .buttonStyle(.ds(.secondary, size: .small))
                    .accessibilityLabel("Open: \(item.summary)")
            }
        }
    }
}
