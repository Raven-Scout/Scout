import SwiftUI

nonisolated struct ActionItemsFilter: Equatable, Sendable {
    enum Status: String, CaseIterable, Identifiable, Sendable {
        case all, open, done, snoozed
        var id: String { rawValue }

        /// "Open", "Snoozed": the status filter's own word for it.
        var title: String { rawValue.capitalized }
    }
    var kinds: Set<ActionSection.Kind>   // empty = all
    var status: Status
    var searchText: String
    var space: String? = nil

    /// What the page opens with: the open action items of every section, no search.
    static let `default` = ActionItemsFilter(kinds: [], status: .open, searchText: "")

    /// The section chips, in the order the filter row draws them.
    /// No "Done" chip: the status filter's Done already shows the completed
    /// list (every finished task is gathered into the Done section), so the
    /// same word named two different controls side by side (UI audit T4).
    /// No Meetings or Digest chip either: those are rail cards, not list
    /// sections, so a chip for them would filter nothing.
    static let kindOptions: [(kind: ActionSection.Kind, label: String)] = [
        (.urgent,   "Urgent"),
        (.todo,     "To Do"),
        (.watching, "Watching"),
        (.personal, "Personal"),
        (.focus,    "Focus"),
    ]
}

nonisolated extension ActionItemsFilter {
    // Keep the single-argument function reference used by section transforms.
    func applied(to section: ActionSection) -> ActionSection {
        applied(to: section, spaces: [:])
    }

    /// `section` with only the tasks the status filter and the search keep.
    /// The kind chips pick whole sections and are applied by the page.
    func applied(to section: ActionSection, spaces: [String: String] = [:]) -> ActionSection {
        let needle = searchText.lowercased()
        func matches(_ t: ActionTask) -> Bool {
            let statusOK: Bool = {
                switch status {
                case .all:     return true
                case .open:    return !t.done && t.snoozedUntil == nil
                case .done:    return t.done && t.snoozedUntil == nil
                case .snoozed: return t.snoozedUntil != nil
                }
            }()
            if let space {
                guard let tag = t.shortPrefix, spaces[tag] == space else { return false }
            }
            guard statusOK else { return false }
            return t.matchesSearch(needle)
        }
        let tasks = section.tasks.filter(matches)
        // Archived rows are searchable too — a parked block can hold more rows
        // than the live list, and a search that silently skipped it would look
        // like the item was gone. When a search is running, a group with no
        // surviving rows drops out rather than sitting there empty.
        let collapsedGroups: [ActionSection.CollapsedGroup] = section.collapsed.compactMap { group in
            let kept = group.tasks.filter(matches)
            // A search that matched nothing in an archive drops it entirely
            // rather than leaving a block that holds only its prose.
            if (!needle.isEmpty || space != nil) && kept.isEmpty { return nil }
            return ActionSection.CollapsedGroup(
                id: group.id,
                summary: group.summary,
                tasks: kept,
                bullets: needle.isEmpty ? group.bullets : [],
                tables: group.tables
            )
        }
        return ActionSection(
            id: section.id,
            emoji: section.emoji,
            title: section.title,
            kind: section.kind,
            tasks: tasks,
            bullets: section.bullets,
            tables: section.tables,
            subheads: section.subheads,
            collapsed: collapsedGroups,
            subheadLines: section.subheadLines,
            bulletGroups: section.bulletGroups,
            lead: section.lead
        )
    }
}

/// Editorial filter bar. Left: segmented All/Open/Done/Snoozed.
/// Right: flat chip filters for section kinds, each with a kind marker
/// and a small count badge.
///
/// The full row (status segments plus every chip) needed about 1,000 pt, more
/// than the page gets below a ~1,500 pt window (UI audit C6: at 1280 pt it
/// ran off the left edge, at 1100 pt it clipped on both sides). So it steps
/// down: first the chips fold into a "Sections" menu, then the status
/// segments fold into a "Show" menu too. Whatever is chosen stays visible in
/// the menu labels.
struct FilterChipsView: View {
    @Binding var filter: ActionItemsFilter
    @Environment(\.briefingRowFacts) private var rowFacts
    /// False on the Board, whose columns are the statuses: it shows every status, so there is no status
    /// filter to offer, only the section chips.
    var showsStatus = true

