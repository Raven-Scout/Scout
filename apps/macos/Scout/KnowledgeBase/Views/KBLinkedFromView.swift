import SwiftUI

/// "Linked from" at the foot of an open note: the other notes that link to
/// it, each with the line that links. Closed until asked for, so the
/// excerpts are only read when someone wants them; the count shows either
/// way. Replaces the Links / Graph side panel: the map is "Connections".
struct KBLinkedFromView: View {
    let relPath: String
    @ObservedObject var service: KnowledgeBaseService
    let onNavigate: (String) -> Void

    @State private var isOpen = false

    /// "Linked from 3 notes", "Linked from 1 note", "No other note links here".
    static func heading(count: Int) -> String {
        switch count {
        case 0: return "No other note links here"
        case 1: return "Linked from 1 note"
        default: return "Linked from \(count) notes"
        }
    }

    var body: some View {
        let count = service.backlinkCount(for: relPath)
        VStack(alignment: .leading, spacing: 0) {
            EditorialRule()
            if count == 0 {
                Text(Self.heading(count: 0))
                    .font(DS.font(.caption)).foregroundStyle(DS.Ink.p4)
                    .padding(.horizontal, 20).padding(.vertical, 8)
            } else {
                Button { isOpen.toggle() } label: {
                    HStack(spacing: 6) {
                        Image(systemName: isOpen ? "chevron.down" : "chevron.right")
                            .font(DS.font(.caption2)).foregroundStyle(DS.Ink.p4)
                            .accessibilityHidden(true)
                        Text(Self.heading(count: count))
                            .font(DS.font(.caption, weight: .semibold)).foregroundStyle(DS.Ink.p2)
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .padding(.horizontal, 20).padding(.vertical, 8)
                .accessibilityLabel(Self.heading(count: count))
                .accessibilityHint(isOpen ? "Hides the notes" : "Shows the notes")
                if isOpen {
                    ScrollView {
                        LazyVStack(alignment: .leading, spacing: 8) {
                            ForEach(service.backlinks(for: relPath)) { bl in
                                Self.row(bl) { onNavigate(bl.path) }
                            }
                        }
                        .padding(.horizontal, 20).padding(.bottom, 10)
                    }
                    .frame(maxHeight: 220)
                }
            }
        }
        .onChange(of: relPath) { _, _ in isOpen = false }
    }

    /// One linking note: its name, then the line that links, as plain text.
    static func row(_ bl: KBBacklink, open: @escaping () -> Void) -> some View {
        Button(action: open) {
            VStack(alignment: .leading, spacing: 2) {
                Text(bl.name)
                    .font(DS.font(.caption, weight: .semibold)).foregroundStyle(DS.Accent.ink)
                    .lineLimit(1).truncationMode(.middle)
                if !bl.excerpt.isEmpty {
                    Text(PlainText.strippingMarkdown(bl.excerpt))
                        .font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                        .lineLimit(2).fixedSize(horizontal: false, vertical: true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(bl.path)
    }
}
