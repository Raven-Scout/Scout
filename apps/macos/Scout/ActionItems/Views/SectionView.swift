import SwiftUI

struct SectionView: View {
    let section: ActionSection
    let displayedDate: Date
    let scoutDirectory: URL
    let selection: Binding<Set<UUID>>?
    /// How many of `section.tasks` to build. Owned by `ActionItemsView`, which
    /// also needs it to keep Select all to the rows actually on screen.
    let window: TaskWindow
    let onShowMore: () -> Void
    /// Builds every remaining row; offered only for a small remainder.
    var onShowAll: () -> Void = {}
    let onOp: @MainActor (WriteOp, Int?) async throws -> Void
    /// Opens the action item's page: a click on its row, or on its line under Recently completed.
    var openItem: (ActionTask) -> Void = { _ in }
    /// Display options from the profile (#52). Defaults draw today's rows.
    var density: ActionItemsDisplay.Density = .comfortable
    var fields = ActionItemsDisplay.Fields()
    /// Source kind of tasks merged into a "One list" section, so each row
    /// keeps its priority dot and snooze's `--from-kind`.
    var kinds: [UUID: ActionSection.Kind] = [:]
    /// Whether what is under the header is drawn. A folded section is its
    /// header line alone. Owned by `ActionItemsView` (`ListFolding`), which
    /// also needs it to keep the arrow keys and Select all to rows on screen.
    var isOpen = true
    /// Opens or folds the section: the whole header line is the button.
    /// `nil` for a section that never folds (Focus, Urgent).
    var onToggle: (() -> Void)? = nil
    /// The search and section chips in force, which open an archive block
    /// holding a match.
    var ask = ListFolding.Ask()
    /// Workstream names by upper-cased tag (`ActionItemRow.workstreamNames`), read once for the list.
    var workstreamNames: [String: String] = [:]

