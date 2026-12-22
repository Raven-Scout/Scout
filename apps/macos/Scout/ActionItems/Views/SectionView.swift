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
    /// Display options from the profile (#52). Defaults draw today's cards.
    var density: ActionItemsDisplay.Density = .comfortable
    var fields = ActionItemsDisplay.Fields()
    /// The section each moved row was filed in (a pick shown under Focus, a
    /// snoozed row), so the row keeps its priority stripe and snooze's
    /// `--from-kind`.
    var kinds: [UUID: ActionSection.Kind] = [:]
    /// Whether what is under the header is drawn. A folded section is its
    /// header line alone. Owned by `ActionItemsView` (`ListFolding`), which
    /// also needs it to keep the arrow keys and Select all to rows on screen.
    var isOpen = true
    /// Opens or folds the section: the whole header line is the button.
    /// `nil` for a section that never folds (Focus; Urgent without picks).
    var onToggle: (() -> Void)? = nil
    /// The search in force, which opens an archive block holding a match.
    var ask = ListFolding.Ask()
    /// The words on the header line when they differ from the file's own
    /// ("Also urgent", "Set aside").
    var title: String? = nil
    /// Focus's lines as the page built them: picks and text. `nil`, from a
    /// caller that built no page, draws the section's own lines as text.
    var focusLines: [ActionItemsPage.FocusLine]? = nil
    /// Where each item stands (`ActionItemsPage.states`).
    var states: [UUID: BoardState] = [:]
    /// Closes an Inbox or Loose ends entry. `nil` while that can't be saved.
    var onDismissEntry: ((SideEntry) -> Void)? = nil

    /// Per-archive windows. Local: archive rows are never selectable, so
    /// nothing outside this view needs to know how many are shown.
    @State private var archiveWindows: [UUID: TaskWindow] = [:]
    /// How many Inbox or Loose ends entries are built; like `TaskWindow`.
    @State private var entryLimit = TaskWindow.pageSize
    /// The review pass in progress: the items it set out to walk
    /// (`ReviewPass` keys), and the ones already decided.
    @State private var review: [String]?
    @State private var reviewed: Set<String> = []
    @State private var reviewNote: String?
    /// What "Keep" remembers (`ReviewKept`), on this Mac only.
    @AppStorage("actionItems.reviewKept") private var keptRaw = ""
    @Environment(\.actionItemsKeyboard) private var keyboard
    @Environment(\.actionItemsWritesEnabled) private var writesEnabled
    /// Done rows opened into a full card, where comments can be read and added
    /// (#52). Task ids survive the reparse after a write, so a card stays open
    /// while its new comment saves.
    @State private var openDoneIDs: Set<UUID> = []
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
                if let review {
                    reviewPass(review)
                } else {
                    reviewOffer
                    content
                    archive
                }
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
        case _ where isSideList:
            sideList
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
                ForEach(window.visible(section.tasks)) { task in
                    row(task)
                }
                ShowMoreRow(window: window, tasks: section.tasks, action: onShowMore, showAll: onShowAll)
            }
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .padding(.top, 12)
        }
    }

    /// One item's row. `note` is Focus's reason for a pick.
    private func row(_ task: ActionTask, note: String? = nil, selectable: Bool = true) -> some View {
        TaskCardView(
            task: task,
            kind: kinds[task.id] ?? section.kind,
            displayedDate: displayedDate,
            scoutDirectory: scoutDirectory,
            selection: selectable ? selection : nil,
            density: density,
            fields: fields,
            state: states[task.id],
            note: note,
            onOp: onOp
        )
        // A cross-ref chip scrolls here by id and outlines the
        // row for a moment (Raven-Scout/Scout#295).
        .id(task.id)
        .onAppear { taskRowAppeared?(task.id) }
        .overlay {
            if highlightedTaskID == task.id {
                // The task card's own radius (it was 8 on a 10 card).
                RoundedRectangle(cornerRadius: 10)
                    .strokeBorder(DS.Accent.fill, lineWidth: 1.5)
                    .padding(.bottom, 10)
                    .allowsHitTesting(false)
            }
        }
    }

    // MARK: - Inbox and Loose ends

    private var isSideList: Bool { ActionItemsPage.isSideList(section) }
    private var isParked: Bool { BoardState.isParked(section) }

    /// The entries nobody closed yet, one line each, with a × that closes
    /// one. A page of them is built at a time, like the task lists.
    private var sideList: some View {
        let entries = ActionItemsPage.entries(in: section)
        return VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(entries.prefix(entryLimit).enumerated()), id: \.offset) { _, entry in
                SideEntryRow(entry: entry, onClose: onDismissEntry.map { close in { close(entry) } })
            }
            if entries.count > entryLimit {
                HStack(spacing: 10) {
                    Button("Show \(min(TaskWindow.pageSize, entries.count - entryLimit)) more") {
                        entryLimit += TaskWindow.pageSize
                    }
                    .buttonStyle(.ds(.link, size: .small))
                    Text("\(entries.count - entryLimit) not shown")
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p4)
                }
            }
            // A task filed under the heading is still a task.
            ForEach(window.visible(section.tasks)) { task in
                row(task)
            }
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .padding(.top, 10)
    }

    // MARK: - Review the oldest

    /// Keeps that have not run out yet.
    private var kept: Set<String> { ReviewKept(raw: keptRaw).active(on: Date()) }

    /// The keys of the items a pass started now would walk.
    private var reviewCandidates: [String] {
        if isSideList {
            return ReviewPass.oldest(ActionItemsPage.entries(in: section), kept: kept, fileDate: displayedDate)
                .map(ReviewPass.key(for:))
        }
        if isParked {
            return ReviewPass.oldest(ActionItemsPage.allTasks(in: section), kept: kept).map(ReviewPass.key(for:))
        }
        return []
    }

    static func reviewOfferTitle(count: Int) -> String {
        count == 1 ? "Review this one" : "Review the oldest \(count)"
    }

    /// Scout never retires an item from these sections on its own, so they
    /// only grow. The offer walks the oldest few, one decision each.
    @ViewBuilder
    private var reviewOffer: some View {
        if isSideList || isParked, !ask.isSearching, selection == nil {
            let candidates = reviewCandidates
            if !candidates.isEmpty {
                HStack(spacing: 10) {
                    Button(Self.reviewOfferTitle(count: candidates.count)) {
                        reviewed = []
                        reviewNote = nil
                        review = candidates
                    }
                    .buttonStyle(.ds(.link, size: .small))
                    Text(isParked ? "Keep each one here, or bring it back." : "Keep each one, or let it go.")
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p4)
                    Spacer(minLength: 0)
                }
                .padding(.top, 10)
            }
        }
    }

    private func reviewPass(_ keys: [String]) -> some View {
        let left = keys.filter { !reviewed.contains($0) }
        let tasks = Dictionary(
            ActionItemsPage.allTasks(in: section).filter { !$0.done && $0.indentLevel == 0 }
                .map { (ReviewPass.key(for: $0), $0) },
            uniquingKeysWith: { first, _ in first })
        let entries = Dictionary(
            ActionItemsPage.entries(in: section).map { (ReviewPass.key(for: $0), $0) },
            uniquingKeysWith: { first, _ in first })
        // An item finished, snoozed or closed meanwhile is no longer here.
        let remaining = left.filter { tasks[$0] != nil || entries[$0] != nil }
        return VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 10) {
                Text(remaining.isEmpty ? "All reviewed." : "Reviewing \(keys.count) · \(remaining.count) left")
                    .font(DS.font(.caption, weight: .medium))
                    .foregroundStyle(DS.Ink.p2)
                Spacer(minLength: 0)
                Button("Finish") {
                    review = nil
                    reviewNote = nil
                }
                .buttonStyle(.ds(.secondary, size: .small))
            }
            .padding(.vertical, 10)
            if let reviewNote {
                Text(reviewNote)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                    .padding(.bottom, 8)
            }
            ForEach(remaining, id: \.self) { key in
                if let task = tasks[key] {
                    row(task, selectable: false)
                    reviewButtons(for: task, key: key)
                } else if let entry = entries[key] {
                    SideEntryRow(entry: entry, onClose: nil)
                    reviewButtons(for: entry, key: key)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .topLeading)
    }

    static let keepHelp = "Leave it here. It won't come up in a review for \(ReviewPass.keepDays) days."
    /// Says when it happens: the app only leaves Scout a note.
    static let bringBackHelp = "Ask Scout to put it back on your list. It moves on Scout's next run."

    /// A set-aside item: keep it here, or ask for it back. Done and Snooze
    /// are on its row above. There is no "Let go": the app can't yet move
    /// one item out of the day's file.
    private func reviewButtons(for task: ActionTask, key: String) -> some View {
        HStack(spacing: 8) {
            Button("Keep") { keep(key) }
                .buttonStyle(.ds(.secondary, size: .small))
                .help(Self.keepHelp)
            Button("Bring back") { bringBack(task, key: key) }
                .buttonStyle(.ds(.secondary, size: .small))
                .disabled(!writesEnabled || !TaskCardView.canComment(task))
                .help(Self.bringBackHelp)
            Spacer(minLength: 0)
        }
        .padding(.leading, 14)
        .padding(.bottom, 14)
    }

    /// An Inbox or Loose ends entry: keep it, or close it.
    private func reviewButtons(for entry: SideEntry, key: String) -> some View {
        HStack(spacing: 8) {
            Button("Keep") { keep(key) }
                .buttonStyle(.ds(.secondary, size: .small))
                .help(Self.keepHelp)
            if let onDismissEntry {
                Button("Let go") {
                    onDismissEntry(entry)
                    reviewed.insert(key)
                }
                .buttonStyle(.ds(.secondary, size: .small))
                .help(SideEntryRow.closeHelp)
            }
            Spacer(minLength: 0)
        }
        .padding(.top, 6)
        .padding(.bottom, 14)
    }

    private func keep(_ key: String) {
        var store = ReviewKept(raw: keptRaw)
        store.prune(on: Date())
        store.keep(key, on: Date())
        keptRaw = store.raw
        reviewed.insert(key)
    }

    /// A comment on the item is how the reader tells Scout anything about
    /// it; Scout reads it on its next run and moves the item.
    private func bringBack(_ task: ActionTask, key: String) {
        Task {
            do {
                try await onOp(.addComment(
                    subject: task.matchableSubject, shortPrefix: task.shortPrefix,
                    text: ReviewPass.bringBackComment, author: CommentAuthor.configuredName()
                ), task.lineNumber)
                reviewed.insert(key)
                reviewNote = "Asked Scout to bring “\(task.plainSubject)” back. It moves on Scout's next run."
            } catch {
                reviewNote = "Couldn't save that for “\(task.plainSubject)”. Try again."
            }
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
                ForEach(groupWindow.visible(group.tasks)) { task in
                    // Deliberately not selectable. `ActionItemsView`
                    // derives the selectable set from `section.tasks`, so a
                    // checked archive row would be reconciled away on the
                    // next reparse and silently skipped by Copy — and
                    // "Select all" sweeping a 124-row parked block into a
                    // copy isn't what the button means. Every other action
                    // on the card still works.
                    row(task, selectable: false)
                }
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
            // The arrow keys stop on a folding section's header line, where
            // Return or Space opens it (`ActionItemsKeyboardContext.stops`).
            .dsCursorRing(keyboard.ringID == section.id, cornerRadius: 4)
        } else {
            headerLine(folds: false)
        }
    }

    private func headerLine(folds: Bool) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            KindMarker(kind: section.kind, size: 14)
                .frame(width: 15, alignment: .leading)
                .alignmentGuide(.firstTextBaseline) { d in d[VerticalAlignment.center] + 4 }
            Text((title ?? section.title).uppercased())
                .font(DS.font(.label, weight: .medium))
                .tracking(0.05 * 12)   // letter-spacing: 0.04em → 0.48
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
        .overlay(alignment: .bottom) {
            EditorialRule()
        }
    }

    /// The glossary word a section header explains on hover (audit #51).
    nonisolated static func glossaryTerm(for section: ActionSection) -> GlossaryTerm? {
        if BoardState.isParked(section) { return .parked }
        return section.kind == .done ? .done : nil
    }

    private var hint: String? {
        if isParked { return "out of the way until you bring it back" }
        if isSideList { return "not on your list yet" }
        if section.id == ActionItemsPage.snoozedSectionID { return "back on the day you picked" }
        switch section.kind {
        case .urgent:   return "act today"
        case .todo:     return "this week"
        case .watching: return "no action required"
        case .focus:    return "start here"
        case .meetings: return "today"
        case .digest:   return "end-of-day synthesis"
        default:        return nil
        }
    }

    // MARK: - Focus (Scout's picks, then the lines around them)

    /// The section's own lines as text, for a caller that built no page.
    static func textLines(_ bullets: [String]) -> [ActionItemsPage.FocusLine] {
        bullets.enumerated().map { index, bullet in
            let split = ActionItemsParser.focusOrdinal(bullet)
            return .text(number: split.number, text: split.text, index: index)
        }
    }

    private var focus: some View {
        let lines = focusLines ?? Self.textLines(section.bullets)
        return VStack(alignment: .leading, spacing: 0) {
            ForEach(lines) { line in
                switch line {
                case .pick(let number, let why, let taskID):
                    focusPick(number: number, why: why, taskID: taskID)
                case .text(let number?, let text, _):
                    focusItem(n: number, text: text)
                        .padding(.bottom, 10)
                case .text(nil, let text, _):
                    focusProse(text)
                        .padding(.bottom, 10)
                }
            }
        }
        .padding(.top, 12)
    }

    /// One of Scout's picks: the item's own row, so it can be opened,
    /// finished or snoozed right here, with the pick's number beside it and
    /// its reason under the title. Its sub-rows follow it.
    @ViewBuilder
    private func focusPick(number: Int?, why: String, taskID: UUID) -> some View {
        if let start = section.tasks.firstIndex(where: { $0.id == taskID }) {
            let family = section.tasks[start...].prefix { $0.id == taskID || $0.indentLevel > 0 }
            HStack(alignment: .top, spacing: 8) {
                Text(number.map(String.init) ?? "")
                    .font(DS.font(.caption, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
                    .frame(width: 18, alignment: .trailing)
                    .padding(.top, 13)
                    .accessibilityHidden(number == nil)
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(family)) { task in
                        row(task, note: task.id == taskID ? why : nil)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .topLeading)
            }
        }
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
                if openDoneIDs.contains(t.id) {
                    TaskCardView(
                        task: t,
                        kind: section.kind,
                        displayedDate: displayedDate,
                        scoutDirectory: scoutDirectory,
                        selection: selection,
                        startsExpanded: true,
                        onCollapse: { openDoneIDs.remove(t.id) },
                        density: density,
                        fields: fields,
                        onOp: onOp
                    )
                } else if selection != nil {
                    completedRow(t)
                        .padding(.vertical, 4)
                } else {
                    // A Button, not a tap gesture, so the row also opens
                    // from the keyboard and VoiceOver.
                    Button {
                        openDoneIDs.insert(t.id)
                    } label: {
                        completedRow(t)
                            .padding(.vertical, 4)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plainHit)
                    .help("Open to read and add comments")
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
            if CommentDraftStore.shared.mark(for: .init(task: t, displayedDate: displayedDate)).isDrafted {
                CommentDraftMarker()
            }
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
