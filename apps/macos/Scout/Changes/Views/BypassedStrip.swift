import SwiftUI

/// "Changed its own rules without your OK": run commits the engine's governance backstop flagged (a rule about what
/// Scout may do, or one of those settings, changed directly instead of waiting in "Needs your OK"). Each shows what it
/// touched in plain words; one that is a change on the map opens its detail, where Undo is. Hidden when there are
/// none. When the engine couldn't say (`items` nil) it says so: unknown is never shown as "none".
struct BypassedStrip: View {
    let items: [GovernanceBypass]?
    let onOpen: (String) -> Void

    static let maxShown = 5
    static func title(_ count: Int) -> String { "Changed its own rules without your OK (\(count))" }
    static let settingsNote = "A settings change: it can't be undone here. Change the setting back by hand."
    static let unknownNote = "Couldn't check whether Scout changed its own rules without your OK."

    /// Newest first, leaving out the ones the engine says were already undone (the digest card counts the same).
    static func open(_ items: [GovernanceBypass]) -> [GovernanceBypass] {
        items.filter { !$0.undone }.sorted { $0.ts > $1.ts }
    }

    /// "Changed privacy rules and who approves what": built from the reasons, never from the run's own summary of
    /// its commit, which can name files or say anything.
    static func touchedLine(_ item: GovernanceBypass) -> String {
        let words = item.reasonWords
        switch words.count {
        case 0: return "Changed its own rules"
        case 1: return "Changed \(words[0])"
        default: return "Changed \(words.dropLast().joined(separator: ", ")) and \(words[words.count - 1])"
        }
    }

    var body: some View {
        if let items {
            listed(Self.open(items))
        } else {
            Text(Self.unknownNote)
                .font(DS.font(.label))
                .foregroundStyle(DS.Ink.p3)
                .frame(maxWidth: .infinity, alignment: .leading)
                .editorialCard()
        }
    }

    @ViewBuilder
    private func listed(_ shown: [GovernanceBypass]) -> some View {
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
                Text(verbatim: Self.touchedLine(item))
                    .font(DS.font(.label, weight: .semibold))
                    .foregroundStyle(DS.Ink.p1)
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
                    .accessibilityLabel("Open: \(Self.touchedLine(item))")
            }
        }
    }
}
