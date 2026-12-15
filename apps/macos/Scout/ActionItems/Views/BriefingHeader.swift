import SwiftUI

/// The Daily Briefing's own header: the title and the day, a status line, the search, the day controls
/// and a More menu. Collapsed (the list is scrolled), it is one row with a smaller title, no status line,
/// and a chip naming the filters that are not at their default; the chip scrolls the list back to them.
struct BriefingHeader: View {
    let collapsed: Bool
    let dayTitle: String
    let statusLine: String
    @Binding var search: String
    var searchFocused: FocusState<Bool>.Binding
    @Binding var date: Date
    let today: Date
    /// `BriefingHeaderModel.activeFilters`; the chip shows only while collapsed and not empty.
    let activeFilters: [String]
    let showFilters: () -> Void
    /// Nil when copying is not offered (not the List view, or no day file).
    let selectToCopy: (() -> Void)?
    let isSelecting: Bool
    let revealInFinder: () -> Void
    /// Nil when there is no day file to open.
    let openInObsidian: (() -> Void)?

    static let searchPrompt = "Search action items, tickets, people"

    var body: some View {
        // The title and the controls are the layout's two children in both states, so folding or
        // unfolding the header, or a resize that moves the controls under the title, keeps the search
        // field the same view: it keeps the keys and what is typed in it.
        BriefingHeaderLayout(collapsed: collapsed) {
            titleBlock
            tools
        }
        .padding(.top, collapsed ? 9 : 22)
        .padding(.bottom, collapsed ? 9 : 14)
        .padding(.horizontal, 22)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Paper.base)
        .overlay(alignment: .bottom) { EditorialRule() }
    }

    /// The title and the day, then the status line; collapsed, the filter chip instead of the status line.
    private var titleBlock: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .center, spacing: 12) {
                titleLine
                if collapsed, !activeFilters.isEmpty {
                    Button(activeFilters.joined(separator: " · ")) { showFilters() }
                        .buttonStyle(.dsChip(selected: false))
                        .fixedSize()
                        .help("Show the filters")
                }
            }
            if !collapsed {
                Text(statusLine)
                    .dsFont(.label)
                    .foregroundStyle(DS.Ink.p3)
                    .lineLimit(1)
            }
        }
    }

    /// "Daily Briefing | Tuesday, December 8", the day in a lighter ink after a thin rule.
    private var titleLine: some View {
        let style: DS.TextStyle = collapsed ? .headline : .display
        return HStack(alignment: .firstTextBaseline, spacing: 0) {
            Text("Daily Briefing")
                .dsFont(style, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .fixedSize()
            Text(dayTitle)
                .dsFont(style, .serif)
                .foregroundStyle(DS.Ink.p2)
                .lineLimit(1)
                .padding(.leading, collapsed ? 10 : 14)
                .overlay(alignment: .leading) {
                    EditorialRule(color: DS.Rule.hard, axis: .vertical).padding(.vertical, 4)
                }
                .padding(.leading, collapsed ? 10 : 14)
        }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }

    private var tools: some View {
        HStack(spacing: 10) {
            searchField
            DayNavigator(date: $date, today: today)
            moreMenu
        }
    }

    private var searchField: some View {
        TextField(Self.searchPrompt, text: $search)
            // Escape clears the search, as the system search field did.
            .onExitCommand { search = "" }
            .accessibilityLabel(Self.searchPrompt)
            .padding(.leading, 16)
            // The page's focus binding is the field's only one: ⌘F sets it, and the well rings from it.
            .dsField(focus: searchFocused)
            .overlay(alignment: .leading) {
                Image(systemName: "magnifyingglass")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p4)
                    .padding(.leading, 9)
                    .accessibilityHidden(true)
            }
            .frame(minWidth: 140, idealWidth: 290, maxWidth: 290)
    }

    private var moreMenu: some View {
        Menu {
            if let selectToCopy {
                Button(isSelecting ? "Finish selecting" : "Select action items to copy", action: selectToCopy)
            }
            Button("Reveal in Finder", action: revealInFinder)
            if let openInObsidian {
                Button("Open in Obsidian", action: openInObsidian)
            }
        } label: {
            Image(systemName: "ellipsis")
                .frame(width: 22, height: 22)
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help("More")
        .accessibilityLabel("More")
    }
}

/// Places the header's title and controls: side by side when both fit (`BriefingHeaderModel.controlsBeside`),
/// the controls under the title otherwise. A layout, not two stacks, so the controls keep their identity
/// whichever way they are placed.
private struct BriefingHeaderLayout: Layout {
    let collapsed: Bool
    let lineSpacing: CGFloat = 12

    private struct Plan {
        var beside: Bool
        var title: CGSize
        var tools: CGSize
        var size: CGSize
    }

