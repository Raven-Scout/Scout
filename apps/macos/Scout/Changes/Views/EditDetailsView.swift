import AppKit
import SwiftUI

/// "Technical details": the exact lines a change added and removed, closed until the owner opens it. Opening it
/// is what asks the engine for the edit. Added lines are tinted green and removed lines red (each also starts
/// with its own + or −), in a box that scrolls once it is taller than `maxLinesHeight`; a long edit shows its
/// first lines until "Show all".
struct EditDetailsView: View {
    let state: ChangeDetailModel.DiffState
    /// The edit as parsed lines; nil until it has loaded, and when the change has none.
    let edit: EditSummary?
    /// Asks for the edit. Called when the section is opened with nothing loaded yet.
    let load: () -> Void

    @State private var isOpen = false
    @State private var showsAll = false

    static let title = "Technical details"
    static let loadingMessage = "Reading the exact edit\u{2026}"
    static let emptyMessage = "Scout has no line-by-line record of this change."
    static let caption = "The exact lines this change added (+) and removed (\u{2212})."
    static let maxLinesHeight: CGFloat = 280

    /// Opening the section asks for the edit unless it is already here or on its way.
    static func loadsOnOpen(_ state: ChangeDetailModel.DiffState) -> Bool {
        switch state {
        case .idle, .failed: return true
        case .loading, .loaded: return false
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button {
                isOpen.toggle()
                if isOpen, Self.loadsOnOpen(state) { load() }
            } label: {
                // The whole line is the button, as on the task card's context note: a `DisclosureGroup` label
                // takes no clicks on macOS, only its small arrow.
                HStack(spacing: 6) {
                    Image(systemName: "chevron.right")
                        .font(DS.font(.caption2, weight: .semibold))
                        .foregroundStyle(DS.Ink.p4)
                        .rotationEffect(.degrees(isOpen ? 90 : 0))
                        .accessibilityHidden(true)
                    Text(Self.title)
                        .font(DS.font(.label, weight: .medium))
                        .foregroundStyle(DS.Ink.p2)
                }
                .padding(.vertical, 2)
            }
            .buttonStyle(.plainHit)
            .accessibilityLabel(Self.title)
            .accessibilityValue(isOpen ? "Expanded" : "Collapsed")
            if isOpen { opened }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder
    private var opened: some View {
        switch state {
        case .idle, .loading:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small)
                Text(Self.loadingMessage).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
            }
        case .failed(let words):
            Text(words)
                .font(DS.font(.label))
                .foregroundStyle(DS.Status.err)
                .fixedSize(horizontal: false, vertical: true)
        case .loaded(let text):
            if let edit, !edit.lines.isEmpty {
                lines(edit, raw: text)
            } else {
                Text(Self.emptyMessage).font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
            }
        }
    }

    private func lines(_ edit: EditSummary, raw: String) -> some View {
        let visible = edit.visibleLines(showAll: showsAll)
        return VStack(alignment: .leading, spacing: 6) {
            Text(edit.cut ? "\(Self.caption) \(EditSummary.cutNote)" : Self.caption)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
            FittedScrollView(maxHeight: Self.maxLinesHeight, estimate: 120) {
                // Every line is laid out when there are few; a long edit shown in full builds its rows as they
                // scroll in.
                if visible.count <= EditSummary.foldedLineCount {
                    VStack(alignment: .leading, spacing: 0) { rows(visible) }.padding(.vertical, 6)
                } else {
                    LazyVStack(alignment: .leading, spacing: 0) { rows(visible) }.padding(.vertical, 6)
                }
            }
            .background(DS.Paper.raised)
            .clipShape(RoundedRectangle(cornerRadius: 6))
            .accessibilityElement(children: .contain)
            .accessibilityLabel("The exact edit")
            HStack(spacing: 10) {
                if edit.foldedAwayCount > 0 {
                    Button(showsAll ? "Show fewer lines" : EditSummary.showAllLabel(edit.lines.count)) { showsAll.toggle() }
                        .buttonStyle(.ds(.secondary, size: .small))
                }
                Button("Copy") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(raw, forType: .string)
                }
                .buttonStyle(.ds(.secondary, size: .small))
                .accessibilityLabel("Copy the exact edit")
            }
        }
    }

    private func rows(_ lines: [EditSummary.Line]) -> some View {
        ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
            Text(verbatim: line.text.isEmpty ? " " : line.text)
                .dsFont(.caption, .mono)
                .foregroundStyle(Self.ink(line.kind))
                .textSelection(.enabled)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 8)
                .padding(.vertical, 1)
                .background(Self.tint(line.kind))
        }
    }

    static func ink(_ kind: EditSummary.LineKind) -> Color {
        kind == .header ? DS.Ink.p3 : DS.Ink.p1
    }

    static func tint(_ kind: EditSummary.LineKind) -> Color {
        switch kind {
        case .added: return DS.Status.ok.opacity(0.16)
        case .removed: return DS.Status.err.opacity(0.14)
        case .context, .header: return .clear
        }
    }
}
