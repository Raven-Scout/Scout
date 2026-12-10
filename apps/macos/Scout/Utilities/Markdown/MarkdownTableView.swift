import SwiftUI

/// Counts the cell measurements a table's layout makes. A test sets one in the environment; nothing else does.
final class TableMeasureCounter {
    var count = 0
}

private struct TableMeasureCounterKey: EnvironmentKey {
    static let defaultValue: TableMeasureCounter? = nil
}

extension EnvironmentValues {
    var tableMeasureCounter: TableMeasureCounter? {
        get { self[TableMeasureCounterKey.self] }
        set { self[TableMeasureCounterKey.self] = newValue }
    }
}

/// A pipe table, drawn like `MeetingsTableView`: the header in the label style over a hairline, cells as
/// inline Markdown, a hairline under each row. One layout wraps the cells to the column; the table is wider
/// than the column only when the longest unbreakable word of each column, side by side, is. Only then does
/// the scroll view around it scroll (and show a scroller): a table that fits sits in a disabled one.
struct MarkdownTableView: View {
    let headers: [String]
    let rows: [[String]]
    let reading: MarkdownBodyView.Reading

    @Environment(\.tableMeasureCounter) private var counter
    /// The table is wider than the scroll view around it. Set when the scroll view's content or container
    /// size changes, never by scrolling.
    @State private var overflows = false

    var body: some View {
        // Reading the scale registers a dependency, so a change of Settings > Text size rebuilds the layout
        // (`.id`) and its cell measurements with it.
        let key = Self.layoutKey(scale: TextScale.shared.factor, reading: reading)
        ScrollView(.horizontal) {
            MarkdownTableLayout(columns: headers.count, counter: counter) {
                // The column's width, read from the scroll view's own width (see `MarkdownTableLayout`).
                Color.clear.frame(height: 0).containerRelativeFrame(.horizontal)
                    .accessibilityHidden(true)
                ForEach(Array(([headers] + rows).enumerated()), id: \.offset) { rowIndex, row in
                    ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
                        if rowIndex == 0 {
                            cellText(cell)
                                .textCase(.uppercase)
                                .font(DS.font(.caption, weight: .medium))
                                .tracking(0.05 * 11)
                                .foregroundStyle(DS.Ink.p4)
                                // As typed, not spelled out in capitals, and without the Markdown marks.
                                .accessibilityElement(children: .ignore)
                                .accessibilityLabel(Self.plain(cell))
                                .accessibilityAddTraits(.isHeader)
                        } else {
                            cellText(cell)
                                .dsReading(reading.text, lineHeight: reading.lineHeight)
                                .foregroundStyle(reading.ink)
                                .textSelection(.enabled)
                        }
                    }
                    EditorialRule()
                        .accessibilityHidden(true)
                }
            }
            .id(key)
        }
        .scrollBounceBehavior(.basedOnSize, axes: .horizontal)
        .scrollDisabled(!overflows)
        .scrollIndicators(overflows ? .automatic : .never, axes: .horizontal)
        .onScrollGeometryChange(for: Bool.self) { $0.contentSize.width > $0.containerSize.width + 0.5 } action: { _, now in
            overflows = now
        }
        .accessibilityIdentifier(overflows ? "markdown-table-scrolls" : "markdown-table-fits")
        .accessibilityElement(children: .contain)
    }

    /// What the layout's cache is valid for: the text size and the reading style.
    nonisolated static func layoutKey(scale: CGFloat, reading: MarkdownBodyView.Reading) -> String {
        "\(scale)|\(reading.text)|\(reading.lineHeight ?? 0)|\(reading.fullInk)"
    }

    /// A cell's text. Its longest word sits beside it, hidden and never wrapping, so the cell is never
    /// narrower than that word (a `Text` asked for no width would break inside it) and the table scrolls
    /// sideways instead of cutting the word. A few points of slack cover bold and code, which the plain
    /// text does not measure.
    private func cellText(_ cell: String) -> some View {
        ZStack(alignment: .topLeading) {
            InlineMarkdownText(cell)
            Text(Self.longestWord(of: cell))
                .fixedSize()
                .padding(.trailing, 4)
                .textSelection(.disabled)
                .hidden()
                .accessibilityHidden(true)
        }
    }

    /// A cell's text without its Markdown marks, as it reads.
    nonisolated static func plain(_ cell: String) -> String {
        String(InlineMarkdownText.attributedString(for: cell).characters)
    }

    /// The longest word of the cell once its inline Markdown is resolved (a link's label, not its URL).
    nonisolated static func longestWord(of cell: String) -> String {
        plain(cell).components(separatedBy: .whitespacesAndNewlines).max { $0.count < $1.count } ?? ""
    }
}

/// The grid of a Markdown table. Its subviews are a probe that is as wide as the scroll view around the
/// table, then, row by row, the cells of the header and of each body row followed by that row's hairline.
///
/// Each column is at least as wide as its longest unbreakable word and at most 320 points (its longest cell,
/// capped). Given a width (the proposal, else the probe's) the columns share it: they wrap as far as the
/// width asks, down to their longest word, and spread out when there is room. The table is wider than the
/// width only when the longest words, side by side with their gaps, are; the scroll view around it then
/// scrolls. The probe is how the layout learns the scroll view's width without a `GeometryReader`: a scroll
/// view proposes no width to its content.
///
/// The cells are measured once per change of the table (`Cache`), and the row heights once per width.
struct MarkdownTableLayout: Layout {
    let columns: Int
    /// Told of each cell measurement, for tests.
    var counter: TableMeasureCounter?
    private let gap: CGFloat = 16
    private let rowPadding: CGFloat = 10
    private let widestNatural: CGFloat = 320