    private func plan(_ proposal: ProposedViewSize, _ subviews: Subviews) -> Plan {
        let titleView = subviews[0], toolsView = subviews[1]
        let titleIdeal = titleView.sizeThatFits(.unspecified)
        let toolsIdeal = toolsView.sizeThatFits(.unspecified)
        let gap = BriefingHeaderModel.rowSpacing
        let width = proposal.width.flatMap { $0.isFinite ? $0 : nil } ?? (titleIdeal.width + gap + toolsIdeal.width)
        let beside = BriefingHeaderModel.controlsBeside(titleWidth: titleIdeal.width, controlsWidth: toolsIdeal.width,
                                                        available: width, collapsed: collapsed)
        if beside {
            // The title block keeps at least its own minimum (the title and the filter chip; the day text
            // gives way), and the tools get the rest, down to their minimum (the search field narrows). So the
            // title is never placed under the tools, nor the tools pushed off the page, while both minimums fit.
            let titleMin = titleView.sizeThatFits(ProposedViewSize(width: 0, height: nil)).width
            let toolsMin = toolsView.sizeThatFits(ProposedViewSize(width: 0, height: nil)).width
            let toolsWidth = max(toolsMin, min(toolsIdeal.width, width - titleMin - gap))
            let tools = toolsView.sizeThatFits(ProposedViewSize(width: toolsWidth, height: nil))
            let title = titleView.sizeThatFits(ProposedViewSize(width: max(0, width - tools.width - gap), height: nil))
            return Plan(beside: true, title: title, tools: tools,
                        size: CGSize(width: max(width, title.width + gap + tools.width),
                                     height: max(title.height, tools.height)))
        }
        let title = titleView.sizeThatFits(ProposedViewSize(width: width, height: nil))
        let tools = toolsView.sizeThatFits(ProposedViewSize(width: width, height: nil))
        return Plan(beside: false, title: title, tools: tools,
                    size: CGSize(width: max(width, title.width, tools.width),
                                 height: title.height + lineSpacing + tools.height))
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard subviews.count == 2 else { return .zero }
        let p = plan(proposal, subviews)
        // Offered less than the narrowest it can be, it answers with that minimum, so a measurement at a
        // tiny width reports what the header really needs.
        if let w = proposal.width, w.isFinite, !p.beside { return CGSize(width: max(p.title.width, p.tools.width), height: p.size.height) }
        return p.size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        guard subviews.count == 2 else { return }
        let p = plan(ProposedViewSize(width: bounds.width, height: bounds.height), subviews)
        if p.beside {
            // Expanded, the controls line up with the status line; collapsed, the row is centred.
            let titleY = collapsed ? bounds.midY - p.title.height / 2 : bounds.maxY - p.title.height
            let toolsY = collapsed ? bounds.midY - p.tools.height / 2 : bounds.maxY - p.tools.height
            subviews[0].place(at: CGPoint(x: bounds.minX, y: titleY), proposal: ProposedViewSize(p.title))
            subviews[1].place(at: CGPoint(x: bounds.maxX - p.tools.width, y: toolsY), proposal: ProposedViewSize(p.tools))
        } else {
            subviews[0].place(at: CGPoint(x: bounds.minX, y: bounds.minY), proposal: ProposedViewSize(p.title))
            subviews[1].place(at: CGPoint(x: bounds.minX, y: bounds.minY + p.title.height + lineSpacing),
                              proposal: ProposedViewSize(p.tools))
        }
    }
}

/// The filters, the view switch and the View menu, under the header; hidden while it is collapsed. The view
/// switch and View menu keep their size; the filters take what is left and step down into menus to fit it
/// (`FilterChipsView`), so nothing is pushed off either edge.
struct BriefingFilterStrip: View {
    @Binding var filter: ActionItemsFilter
    @Binding var view: ActionItemsViewMode

    var body: some View {
        HStack(spacing: 10) {
            if view == .topics {
                Spacer(minLength: 0)
            } else {
                // The Board shows every status (its columns), so it offers no status chips.
                FilterChipsView(filter: $filter, showsStatus: view != .board)
            }
            HStack(spacing: 10) {
                EditorialSegmentedControl(
                    selection: $view,
                    options: ActionItemsViewMode.allCases.map { ($0.displayName, $0) }
                )
                if !ActionItemsDisplayMenu.options(for: view).isEmpty {
                    ActionItemsDisplayMenu(mode: view)
                }
            }
            .fixedSize()
        }
        .padding(.horizontal, 22)
        .padding(.vertical, 8)
        .background(DS.Paper.base.opacity(0.94))
        .overlay(alignment: .bottom) { EditorialRule() }
    }
}

/// The list's last scroll posture, outside SwiftUI's observation: writing it on every scroll redraws nothing.
final class LastScroll {
    var posture: BriefingHeaderModel.ScrollPosture?
}

extension View {
    /// Folds and unfolds the Daily Briefing's header from this scroll view's offset
    /// (`BriefingHeaderModel.collapsedAfterScroll`: hysteresis, no fold of a list too short to stay scrolled
    /// after it, none while typing), and decides the fold again when typing ends (`collapsedAfterTyping`).
    /// Only the boolean leaves the geometry closure, so the action runs once per fold, never per pixel (#83);
    /// the posture goes to `lastScroll`, which redraws nothing.
    func briefingHeaderFold(_ collapsed: Binding<Bool>, typing: Bool, lastScroll: LastScroll) -> some View {
        let set = { (value: Bool) in
            guard value != collapsed.wrappedValue else { return }
            withMotion(.easeInOut(duration: 0.16)) { collapsed.wrappedValue = value }
        }
        return onScrollGeometryChange(for: Bool.self) { [was = collapsed.wrappedValue] geometry in
            let posture = BriefingHeaderModel.ScrollPosture(
                offset: geometry.contentOffset.y + geometry.contentInsets.top,
                contentHeight: geometry.contentSize.height, viewportHeight: geometry.containerSize.height)
            lastScroll.posture = posture
            return BriefingHeaderModel.collapsedAfterScroll(was: was, posture, typing: typing)
        } action: { _, value in
            if !typing { set(value) }
        }
        // A search may have moved the list without a scroll the freeze let through.
        .onChange(of: typing) { _, isTyping in
            if !isTyping { set(BriefingHeaderModel.collapsedAfterTyping(was: collapsed.wrappedValue, lastScroll.posture)) }
        }
    }
}
