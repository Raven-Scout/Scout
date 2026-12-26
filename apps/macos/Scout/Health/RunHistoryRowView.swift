import SwiftUI

/// One row of the Health page's history (`RunHistory.Row`): the day or stretch, a small bar
/// with one mark per run (filled for a run that finished), and what happened in one line.
/// A click opens the row's runs, which are built only then.
struct RunHistoryRowView: View {
    let row: RunHistory.Row
    @Binding var isOpen: Bool
    let logsDirectory: URL?
    /// Opens one run's details in the full run list.
    let openDetail: (RunLedgerEntry) -> Void

    /// The bar draws at most this many marks; a longer day ends in "+N". With "+N" they fit
    /// `marksWidth`, so the bar never runs into the sentence beside it.
    static let maxMarks = 18
    /// One mark and the gap after it.
    static let markPitch: CGFloat = 7
    static let marksWidth: CGFloat = 150

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button {
                isOpen.toggle()
            } label: {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    Image(systemName: isOpen ? "chevron.down" : "chevron.right")
                        .font(DS.font(.caption2, weight: .medium))
                        .foregroundStyle(DS.Ink.p4)
                        .frame(width: 10)
                        .opacity(row.counts.total == 0 ? 0 : 1)
                    Text(row.label)
                        .font(DS.font(.body, weight: row.isToday ? .semibold : .medium))
                        .foregroundStyle(DS.Ink.p1)
                        .frame(width: 170, alignment: .leading)
                    marks
                        .frame(width: Self.marksWidth, alignment: .leading)
                        // Level with the date, whatever the bar holds.
                        .alignmentGuide(.firstTextBaseline) { $0[.bottom] - 2 }
                    Text(Self.keepingGroupsTogether(row.sentence))
                        .font(DS.font(.body))
                        .foregroundStyle(row.noRunGotThrough ? DS.Status.err : DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.vertical, 7)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit)
            .disabled(row.counts.total == 0)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("\(row.label): \(row.sentence)")
            .accessibilityValue(row.counts.total == 0 ? "" : (isOpen ? "expanded" : "collapsed"))
            .accessibilityHint(row.counts.total == 0 ? "" : (isOpen ? "Hides this day's runs" : "Shows this day's runs"))

            if isOpen {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(row.runs) { entry in
                        // A single day's runs show their time only; the row names the day.
                        RunLedgerRow(line: HealthPanelModel.line(entry), logsDirectory: logsDirectory,
                                     openDetail: { openDetail(entry) }, timeOnly: !row.isStretch)
                    }
                }
                .padding(.leading, 22)
                .padding(.bottom, 6)
            }
        }
    }

    private var marks: some View {
        let all = row.marks
        let shown = all.prefix(Self.maxMarks)
        return HStack(alignment: .center, spacing: Self.markPitch - 5) {
            ForEach(Array(shown.enumerated()), id: \.offset) { _, mark in
                markView(mark)
            }
            if all.count > shown.count {
                Text("+\(all.count - shown.count)")
                    .font(DS.font(.caption2))
                    .foregroundStyle(DS.Ink.p4)
                    .padding(.leading, 2)
            }
            if all.isEmpty {
                Text("—").font(DS.font(.caption)).foregroundStyle(DS.Ink.p4)
            }
        }
        .accessibilityHidden(true)
    }

    /// The sentence with the spaces inside each "(…)" made unbreakable, so a long line wraps
    /// between its parts ("· 2 skipped (…)") and never in the middle of a bracket.
    static func keepingGroupsTogether(_ sentence: String) -> String {
        var depth = 0
        return String(sentence.map { character -> Character in
            if character == "(" { depth += 1 }
            if character == ")" { depth = max(0, depth - 1) }
            return depth > 0 && character == " " ? "\u{00A0}" : character
        })
    }

    @ViewBuilder
    private func markView(_ mark: RunHistory.Mark) -> some View {
        let shape = RoundedRectangle(cornerRadius: 1.5)
        switch mark {
        case .finished:
            shape.fill(DS.Status.ok).frame(width: 5, height: 11)
        case .failed:
            shape.strokeBorder(DS.Status.err, lineWidth: 1).frame(width: 5, height: 11)
        case .skipped:
            shape.strokeBorder(DS.Ink.p4, lineWidth: 1).frame(width: 5, height: 11)
        }
    }
}

/// Opens a run a notification asked for (`AppState.pendingRunToOpen`) and clears the request,
/// even when the run no longer resolves, so it can't fire later by surprise. Its own view, so
/// only it follows `AppState`, not the whole Health page.
struct PendingRunOpener: View {
    @EnvironmentObject var state: AppState
    let open: (Run.ID) -> Void

    var body: some View {
        Color.clear
            .frame(width: 0, height: 0)
            .accessibilityHidden(true)
            .task { take() }
            .onChange(of: state.pendingRunToOpen) { _, _ in take() }
    }

    private func take() {
        guard let id = state.pendingRunToOpen else { return }
        state.pendingRunToOpen = nil
        open(id)
    }
}