    struct Cache {
        /// Each column's longest word, and its longest cell (capped).
        var mins: [CGFloat] = []
        var ideals: [CGFloat] = []
        /// The width the columns and row heights below were worked out for.
        var width: CGFloat?
        var widths: [CGFloat] = []
        var heights: [CGFloat] = []
    }

    private func measure(_ view: LayoutSubview, _ proposal: ProposedViewSize) -> CGSize {
        counter?.count += 1
        return view.sizeThatFits(proposal)
    }

    /// The subviews after the probe: `columns` cells and a rule per row.
    private func rows(_ subviews: Subviews) -> [Range<Int>] {
        let perRow = columns + 1
        return stride(from: 1, to: subviews.count, by: perRow).map { $0..<min($0 + perRow, subviews.count) }
    }

    func makeCache(subviews: Subviews) -> Cache {
        var cache = Cache()
        guard columns > 0, subviews.count > 1 else { return cache }
        var mins = [CGFloat](repeating: 0, count: columns)
        var ideals = [CGFloat](repeating: 0, count: columns)
        for row in rows(subviews) {
            for c in 0..<columns where row.lowerBound + c < row.upperBound - 1 {
                let view = subviews[row.lowerBound + c]
                mins[c] = max(mins[c], measure(view, ProposedViewSize(width: 0, height: nil)).width)
                ideals[c] = max(ideals[c], measure(view, .unspecified).width)
            }
        }
        cache.mins = mins
        // A long cell wraps at 320 points, never lays out as one line.
        cache.ideals = zip(ideals, mins).map { max(min($0, widestNatural), $1) }
        return cache
    }

    func updateCache(_ cache: inout Cache, subviews: Subviews) {
        cache = makeCache(subviews: subviews)
    }

    private func available(_ proposal: ProposedViewSize, _ subviews: Subviews) -> CGFloat {
        if let width = proposal.width, width.isFinite, width > 0 { return width }
        // No usable proposal (a scroll view proposes none): the scroll view's width from the probe, else, if
        // that is zero, NaN or infinite too, the table at its natural width.
        if let probe = subviews.first?.sizeThatFits(.unspecified).width, probe.isFinite, probe > 0 { return probe }
        return .greatestFiniteMagnitude
    }

    private func columnWidths(_ cache: Cache, width: CGFloat) -> [CGFloat] {
        if width >= .greatestFiniteMagnitude { return cache.ideals }
        let room = width - gap * CGFloat(columns - 1)
        let minTotal = cache.mins.reduce(0, +)
        if room <= minTotal { return cache.mins }
        let idealTotal = cache.ideals.reduce(0, +)
        if room >= idealTotal {
            // Spare room goes to the columns by their natural width.
            let extra = idealTotal > 0 ? (room - idealTotal) / idealTotal : 0
            return cache.ideals.map { $0 * (1 + extra) }
        }
        let wanted = zip(cache.ideals, cache.mins).map { $0 - $1 }.reduce(0, +)
        let share = wanted > 0 ? (room - minTotal) / wanted : 0
        return zip(cache.ideals, cache.mins).map { $1 + ($0 - $1) * share }
    }

    /// Works the columns and the row heights out for `width`, unless the cache already holds them.
    private func prepare(_ cache: inout Cache, _ subviews: Subviews, width: CGFloat) {
        guard cache.width != width else { return }
        let widths = columnWidths(cache, width: width)
        cache.heights = rows(subviews).map { row in
            let tallest = (0..<columns).map { c in
                measure(subviews[row.lowerBound + c], ProposedViewSize(width: widths[c], height: nil)).height
            }.max() ?? 0
            return tallest + rowPadding * 2
        }
        cache.widths = widths
        cache.width = width
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout Cache) -> CGSize {
        guard columns > 0, subviews.count > 1 else { return .zero }
        prepare(&cache, subviews, width: available(proposal, subviews))
        return CGSize(width: cache.widths.reduce(0, +) + gap * CGFloat(columns - 1),
                      height: cache.heights.reduce(0, +))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout Cache) {
        guard columns > 0, subviews.count > 1 else { return }
        prepare(&cache, subviews, width: available(proposal, subviews))
        subviews[0].place(at: bounds.origin, anchor: .topLeading, proposal: ProposedViewSize(width: 0, height: 0))
        let total = cache.widths.reduce(0, +) + gap * CGFloat(columns - 1)
        var y = bounds.minY
        for (r, row) in rows(subviews).enumerated() {
            var x = bounds.minX
            for c in 0..<columns {
                subviews[row.lowerBound + c].place(
                    at: CGPoint(x: x, y: y + rowPadding), anchor: .topLeading,
                    proposal: ProposedViewSize(width: cache.widths[c], height: nil))
                x += cache.widths[c] + gap
            }
            subviews[row.upperBound - 1].place(
                at: CGPoint(x: bounds.minX, y: y + cache.heights[r] - 0.5), anchor: .topLeading,
                proposal: ProposedViewSize(width: total, height: nil))
            y += cache.heights[r]
        }
    }
}
