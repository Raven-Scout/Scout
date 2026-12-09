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
    let openInKnowledgeBase: (() -> Void)?

    static let searchPrompt = "Search action items, tickets, people"

    var body: some View {
        Group {
            if collapsed {
                HStack(alignment: .center, spacing: 12) {
                    titleLine
                    if !activeFilters.isEmpty {
                        Button(activeFilters.joined(separator: " · ")) { showFilters() }
                            .buttonStyle(.dsChip(selected: false))
                            .fixedSize()
                            .help("Show the filters")
                    }
                    Spacer(minLength: 12)
                    tools
                }
                .padding(.vertical, 9)
            } else {
                // One row when it fits; the controls go under the title on a narrow page.
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .bottom, spacing: 16) {
                        titleBlock.fixedSize()
                        Spacer(minLength: 16)
                        tools
                    }
                    VStack(alignment: .leading, spacing: 12) {
                        titleBlock
                        tools
                    }
                }
                .padding(.top, 22)
                .padding(.bottom, 14)
            }
        }
        .padding(.horizontal, 22)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Paper.base)
        .overlay(alignment: .bottom) { EditorialRule() }
    }

    private var titleBlock: some View {
        VStack(alignment: .leading, spacing: 4) {
            titleLine
            Text(statusLine)
                .dsFont(.label)
                .foregroundStyle(DS.Ink.p3)
                .lineLimit(1)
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
            .focused(searchFocused)
            // Escape clears the search, as the system search field did.
            .onExitCommand { search = "" }
            .accessibilityLabel(Self.searchPrompt)
            .padding(.leading, 16)
            .dsField()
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
            if let openInKnowledgeBase {
                Button("Open in Knowledge Base", action: openInKnowledgeBase)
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
                FilterChipsView(filter: $filter)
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
