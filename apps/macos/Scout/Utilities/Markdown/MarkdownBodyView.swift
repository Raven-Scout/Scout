import SwiftUI

/// Renders a markdown body (an action item's context note) as a vertical stack of headings, task lists,
/// plain lists, quotes and callouts, prose paragraphs (inline markdown) and verbatim code
/// panels.
struct MarkdownBodyView: View {
    /// The size and ink of the running text, and the headings over it.
    struct Reading: Equatable {
        let text: DS.TextStyle
        /// Lines this many ems tall (`DS.serifLeading`); nil for `dsFont`'s leading.
        let lineHeight: CGFloat?
        /// The text in `DS.Ink.p1`, not the quieter `p2`.
        let fullInk: Bool
        /// Headings of level 1 and 2; deeper ones take `text`.
        let heading: DS.TextStyle
        /// The space between two items of a list.
        let itemSpacing: CGFloat

        /// A body in a smaller place: a workstream step's context note.
        static let standard = Reading(text: .body, lineHeight: nil, fullInk: false, heading: .headline, itemSpacing: 4)
        /// The action item page's context note, the prototype's `.te p`: 15px/1.55 serif in full ink, its
        /// paragraphs and list items 6 apart (`.te p+p`).
        static let page = Reading(text: .headline, lineHeight: 1.55, fullInk: true, heading: .title, itemSpacing: 6)

        var ink: Color { fullInk ? DS.Ink.p1 : DS.Ink.p2 }
    }

