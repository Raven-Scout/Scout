import SwiftUI

/// Status board for Action Items (issue #15), the page's optional second view:
/// the day's items in columns (Urgent / To Do / Watching / [Personal] / Done).
///
/// The columns share the page's width, so nothing scrolls sideways, and the
/// page scrolls as one. Done starts as a narrow strip at the right. No
/// drag-and-drop, and the board writes nothing: a card opens its details
/// (`openItem`), where it is marked done, snoozed or commented on.
struct BoardView: View {
    let columns: [ActionBoardColumn]
    let density: ActionItemsDisplay.Density
    let fields: ActionItemsDisplay.Fields
    /// Opens a card's details. `nil`: the cards do not open.
    var openItem: ((ActionTask) -> Void)?
    /// A search is on: Done opens, so its matches are never folded away.
    let isSearching: Bool
    /// Rows built per column — the board lays cards out eagerly too, so a
    /// column holding the whole backlog froze it the same way (see `TaskWindow`).
    /// The page's, so it can grow one to a reopened item's row.
    @Binding var windows: [ActionSection.Kind: TaskWindow]

    /// What the board leaves out, said under the columns.
    static let listOnlyHint = "The run's notes, Focus, meetings, Inbox, items set aside, archived blocks and other sections are in the List."
    /// Width of the Done strip.
    static let stripWidth: CGFloat = 44

    /// Done starts folded every time the Board is opened.
    @State private var doneCollapsed: Bool

    /// Columns already arranged by the caller. `ActionItemsView` sorts and
    /// caches them, so the board does no per-body work.
    init(
        columns: [ActionBoardColumn],
        density: ActionItemsDisplay.Density = .comfortable,
        fields: ActionItemsDisplay.Fields = .init(),
        doneCollapsed: Bool = true,
        isSearching: Bool = false,
        windows: Binding<[ActionSection.Kind: TaskWindow]>,
        openItem: ((ActionTask) -> Void)? = nil
    ) {
        self.columns = columns
        self.density = density
        self.fields = fields
        self.openItem = openItem
        self.isSearching = isSearching
        _windows = windows
        _doneCollapsed = State(initialValue: doneCollapsed)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            HStack(alignment: .top, spacing: 12) {
                ForEach(columns) { column in
                    if column.kind == .done, doneCollapsed, !isSearching {
                        doneStrip(column)
                    } else {
                        columnView(column)
                    }
                }
            }
            Text(Self.listOnlyHint)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
    }

    // MARK: - A column