    /// Per-archive windows. Local: archive rows are never selectable, so
    /// nothing outside this view needs to know how many are shown.
    @State private var archiveWindows: [UUID: TaskWindow] = [:]
    /// Archive groups that are open, by group id (stable across reparses).
    /// Held here, not by the DisclosureGroup, so the whole line toggles it: on
    /// macOS a DisclosureGroup label does not react to clicks, only its small
    /// arrow does.
    @State private var archiveFolding = ListFolding()
    @Environment(\.highlightedTaskID) private var highlightedTaskID
    @Environment(\.taskRowAppeared) private var taskRowAppeared

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            if isOpen {
                content
                archive
            }
        }
        .padding(.bottom, isOpen ? 12 : 0)
    }

    @ViewBuilder
    private var content: some View {
        switch section.kind {
        case .focus:
            focus
        case .meetings:
            MeetingsTableView(tables: section.tables)
                .padding(.top, 4)
        case .done:
            completedList
        case .digest:
            DigestView(section: section)
        default:
            // Deliberately VStack, not LazyVStack (#83, second occurrence).
            // #84's four-way matrix cleared this inner stack on a 21-task
            // file, but heavier real content re-enters the same
            // non-convergent height-estimation loop — measured on macOS 26:
            // scrolling a 298-task day wedges the lazy build at 100% CPU,
            // never the VStack build. Sections are bounded and fully
            // materialized by the parser, so laziness buys nothing here.
            // The frame alignment below must stay .topLeading: a plain
            // VStack hugs its widest child, so horizontal alignment is
            // load-bearing where the width-greedy LazyVStack made it moot.
            // Eager means every row costs layout time, so only a window of
            // them is built — see `TaskWindow`.
            VStack(alignment: .leading, spacing: 0) {
                WindowSummaryRow(window: window, tasks: section.tasks, action: onShowMore, showAll: onShowAll)
                rowList(window.visible(section.tasks), selection: selection)
                ShowMoreRow(window: window, tasks: section.tasks, action: onShowMore, showAll: onShowAll)
            }
            .frame(maxWidth: .infinity, alignment: .topLeading)
        }
    }

    /// The rows on one list surface, a hairline between two (the prototype's `.list`), never a card each.
    /// A sub-item sits under its parent with no rule between them.
    @ViewBuilder
    private func rowList(_ tasks: ArraySlice<ActionTask>, selection: Binding<Set<UUID>>?) -> some View {
        if !tasks.isEmpty {
            let first = tasks.first?.id
            VStack(alignment: .leading, spacing: 0) {
                ForEach(tasks) { task in
                    ActionItemRow(
                        task: task,
                        kind: kinds[task.id] ?? section.kind,
                        displayedDate: displayedDate,
                        scoutDirectory: scoutDirectory,
                        selection: selection,
                        density: density,
                        fields: fields,
                        workstreamName: task.fields.topic.flatMap { workstreamNames[$0.uppercased()] },
                        onOp: onOp,
                        open: { openItem(task) }
                    )
                    // A cross-ref scrolls here by id and outlines the row for
                    // a moment (Raven-Scout/Scout#295).
                    .id(task.id)
                    .onAppear { taskRowAppeared?(task.id) }
                    .overlay(alignment: .top) {
                        if task.id != first, task.indentLevel == 0 { EditorialRule() }
                    }
                    .overlay {
                        if highlightedTaskID == task.id {
                            RoundedRectangle(cornerRadius: 8)
                                .strokeBorder(DS.Accent.fill, lineWidth: 1.5)
                                .padding(2)
                                .allowsHitTesting(false)
                        }
                    }
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 12))
            .editorialCard(padding: 0, cornerRadius: 12)
        }
    }

    // MARK: - Archive (`<details>` regions)

    /// Collapsed `<details>` regions, rendered the way the markdown means them:
    /// shut by default, one disclosure per region, below the live list. Their
    /// rows are real tasks, so a parked item can still be worked without
    /// leaving the app — it just doesn't compete with today's work for
    /// attention, and it stays out of the section count.
    @ViewBuilder
    private var archive: some View {
        if !section.collapsed.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(section.collapsed) { group in
                    archiveGroup(group)
                }
            }
            .padding(.top, 14)
        }
    }

    private func archiveGroup(_ group: ActionSection.CollapsedGroup) -> some View {
        let groupWindow = archiveWindows[group.id] ?? TaskWindow()
        // Shut until clicked; a search with a match inside opens it, so the
        // match is not left behind a closed line.
        let isOpen = Binding(
            get: { archiveFolding.isOpen(group, ask: ask) },
            set: { open in
                if open != archiveFolding.isOpen(group, ask: ask) { archiveFolding.toggle(group, ask: ask) }
            }
        )
        return DisclosureGroup(isExpanded: isOpen) {
            VStack(alignment: .leading, spacing: 0) {
                // Deliberately not selectable. `ActionItemsView` derives the
                // selectable set from `section.tasks`, so a checked archive row
                // would be reconciled away on the next reparse and silently
                // skipped by Copy, and "Select all" sweeping a 124-row parked
                // block into a copy isn't what the button means. Every other
                // action on the row still works.
                rowList(groupWindow.visible(group.tasks), selection: nil)
                ShowMoreRow(
                    window: groupWindow,
                    tasks: group.tasks,
                    action: { archiveWindows[group.id, default: TaskWindow()].showMore() },
                    showAll: { archiveWindows[group.id, default: TaskWindow()].showAll(in: group.tasks) }
                )
                ForEach(Array(group.bullets.enumerated()), id: \.offset) { _, bullet in
                    InlineMarkdownText(bullet)
                        .dsFont(.body, .serif)
                        .foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.vertical, 4)
                }
                MeetingsTableView(tables: group.tables)
            }
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .padding(.top, 6)
        } label: {
            Button {
                withMotion(.easeInOut(duration: 0.15)) { isOpen.wrappedValue.toggle() }
            } label: {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    InlineMarkdownText(group.summary.isEmpty ? "Archived" : group.summary)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p4)
                        .fixedSize(horizontal: false, vertical: true)
                    if !group.tasks.isEmpty {
                        Text("\(group.tasks.count)")
                            .font(DS.font(.caption, .mono, weight: .medium))
                            .foregroundStyle(DS.Ink.p4)
                    }
                    Spacer(minLength: 0)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit)
            .glossaryHelp(.archived)
        }
        .padding(.vertical, 4)
    }

    // MARK: - Header

    /// Section header styled after the handoff bundle: kind marker, uppercase
    /// sans label, monospaced count, optional hint on the right, sitting on a
    /// hairline rule. For a section that folds, the whole line is the button
    /// that opens and shuts it, with the cards' own arrow at the right.
    @ViewBuilder
    private var header: some View {
        if let onToggle {
            Button {
                withMotion(.easeInOut(duration: 0.15)) { onToggle() }
            } label: {
                headerLine(folds: true)
            }
            .buttonStyle(.plainHit)
            .accessibilityValue(isOpen ? "Expanded" : "Collapsed")
        } else {
            headerLine(folds: false)
        }
    }

    private func headerLine(folds: Bool) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            marker
                .alignmentGuide(.firstTextBaseline) { d in d[VerticalAlignment.center] + 4 }
            Text(section.title.uppercased())
                .font(DS.font(.label, weight: .semibold))
                .tracking(0.06 * 12)   // the prototype's `h2.sh`: letter-spacing 0.06em
                .foregroundStyle(DS.Ink.p2)
                .glossaryHelp(ifAny: Self.glossaryTerm(for: section))
            if let count = ListFolding.count(in: section) {
                Text("\(count)")
                    .font(DS.font(.caption, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
            }
            Spacer(minLength: 0)
            if let hint {
                Text(hint)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p4)
            }
            if folds {
                Image(systemName: isOpen ? "chevron.up" : "chevron.down")
                    .font(DS.font(.caption, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
                    .frame(width: 22)
                    .accessibilityHidden(true)
            }
        }
        // Folded lines sit close together, like a list of contents; an open
        // section keeps the air a section had.
        .padding(.top, isOpen ? 28 : 12)
        .padding(.bottom, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
        // An open section of rows has its own list surface under the header, as the prototype's `h2.sh`
        // sits over `.list`; a folded line and the other sections keep the rule.
        .overlay(alignment: .bottom) {
            if !(isOpen && Self.drawsRows(section.kind)) { EditorialRule() }
        }
    }

    /// The prototype's section dot for a priority section; the kind's symbol for the others.
    @ViewBuilder
    private var marker: some View {
        if DS.kindSymbol(section.kind) == nil {
            Circle()
                .fill(DS.priorityColor(section.kind))
                .frame(width: 8, height: 8)
                .frame(width: 15, height: 15, alignment: .leading)
                .accessibilityHidden(true)
        } else {
            KindMarker(kind: section.kind, size: 14)
                .frame(width: 15, alignment: .leading)
        }
    }

    /// Whether the section's open content is action item rows (`rowList`), not a list of its own.
    nonisolated static func drawsRows(_ kind: ActionSection.Kind) -> Bool {
        switch kind {
        case .focus, .meetings, .done, .digest: return false
        case .urgent, .todo, .watching, .personal, .neutral: return true
        }
    }

    /// The glossary word a section header explains on hover (audit #51).
    nonisolated static func glossaryTerm(for section: ActionSection) -> GlossaryTerm? {
        if BoardState.isParked(section) { return .parked }
        return section.kind == .done ? .done : nil
    }

    private var hint: String? {
        if BoardState.isParked(section) { return "set aside" }
        switch section.kind {
        case .urgent:   return "act today"
        case .todo:     return "this week"
        case .watching: return "no action required"
        case .focus:    return "ordered by weight"
        case .meetings: return "today"
        case .digest:   return "end-of-day synthesis"
        default:        return nil
        }
    }

    // MARK: - Focus (numbered editorial list)

    private var focus: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(Array(section.bullets.enumerated()), id: \.offset) { _, bullet in
                let split = ActionItemsParser.focusOrdinal(bullet)
                if let n = split.number {
                    focusItem(n: n, text: split.text)
                } else {
                    focusProse(split.text)
                }
            }
        }
        .padding(.top, 12)
    }

    /// A ranked line from the section's numbered list. The number is the
    /// source's own — the section is authored as a markdown ordered list, so
    /// counting rows here instead would both renumber it and print the ordinal
    /// twice.
    ///
    /// The top three get the priority-hue left border, mirroring the f1/f2/f3
    /// levels in the handoff bundle.
    private func focusItem(n: Int, text: String) -> some View {
        let accent: Color = {
            switch n {
            case 1:  return DS.Priority.urgent
            case 2:  return DS.Priority.todo
            case 3:  return DS.Priority.watch
            default: return DS.Rule.hard
            }
        }()
        return HStack(alignment: .top, spacing: 10) {
            Text("\(n)")
                .font(DS.font(.caption, .mono, weight: .medium))
                .foregroundStyle(DS.Ink.p4)
                .frame(width: 22, alignment: .trailing)
                .padding(.top, 3)
            InlineMarkdownText(text)
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p1)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.vertical, 10)
        .padding(.horizontal, 14)
        .background {
            Rectangle()
                .fill(DS.Paper.raised.opacity(0.6))
                .clipShape(RoundedCorners(radius: 6, corners: [.topRight, .bottomRight]))
        }
        .overlay(alignment: .leading) {
            Rectangle().fill(accent).frame(width: 2)
        }
    }

    /// The narrative around the list — the run's lede above it, the
    /// `⏸️ Verified negatives` note below. Prose, not a ranked item, so it gets
    /// no number and no card.
    private func focusProse(_ text: String) -> some View {
        InlineMarkdownText(text)
            .dsFont(.body, .serif)
            .foregroundStyle(DS.Ink.p2)
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 14)
    }

    // MARK: - Recently completed

    /// The finished tasks, one line each, under the section's own header line
    /// (which opens and shuts it like any other section).
    private var completedList: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(section.tasks) { t in
                if selection != nil {
                    completedRow(t)
                        .padding(.vertical, 4)
                } else {
                    // A Button, not a tap gesture, so the line also opens
                    // from the keyboard and VoiceOver.
                    Button {
                        openItem(t)
                    } label: {
                        completedRow(t)
                            .padding(.vertical, 4)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plainHit)
                    .help("Open action item")
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .padding(.top, 10)
    }

    private func completedRow(_ t: ActionTask) -> some View {
        HStack(alignment: .top, spacing: 8) {
            if selection != nil {
                completedSelectionButton(t)
            }
            Image(systemName: "checkmark")
                .font(DS.font(.caption2, weight: .medium))
                .foregroundStyle(DS.Priority.done)
            InlineMarkdownText(t.subject)
                .dsFont(.body, .serif)
                .strikethrough(color: DS.Ink.decorative)
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
                .frame(maxWidth: .infinity, alignment: .leading)
            if !t.comments.isEmpty {
                HStack(spacing: 3) {
                    Image(systemName: "text.bubble")
                        .font(DS.font(.micro))
                    Text("\(t.comments.count)")
                        .font(DS.font(.caption2, .mono))
                }
                .foregroundStyle(DS.Ink.p4)
                .padding(.top, 2)
                .accessibilityLabel("\(t.comments.count) comments")
            }
        }
    }

    private func completedSelectionButton(_ task: ActionTask) -> some View {
        let selected = selection?.wrappedValue.contains(task.id) == true
        return Button {
            guard let selection else { return }
            if selected {
                selection.wrappedValue.remove(task.id)
            } else {
                selection.wrappedValue.insert(task.id)
            }
        } label: {
            Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                .font(DS.font(.headline, weight: .medium))
                .foregroundStyle(selected ? DS.Accent.ink : DS.Ink.p4)
                .frame(width: 26, height: 24)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plainHit)
        .help(selected ? "Remove from copy selection" : "Add to copy selection")
        .accessibilityLabel(selected ? "Selected for copying" : "Select for copying")
    }
}

