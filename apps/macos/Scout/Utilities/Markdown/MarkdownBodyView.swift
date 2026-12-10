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
    /// inline Markdown, a hairline under each row. Cells wrap to the column; only a word that cannot wrap
    /// makes the table scroll sideways.
    private func table(headers: [String], rows: [[String]]) -> some View {
        ViewThatFits(in: .horizontal) {
            tableGrid(headers: headers, rows: rows)
            ScrollView(.horizontal) {
                tableGrid(headers: headers, rows: rows)
            }
            .scrollIndicators(.automatic)
        }
        .accessibilityElement(children: .contain)
    }

    private func tableGrid(headers: [String], rows: [[String]]) -> some View {
        MarkdownTableLayout(columns: headers.count) {
            ForEach(Array(([headers] + rows).enumerated()), id: \.offset) { rowIndex, row in
                ForEach(Array(row.enumerated()), id: \.offset) { _, cell in
                    if rowIndex == 0 {
                        Text(cell)
                            .textCase(.uppercase)
                            .font(DS.font(.caption, weight: .medium))
                            .tracking(0.05 * 11)
                            .foregroundStyle(DS.Ink.p4)
                            .accessibilityAddTraits(.isHeader)
                    } else {
                        InlineMarkdownText(cell)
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

/// The grid of a Markdown table. Its subviews are, row by row, the cells of the header and of each body row
/// followed by that row's hairline. Each column is as wide as its longest word at the least and its longest
/// cell at the most; given a width, the columns share it by how much wrapping each can still give up. When
/// even the longest words need more than the width, the layout reports that width, so `ViewThatFits` picks
/// the scrolling copy, which lays the columns out at their natural width (a long cell capped at 320 points).
struct MarkdownTableLayout: Layout {
    let columns: Int
    private let gap: CGFloat = 16
    private let rowPadding: CGFloat = 10
    private let widestNatural: CGFloat = 320

    struct Metrics {
        var mins: [CGFloat]
        var ideals: [CGFloat]
    }

    private func cellsPerRow() -> Int { columns + 1 }

    private func metrics(_ subviews: Subviews) -> Metrics {
        var mins = [CGFloat](repeating: 0, count: columns)
        var ideals = [CGFloat](repeating: 0, count: columns)
        for (i, view) in subviews.enumerated() where i % cellsPerRow() < columns {
            let c = i % cellsPerRow()
            mins[c] = max(mins[c], view.sizeThatFits(ProposedViewSize(width: 0, height: nil)).width)
            ideals[c] = max(ideals[c], view.sizeThatFits(.unspecified).width)
        }
        // A long cell wraps at 320 points in the scrolling copy, never lying out as one line.
        ideals = zip(ideals, mins).map { max(min($0, widestNatural), $1) }
        return Metrics(mins: mins, ideals: ideals)
    }

    private func columnWidths(_ m: Metrics, width: CGFloat?) -> [CGFloat] {
        let gaps = gap * CGFloat(max(columns - 1, 0))
        guard let width else { return m.ideals }
        let room = width - gaps
        let minTotal = m.mins.reduce(0, +)
        if room <= minTotal { return m.mins }
        let idealTotal = m.ideals.reduce(0, +)
        if room >= idealTotal {
            // Spare room goes to the columns by their natural width.
            let extra = idealTotal > 0 ? (room - idealTotal) / idealTotal : 0
            return m.ideals.map { $0 * (1 + extra) }
        }
        let wanted = zip(m.ideals, m.mins).map { $0 - $1 }.reduce(0, +)
        let share = wanted > 0 ? (room - minTotal) / wanted : 0
        return zip(m.ideals, m.mins).map { $1 + ($0 - $1) * share }
    }

    private func rowHeights(_ subviews: Subviews, widths: [CGFloat]) -> [CGFloat] {
        let perRow = cellsPerRow()
        return (0..<(subviews.count / perRow)).map { r in
            let tallest = (0..<columns).map { c in
                subviews[r * perRow + c].sizeThatFits(ProposedViewSize(width: widths[c], height: nil)).height
            }.max() ?? 0
            return tallest + rowPadding * 2
        }
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard columns > 0, !subviews.isEmpty else { return .zero }
        let m = metrics(subviews)
        let gaps = gap * CGFloat(columns - 1)
        let needed = m.mins.reduce(0, +) + gaps
        if let width = proposal.width, width.isFinite, needed > width {
            // Too wide for the column: say so, at the width the words need.
            let widths = m.mins
            return CGSize(width: needed, height: rowHeights(subviews, widths: widths).reduce(0, +))
        }
        let finite = proposal.width.flatMap { $0.isFinite ? $0 : nil }
        let widths = columnWidths(m, width: finite)
        let total = finite ?? (widths.reduce(0, +) + gaps)
        return CGSize(width: total, height: rowHeights(subviews, widths: widths).reduce(0, +))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard columns > 0, !subviews.isEmpty else { return }
        let m = metrics(subviews)
        let widths = columnWidths(m, width: bounds.width)
        let heights = rowHeights(subviews, widths: widths)
        let perRow = cellsPerRow()
        var y = bounds.minY
        for r in 0..<heights.count {
            var x = bounds.minX
            for c in 0..<columns {
                subviews[r * perRow + c].place(
                    at: CGPoint(x: x, y: y + rowPadding), anchor: .topLeading,
                    proposal: ProposedViewSize(width: widths[c], height: nil))
                x += widths[c] + gap
            }
            subviews[r * perRow + columns].place(
                at: CGPoint(x: bounds.minX, y: y + heights[r] - 0.5), anchor: .topLeading,
                proposal: ProposedViewSize(width: bounds.width, height: nil))
            y += heights[r]
        }
    }
}
