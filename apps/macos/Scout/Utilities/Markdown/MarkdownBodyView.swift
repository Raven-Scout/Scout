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
                    MarkdownTableView(headers: headers, rows: rows, reading: reading)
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
                // The task's text is spelled out as the label: on macOS 27
                // selectable text adds nothing to a combined label, so a row
                // read "Not done" and nothing else.
                .accessibilityElement(children: .combine)
                .accessibilityLabel(Self.plainText(task.text))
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
        // One element that says what the block is, then its title and body,
        // spelled out rather than taken from the combined texts: on macOS 27
        // selectable text adds nothing to a combined label, so VoiceOver read
        // "Warning: " and nothing after it.
        .accessibilityElement(children: .combine)
        .accessibilityLabel(Self.accessibilityLabel(kind: kind, title: title, text: text))
    }

    /// What VoiceOver says before a quote's text: "Warning: " for a callout
    /// (its title follows), "Quote: " for a plain quote.
    nonisolated static func accessibilityPrefix(kind: String?) -> String {
        (kind == nil ? "Quote" : calloutLabel(kind)) + ": "
    }

    /// What VoiceOver reads for a quote or callout: its kind, then its
    /// title and its text as they read on screen (no markdown).
    static func accessibilityLabel(kind: String?, title: String?, text: String) -> String {
        let parts = [title ?? "", text].filter { !$0.isEmpty }.map(plainText)
        return accessibilityPrefix(kind: kind) + parts.joined(separator: ", ")
    }

    /// Inline markdown as it reads on screen: no `**`, `_` or `[[ ]]`.
    static func plainText(_ markdown: String) -> String {
        String(InlineMarkdownText.attributedString(for: markdown).characters)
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