    private func columnView(_ column: ActionBoardColumn) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            header(column)
                .padding(.bottom, 2)
            if column.tasks.isEmpty {
                Text("Nothing here")
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p4)
                    .padding(.vertical, 8)
            } else {
                let window = windows[column.kind] ?? TaskWindow()
                // A VStack, never a LazyVStack (#83).
                ForEach(window.visible(column.tasks)) { task in
                    BoardCardView(task: task, kind: column.kind, density: density, fields: fields,
                                  onOpen: openItem.map { open in { open(task) } })
                }
                more(column, window: window)
            }
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
    }

    /// The List's section header, in a column's width.
    @ViewBuilder
    private func header(_ column: ActionBoardColumn) -> some View {
        if column.kind == .done, !isSearching {
            Button { withMotion(.easeInOut(duration: 0.15)) { doneCollapsed = true } } label: {
                headerLine(column, folds: true)
            }
            .buttonStyle(.plainHit)
            .help("Fold the Done column")
            .accessibilityValue("Expanded")
        } else {
            headerLine(column, folds: false)
                .accessibilityElement(children: .combine)
                .accessibilityAddTraits(.isHeader)
        }
    }

    private func headerLine(_ column: ActionBoardColumn, folds: Bool) -> some View {
        HStack(spacing: 8) {
            KindMarker(kind: column.kind, size: 14)
            Text(column.title.uppercased())
                .font(DS.font(.label, weight: .medium))
                .tracking(0.05 * 12)
                .foregroundStyle(DS.Ink.p2)
                .lineLimit(1)
            Text("\(column.count)")
                .font(DS.font(.caption, .mono, weight: .medium))
                .foregroundStyle(DS.Ink.p4)
                .lineLimit(1)
                .layoutPriority(1)
            if column.openSubtasks > 0 {
                Text("\(column.openSubtasks) open")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                    .lineLimit(1)
                    .help(Self.openSubtasksLine(column.openSubtasks))
                    .accessibilityLabel(Self.openSubtasksLine(column.openSubtasks))
            }
            Spacer(minLength: 0)
            if folds {
                Image(systemName: "chevron.right")
                    .font(DS.font(.caption, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
            }
        }
        .padding(.bottom, 8)
        .overlay(alignment: .bottom) { EditorialRule() }
        .contentShape(Rectangle())
    }

    /// Under a column that holds more than is built. `ShowMoreRow` is one
    /// line; this wraps, to fit a column.
    @ViewBuilder
    private func more(_ column: ActionBoardColumn, window: TaskWindow) -> some View {
        let hidden = window.hiddenCount(in: column.tasks)
        if hidden > 0 {
            FlowLayout(spacing: 10, lineSpacing: 4) {
                Button("Show \(window.nextPageCount(in: column.tasks)) more") {
                    windows[column.kind, default: TaskWindow()].showMore()
                }
                .buttonStyle(.ds(.link, size: .small))
                if window.canShowAll(in: column.tasks) {
                    Button("Show all") {
                        windows[column.kind, default: TaskWindow()].showAll(in: column.tasks)
                    }
                    .buttonStyle(.ds(.link, size: .small))
                }
                Text("\(hidden) not shown")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p4)
                    .help("\(ShortcutLabel.text(AppShortcut.find)) searches all of them")
                    .padding(.vertical, 2)
            }
            .padding(.vertical, 6)
        }
    }

    // MARK: - Done, folded

    static func openSubtasksLine(_ count: Int) -> String {
        count == 1 ? "1 sub-task still open" : "\(count) sub-tasks still open"
    }

    static func doneLabel(_ column: ActionBoardColumn) -> String {
        let done = "Done, \(column.count)"
        return column.openSubtasks > 0 ? "\(done), \(openSubtasksLine(column.openSubtasks))" : done
    }

    private func doneStrip(_ column: ActionBoardColumn) -> some View {
        Button { withMotion(.easeInOut(duration: 0.15)) { doneCollapsed = false } } label: {
            VStack(spacing: 10) {
                KindMarker(kind: column.kind, size: 14)
                QuarterTurn {
                    Text(column.title.uppercased())
                        .font(DS.font(.label, weight: .medium))
                        .tracking(0.05 * 12)
                        .foregroundStyle(DS.Ink.p2)
                        .fixedSize()
                        .rotationEffect(.degrees(90))
                }
                Text("\(column.count)")
                    .font(DS.font(.caption, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
                    .lineLimit(1)
                    .minimumScaleFactor(0.6)
                if column.openSubtasks > 0 {
                    Text("\(column.openSubtasks)\nopen")
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                        .multilineTextAlignment(.center)
                        .lineLimit(2)
                        .minimumScaleFactor(0.6)
                }
                Image(systemName: "chevron.left")
                    .font(DS.font(.caption, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
            }
            .padding(.vertical, 12)
            .frame(maxWidth: .infinity)
            .editorialCard(padding: 0)
        }
        .buttonStyle(.dsCard())
        .frame(width: Self.stripWidth)
        .help(column.openSubtasks > 0
              ? "Show what is done, with \(Self.openSubtasksLine(column.openSubtasks))" : "Show what is done")
        .accessibilityLabel(Self.doneLabel(column))
        .accessibilityValue("Collapsed")
    }
}

/// Gives a view turned by 90° (`rotationEffect`, which leaves the layout as it
/// was) the room it then takes: its height as width, and its width as height.
private struct QuarterTurn: Layout {
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) -> CGSize {
        let size = subviews.first?.sizeThatFits(.unspecified) ?? .zero
        return CGSize(width: size.height, height: size.width)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout Void) {
        subviews.first?.place(at: CGPoint(x: bounds.midX, y: bounds.midY), anchor: .center, proposal: .unspecified)
    }
}
