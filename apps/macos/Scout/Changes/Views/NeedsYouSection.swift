import SwiftUI

/// "Needs you", at the top of the Changes page: changes waiting for the owner's OK (Review opens the exact edit),
/// changes that look harmful (See it opens the change, where Undo is), and the one-time question about counting
/// sessions. At most five rows; the rest one click away. Hidden when nothing asks anything.
struct NeedsYouSection: View {
    let items: [NeedsYouItem]
    let vaultDirectory: URL?
    @ObservedObject var decisions: ChangesDecisions
    @ObservedObject var service: ChangesService
    /// Opens a change's detail.
    let onOpen: (String) -> Void

    @State private var reviewing: NeedsOKItem?
    @State private var showsAll = false

    static let reviewPill = "Changes what Scout may do alone"
    static let harmfulLine = "Its trial says it made things worse."

    var body: some View {
        // The sheet hangs off a container that is always present, so it outlives the rows (a decision empties
        // the list while the sheet is still on screen).
        VStack(alignment: .leading, spacing: 0) {
            if !items.isEmpty {
                VStack(alignment: .leading, spacing: 12) {
                    Text(NeedsYou.heading)
                        .dsFont(.body, .serif, weight: .semibold)
                        .foregroundStyle(DS.Attention.you)
                    ForEach(showsAll ? items : NeedsYou.shown(items)) { item in
                        row(item)
                    }
                    let folded = NeedsYou.folded(items)
                    if folded > 0 {
                        Button(showsAll ? "Show fewer" : "Show \(folded) more") { showsAll.toggle() }
                            .buttonStyle(.ds(.secondary, size: .small))
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .editorialCard()
                .accessibilityElement(children: .contain)
                .accessibilityLabel(NeedsYou.heading)
            }
        }
        .sheet(item: $reviewing) { item in
            GovernanceReviewSheet(item: item, vaultDirectory: vaultDirectory, decisions: decisions,
                                  service: service, onClose: { reviewing = nil })
        }
    }

    @ViewBuilder
    private func row(_ item: NeedsYouItem) -> some View {
        switch item {
        case .waiting(let waiting): waitingRow(waiting)
        case .harmful(let change): harmfulRow(change)
        case .consent: ConsentCard(decisions: decisions)
        }
    }

    private func waitingRow(_ item: NeedsOKItem) -> some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: item.summary)
                    .font(DS.font(.label, weight: .semibold))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                if let why = item.whyLine {
                    Text(verbatim: why)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if item.governance { DSPill(Self.reviewPill, tone: .attention) }
            }
            Spacer(minLength: 8)
            Button("Review") { reviewing = item }
                .buttonStyle(.ds(.secondary, size: .small))
                .accessibilityLabel("Review: \(item.summary)")
        }
    }

    private func harmfulRow(_ change: ChangeRow) -> some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: change.summary)
                    .font(DS.font(.label, weight: .semibold))
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                Text(Self.harmfulLine)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
            }
            Spacer(minLength: 8)
            Button("See it") { onOpen(change.id) }
                .buttonStyle(.ds(.secondary, size: .small))
                .accessibilityLabel("See it: \(change.summary)")
        }
    }
}