    /// The section chips (`ActionItemsFilter.kindOptions`).
    static let kindOptions = ActionItemsFilter.kindOptions

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 4) {
                spaceSegment
                if showsStatus {
                    statusSegment
                        .padding(.trailing, 8)
                }
                allChip
                ForEach(Self.kindOptions, id: \.kind) { opt in
                    kindChip(opt.kind, label: opt.label)
                }
            }
            HStack(spacing: 8) {
                spaceSegment
                if showsStatus { statusSegment }
                kindMenu
            }
            HStack(spacing: 8) {
                spaceSegment
                if showsStatus { statusMenu }
                kindMenu
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder
    private var spaceSegment: some View {
        if rowFacts.spaceOptions.count >= 2 {
            EditorialSegmentedControl(
                selection: $filter.space,
                options: [(label: "All spaces", value: Optional<String>.none)]
                    + rowFacts.spaceOptions.map { (label: MeetingsCatalog.spaceLabel($0), value: Optional($0)) },
                accessibilityLabel: "Space")
        }
    }

    // MARK: - Compact menus

    /// "Sections: All", "Sections: Urgent", "Sections: Urgent + 2".
    static func kindMenuTitle(for kinds: Set<ActionSection.Kind>) -> String {
        let chosen = kindOptions.filter { kinds.contains($0.kind) }.map(\.label)
        switch chosen.count {
        case 0:  return "Sections: All"
        case 1:  return "Sections: \(chosen[0])"
        default: return "Sections: \(chosen[0]) + \(chosen.count - 1)"
        }
    }

    static func statusTitle(_ status: ActionItemsFilter.Status) -> String {
        status.title
    }

    private var kindMenu: some View {
        Menu {
            Toggle("All sections", isOn: Binding(
                get: { filter.kinds.isEmpty },
                set: { if $0 { filter.kinds = [] } }
            ))
            Divider()
            ForEach(Self.kindOptions, id: \.kind) { opt in
                Toggle(opt.label, isOn: Binding(
                    get: { filter.kinds.contains(opt.kind) },
                    set: { _ in toggle(opt.kind) }
                ))
            }
            Divider()
            // The chips' right-click "Only X", for the folded row.
            Menu("Show only") {
                ForEach(Self.kindOptions, id: \.kind) { opt in
                    Button(opt.label) { filter.kinds = [opt.kind] }
                }
            }
        } label: {
            Text(Self.kindMenuTitle(for: filter.kinds))
                .font(DS.font(.label, weight: .medium))
                .lineLimit(1)
        }
        .menuStyle(.borderlessButton)
        .fixedSize()
        .help("Choose which sections to show")
        .accessibilityLabel("Sections")
        .accessibilityValue(Self.kindMenuTitle(for: filter.kinds))
    }

    private var statusMenu: some View {
        Menu {
            Picker("Show", selection: $filter.status) {
                ForEach(ActionItemsFilter.Status.allCases) { Text(Self.statusTitle($0)).tag($0) }
            }
            .pickerStyle(.inline)
        } label: {
            Text("Show: \(Self.statusTitle(filter.status))")
                .font(DS.font(.label, weight: .medium))
                .lineLimit(1)
        }
        .menuStyle(.borderlessButton)
        .fixedSize()
        .help("Show all, open, done or snoozed action items")
    }

    // MARK: - Segmented status

    private var statusSegment: some View {
        HStack(spacing: 2) {
            ForEach(ActionItemsFilter.Status.allCases) { s in
                segmentButton(s)
            }
        }
        .padding(2)
        .background(
            RoundedRectangle(cornerRadius: 7)
                .fill(DS.Paper.sunk.opacity(0.8))
                .overlay(RoundedRectangle(cornerRadius: 7).strokeBorder(DS.Rule.soft, lineWidth: 0.5))
        )
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Status")
    }

    private func segmentButton(_ s: ActionItemsFilter.Status) -> some View {
        let on = filter.status == s
        return Button {
            filter.status = s
        } label: {
            Text(Self.statusTitle(s))
                .font(DS.font(.label, weight: .medium))
                .lineLimit(1)
                .fixedSize()
                .foregroundStyle(on ? DS.Ink.p1 : DS.Ink.p2)
                .padding(.horizontal, 10)
                .padding(.vertical, 4)
                .frame(height: 22)
                .background {
                    if on {
                        RoundedRectangle(cornerRadius: 5).fill(DS.Paper.raised)
                            .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(DS.Rule.soft, lineWidth: 0.5))
                    }
                }
        }
        .buttonStyle(.plainHit)
        .accessibilitySelected(on)
    }

    // MARK: - Chips

    private var allChip: some View {
        chipButton(
            label: "All",
            kind: nil,
            count: nil,
            selected: filter.kinds.isEmpty,
            action: { filter.kinds = [] }
        )
        .help("Show tasks from every section")
    }

    private func kindChip(_ kind: ActionSection.Kind, label: String) -> some View {
        let selected = filter.kinds.contains(kind)
        return chipButton(
            label: label,
            kind: kind,
            count: nil,
            selected: selected,
            action: { toggle(kind) }
        )
        .contextMenu {
            Button("Only \(label)") { filter.kinds = [kind] }
            Button("Show all") { filter.kinds = [] }
        }
        .help(selected ? "Hide \(label) (right-click for solo)" : "Show \(label) (right-click for solo)")
    }

    @ViewBuilder
    private func chipButton(
        label: String,
        kind: ActionSection.Kind?,
        count: Int?,
        selected: Bool,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            HStack(spacing: 6) {
                if let kind {
                    KindMarker(kind: kind, size: 12)
                        .accessibilityHidden(true)
                }
                Text(label)
                    .fixedSize()
                if let count {
                    DSChipCount(count)
                }
            }
        }
        .buttonStyle(.dsChip(selected: selected))
    }

    // MARK: - Toggle logic

    /// Click behavior:
    /// - From "all" (empty set) → solo the clicked kind
    /// - Currently selected → deselect it; if that empties the set, snap back to "all"
    /// - Currently unselected → add to the current selection
    private func toggle(_ kind: ActionSection.Kind) {
        if filter.kinds.isEmpty {
            filter.kinds = [kind]
        } else if filter.kinds.contains(kind) {
            filter.kinds.remove(kind)
        } else {
            filter.kinds.insert(kind)
        }
    }
}