    let blocks: [MarkdownBodyBlock]
    var reading: Reading = .standard

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            // By position: two blocks can have the same text (two "## Notes").
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                switch block {
                case .prose(let text):
                    InlineMarkdownText(text)
                        .dsReading(reading.text, lineHeight: reading.lineHeight)
                        .foregroundStyle(reading.ink)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                case .code(_, let code):
                    codePanel(code)
                case .heading(let level, let text):
                    heading(level: level, text: text)
                case .tasks(let tasks):
                    taskList(tasks)
                case .list(let items):
                    list(items)
                case .quote(let kind, let title, let text):
                    quote(kind: kind, title: title, text: text)
                case .table(let headers, let rows):
                    table(headers: headers, rows: rows)
                }
            }
        }
    }

    private func heading(level: Int, text: String) -> some View {
        InlineMarkdownText(text)
            .dsReading(level <= 2 ? reading.heading : reading.text, weight: .semibold, lineHeight: reading.lineHeight)
            .foregroundStyle(DS.Ink.p1)
            .textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.top, 4)
            .accessibilityAddTraits(.isHeader)
    }

    /// Read-only checkboxes: the file is the source of truth, and the engine
    /// or the owner ticks a sub-task by editing it.
    private func taskList(_ tasks: [MarkdownTask]) -> some View {
        VStack(alignment: .leading, spacing: reading.itemSpacing) {
            ForEach(Array(tasks.enumerated()), id: \.offset) { _, task in
                HStack(alignment: .firstTextBaseline, spacing: 7) {
                    Image(systemName: task.checked ? "checkmark.square.fill" : "square")
                        .font(DS.font(.caption))
                        .foregroundStyle(task.checked ? DS.Status.ok : DS.Ink.p3)
                        .accessibilityHidden(true)
                    InlineMarkdownText(task.text)
                        .dsReading(reading.text, lineHeight: reading.lineHeight)
                        .foregroundStyle(task.checked ? DS.Ink.p3 : reading.ink)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .padding(.leading, CGFloat(task.depth) * 16)
                .accessibilityElement(children: .combine)
                .accessibilityValue(task.checked ? "Done" : "Not done")
            }
        }
    }

    /// A plain list: each item a row with its marker (a bullet by depth, or the number as written) and its
    /// text beside it, so a wrapped line hangs under the text, not the marker. Nested by depth.
    private func list(_ items: [MarkdownListItem]) -> some View {
        let widest = Self.widestMarker(in: items)
        return VStack(alignment: .leading, spacing: reading.itemSpacing) {
            ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    marker(item, widest: widest)
                        // A bullet says nothing; a number says where the item is.
                        .accessibilityHidden(item.marker == nil)
                    InlineMarkdownText(item.text)
                        .dsReading(reading.text, lineHeight: reading.lineHeight)
                        .foregroundStyle(reading.ink)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.leading, CGFloat(item.depth) * 18)
                .accessibilityElement(children: .combine)
            }
        }
    }

    /// The longest numbered marker of a list ("10." over "9."): the width its number column takes, so items
    /// 10 and on line up with 1 to 9. Nil for a list of bullets.
    nonisolated static func widestMarker(in items: [MarkdownListItem]) -> String? {
        items.compactMap(\.marker).max { $0.count < $1.count }
    }

    /// An item's marker, right-aligned in its column: a number in a column as wide as the list's widest
    /// number (drawn hidden under it), a bullet in a narrow one.
    private func marker(_ item: MarkdownListItem, widest: String?) -> some View {
        ZStack(alignment: .trailing) {
            if item.marker != nil, let widest {
                Text(widest).hidden()
            }
            Text(item.marker ?? Self.bullet(depth: item.depth))
        }
        .dsReading(reading.text, lineHeight: reading.lineHeight)
        .monospacedDigit()
        .foregroundStyle(DS.Ink.p3)
        .frame(minWidth: item.marker == nil ? 10 : 18, alignment: .trailing)
    }

    /// "•" at the top, "◦" one level in, "▪" deeper.
    nonisolated static func bullet(depth: Int) -> String {
        switch depth {
        case 0: return "•"
        case 1: return "◦"
        default: return "▪"
        }
    }

    /// A quote, or a callout with its title: a rule down the leading edge,
    /// tinted by the callout's kind, beside the text.
    private func quote(kind: String?, title: String?, text: String) -> some View {
        HStack(alignment: .top, spacing: 10) {
            RoundedRectangle(cornerRadius: 1)
                .fill(Self.tint(forCallout: kind))
                .frame(width: 3)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 4) {
                if let title {
                    InlineMarkdownText(title)
                        .font(DS.font(.label, weight: .semibold))
                        .foregroundStyle(DS.Ink.p1)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if !text.isEmpty {
                    InlineMarkdownText(text)
                        .dsReading(reading.text, lineHeight: reading.lineHeight)
                        .foregroundStyle(reading.ink)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .textSelection(.enabled)
        }
        .fixedSize(horizontal: false, vertical: true)
        // Combine title and body, then say what the block is in front of them:
        // the plain `accessibilityLabel(_:)` would replace the body.
        .accessibilityElement(children: .combine)
        .accessibilityLabel(content: { label in
            Text(Self.accessibilityPrefix(kind: kind))
            label
        })
    }

    /// What VoiceOver says before a quote's text: "Warning: " for a callout
    /// (its title follows), "Quote: " for a plain quote.
    nonisolated static func accessibilityPrefix(kind: String?) -> String {
        (kind == nil ? "Quote" : calloutLabel(kind)) + ": "
    }

    /// Warnings read amber, dangers red, tips green; anything else, and a
    /// plain quote, takes the rule colour.
    static func tint(forCallout kind: String?) -> Color {
        switch kind {
        case "warning", "caution", "attention": return DS.Status.warn
        case "danger", "error", "bug", "failure", "fail": return DS.Status.err
        case "tip", "hint", "success", "check", "done": return DS.Status.ok
        case nil: return DS.Rule.hard
        default: return DS.Accent.fill
        }
    }

    /// What VoiceOver calls the block: "Warning", "Note", or "Callout".
    nonisolated static func calloutLabel(_ kind: String?) -> String {
        guard let kind, !kind.isEmpty else { return "Callout" }
        return kind.prefix(1).uppercased() + kind.dropFirst()
    }

    /// A pipe table, drawn like `MeetingsTableView`: the header in the label style over a hairline, cells as
    /// inline Markdown, a hairline under each row. One layout wraps the cells to the column; the table is
    /// wider than the column only when the longest unbreakable word of each column, side by side, is, and
    /// then the horizontal scroll view around it scrolls.
    private func table(headers: [String], rows: [[String]]) -> some View {
        ScrollView(.horizontal) {
            MarkdownTableLayout(columns: headers.count) {
                // The column's width, read from the scroll view's own width (see `MarkdownTableLayout`).
                Color.clear.frame(height: 0).containerRelativeFrame(.horizontal)
                    .accessibilityHidden(true)
                ForEach(Array(([headers] + rows).enumerated()), id: \.offset) { rowIndex, row in
                    ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
                        if rowIndex == 0 {
                            tableCell(cell)
                                .textCase(.uppercase)
                                .font(DS.font(.caption, weight: .medium))
                                .tracking(0.05 * 11)
                                .foregroundStyle(DS.Ink.p4)
                                // As typed, not spelled out in capitals, and without the Markdown marks.
                                .accessibilityElement(children: .ignore)
                                .accessibilityLabel(Self.plain(cell))
                                .accessibilityAddTraits(.isHeader)
                        } else {
                            tableCell(cell)
                                .dsReading(reading.text, lineHeight: reading.lineHeight)
                                .foregroundStyle(reading.ink)
                                .textSelection(.enabled)
                        }
                    }
                    EditorialRule()
                        .accessibilityHidden(true)
                }
            }
        }
        .scrollBounceBehavior(.basedOnSize, axes: .horizontal)
        .accessibilityElement(children: .contain)
    }

    /// A cell's text. Its longest word sits beside it, hidden and never wrapped, so the cell is never
    /// narrower than that word (a `Text` asked for no width would break inside it) and the table scrolls
    /// sideways instead of cutting the word.
    private func tableCell(_ cell: String) -> some View {
        ZStack(alignment: .topLeading) {
            InlineMarkdownText(cell)
            Text(Self.longestWord(of: cell))
                .fixedSize()
                .hidden()
        }
    }

    /// A cell's text without its Markdown marks, as it reads.
    nonisolated static func plain(_ cell: String) -> String {
        String(InlineMarkdownText.attributedString(for: cell).characters)
    }

    nonisolated static func longestWord(of cell: String) -> String {
        plain(cell).components(separatedBy: .whitespacesAndNewlines).max { $0.count < $1.count } ?? ""
    }

    private func codePanel(_ code: String) -> some View {
        Text(code)
            .font(DS.font(.label, .mono))
            .foregroundStyle(DS.Ink.p1)
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 12)
            .padding(.vertical, 10)
            .neumorphicPressed(cornerRadius: 6)
            .fixedSize(horizontal: false, vertical: true)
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
    private let gap: CGFloat = 16
    private let rowPadding: CGFloat = 10
    private let widestNatural: CGFloat = 320

    /// How many cell measurements the layout made (tests read it to pin the cost of a pass).
    nonisolated(unsafe) static var measureCount = 0

    struct Cache {
        /// Each column's longest word, and its longest cell (capped).
        var mins: [CGFloat] = []
        var ideals: [CGFloat] = []
        /// The width the columns and row heights below were worked out for.
        var width: CGFloat?
        var widths: [CGFloat] = []
        var heights: [CGFloat] = []
    }

    private static func measure(_ view: LayoutSubview, _ proposal: ProposedViewSize) -> CGSize {
        measureCount += 1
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
                mins[c] = max(mins[c], Self.measure(view, ProposedViewSize(width: 0, height: nil)).width)
                ideals[c] = max(ideals[c], Self.measure(view, .unspecified).width)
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
        if let width = proposal.width, width.isFinite { return width }
        return subviews.first?.sizeThatFits(.unspecified).width ?? 0
    }

    private func columnWidths(_ cache: Cache, width: CGFloat) -> [CGFloat] {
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
                Self.measure(subviews[row.lowerBound + c], ProposedViewSize(width: widths[c], height: nil)).height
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