// MARK: - Geometry helper

/// Rounds the right side of the focus-item background so the accent stripe on
/// the left bleeds flush against the rule.
private struct RoundedCorners: Shape {
    var radius: CGFloat
    var corners: RectCorner

    struct RectCorner: OptionSet {
        let rawValue: Int
        static let topLeft     = RectCorner(rawValue: 1 << 0)
        static let topRight    = RectCorner(rawValue: 1 << 1)
        static let bottomLeft  = RectCorner(rawValue: 1 << 2)
        static let bottomRight = RectCorner(rawValue: 1 << 3)
    }

    func path(in rect: CGRect) -> Path {
        let tl = corners.contains(.topLeft)     ? radius : 0
        let tr = corners.contains(.topRight)    ? radius : 0
        let bl = corners.contains(.bottomLeft)  ? radius : 0
        let br = corners.contains(.bottomRight) ? radius : 0

        var path = Path()
        path.move(to: CGPoint(x: rect.minX + tl, y: rect.minY))
        path.addLine(to: CGPoint(x: rect.maxX - tr, y: rect.minY))
        if tr > 0 {
            path.addArc(center: CGPoint(x: rect.maxX - tr, y: rect.minY + tr),
                        radius: tr, startAngle: .degrees(-90), endAngle: .degrees(0), clockwise: false)
        }
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY - br))
        if br > 0 {
            path.addArc(center: CGPoint(x: rect.maxX - br, y: rect.maxY - br),
                        radius: br, startAngle: .degrees(0), endAngle: .degrees(90), clockwise: false)
        }
        path.addLine(to: CGPoint(x: rect.minX + bl, y: rect.maxY))
        if bl > 0 {
            path.addArc(center: CGPoint(x: rect.minX + bl, y: rect.maxY - bl),
                        radius: bl, startAngle: .degrees(90), endAngle: .degrees(180), clockwise: false)
        }
        path.addLine(to: CGPoint(x: rect.minX, y: rect.minY + tl))
        if tl > 0 {
            path.addArc(center: CGPoint(x: rect.minX + tl, y: rect.minY + tl),
                        radius: tl, startAngle: .degrees(180), endAngle: .degrees(270), clockwise: false)
        }
        path.closeSubpath()
        return path
    }
}
