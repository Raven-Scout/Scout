import SwiftUI

/// One change in the list: what it did, why when the engine recorded a reason, and a pill only when its test
/// has something to say. Pressing it opens the change's detail; a change whose detail would say no more than the
/// card (`onOpen` nil) is plain text, not a button.
struct ChangeCard: View {
    let row: ChangeRow
    let onOpen: (() -> Void)?

    /// Newest first; ties keep the engine's order.
    static func newestFirst(_ rows: [ChangeRow]) -> [ChangeRow] {
        rows.enumerated().sorted { a, b in
            a.element.ts != b.element.ts ? a.element.ts > b.element.ts : a.offset < b.offset
        }.map(\.element)
    }

    /// The icon for a kind of change; anything unknown gets a plain pencil.
    static func symbol(forKind kind: String) -> String {
        switch kind {
        case "brain-edit": return "brain"
        case "driver": return "gearshape"
        case "kb-structure": return "folder"
        case "phase": return "list.bullet.rectangle"
        case "rollback": return "arrow.uturn.backward"
        case "upgrade": return "arrow.up.circle"
        case "wishlist-done": return "checkmark.seal"
        default: return "square.and.pencil"
        }
    }

    var body: some View {
        if let onOpen {
            Button(action: onOpen) { content.contentShape(Rectangle()) }
                .buttonStyle(.plain)
                .editorialCard()
                .accessibilityElement(children: .combine)
                .accessibilityLabel(Self.spokenLabel(row))
                .accessibilityHint("Opens the details")
        } else {
            content
                .editorialCard()
                .accessibilityElement(children: .combine)
                .accessibilityLabel(Self.spokenLabel(row))
        }
    }

    private var content: some View {
        HStack(alignment: .top, spacing: 12) {
            Image(systemName: Self.symbol(forKind: row.kind))
                .foregroundStyle(DS.Ink.p3)
                .frame(width: 20)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                Text(verbatim: row.summary)
                    .font(DS.font(.label, weight: .semibold))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                if let reason = DetailModel.gloss(row.why) {
                    Text(verbatim: reason)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                Text(row.ts.formatted(.dateTime.month(.abbreviated).day()))
                    .font(DS.font(.caption2))
                    .foregroundStyle(DS.Ink.p4)
            }
            Spacer(minLength: 8)
            VStack(alignment: .trailing, spacing: 6) {
                VerdictPill(test: row.test)
                if !row.governanceBypass.isEmpty {
                    DSPill(Self.bypassPill, tone: .warn, symbol: "exclamationmark.shield")
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The pill on a change the engine flagged as changing a rule without asking.
    static let bypassPill = "Without asking"

    /// What a screen reader says: the summary, then the reason, the verdict and the flag, each only when there
    /// is one. Never an id.
    static func spokenLabel(_ row: ChangeRow) -> String {
        var parts = [row.summary]
        if let reason = DetailModel.gloss(row.why) { parts.append(reason) }
        if let verdict = VerdictPill.spokenLabel(row.test) { parts.append(verdict) }
        if !row.governanceBypass.isEmpty { parts.append(FlaggedEdits.title) }
        return parts.joined(separator: ". ")
    }
}
