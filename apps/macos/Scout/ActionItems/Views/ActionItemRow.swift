import SwiftUI

/// One action item in the Daily Briefing's List, the prototype's `rowHtml`: a priority dot, the title in the
/// serif face, a two-line summary, the reference chips, and a meta line with the space, the workstream,
/// due date, day change, status and the quick actions; a chevron, or a stamp for a done or snoozed one, at
/// the end. A click opens the action item's page (`open`); in Select mode it picks the row for copying instead.
///
/// Rows sit in one list surface, a hairline between each (`SectionView`), never a card each. The quick
/// actions are on every row for VoiceOver, and the cursor row's Done binds ⌘↵; they fade in by opacity on
/// the row's own hover or while it is the cursor row, and nothing on the list relays out on hover (#83).
/// At rest they are one picture with the buttons as its accessibility representation (`liveActions`).
///
/// Sub-items (`indentLevel > 0`) are the light indented lines they were under a card (`ActionItemNestedRow`).
struct ActionItemRow: View {
    enum QuickAction: Equatable {
        case done, snooze, copy, comment, agent, reopen

        /// The icon of an icon button; Reopen is a titled button.
        var systemImage: String? {
            switch self {
            case .done: return "checkmark"
            case .snooze: return "moon.zzz"
            case .copy: return "doc.on.doc"
            case .comment: return "text.bubble"
            case .agent: return "sparkles"
            case .reopen: return nil
            }
        }

        /// Saves to the day file, so it is off while writes are (the engine check, an earlier day).
        var needsWrites: Bool {
            switch self {
            case .done, .snooze, .comment, .reopen: return true
            case .copy, .agent: return false
            }
        }
    }

    /// Snoozed rows keep the open actions. Done rows can take a comment only by tag, as on the page.
    static func quickActions(for task: ActionTask) -> [QuickAction] {
        if task.done { return CommentRules.canComment(task) ? [.reopen, .comment] : [.reopen] }
        return [.done, .snooze, .copy, .comment, .agent]
    }

    /// Compact density draws the title and its lines without the summary.
    static func showsSummary(_ density: ActionItemsDisplay.Density) -> Bool {
        density == .comfortable
    }

    /// Each named workstream's name by its tag, upper-cased, as the page names one
    /// (`ActionItemPage.workstreamName`). Built once per reparse for the whole list.
    static func workstreamNames(_ topics: [TopicMeta]) -> [String: String] {
        var names: [String: String] = [:]
        for topic in topics where names[topic.tag.uppercased()] == nil {
            if let name = ActionItemPage.workstreamName(topic.tag, in: [topic]) {
                names[topic.tag.uppercased()] = name
            }
        }
        return names
    }

    /// The chips the View menu's fields let a row show. With `refs` off only the "carried" chip stays: it is
    /// the action item's age, not a reference.
    static func visibleChips(_ chips: [TaskChip], fields: ActionItemsDisplay.Fields) -> [TaskChip] {
        fields.refs ? chips : chips.filter { $0.glyph == .carry }
    }

    /// Where an action item stands going by its own line alone, for the note to Claude: a row has not read
    /// the rest of the file (a blocker is another line).
    static func plainState(_ task: ActionTask, kind: ActionSection.Kind) -> BoardState {
        if task.done || kind == .done { return .done }
        if task.snoozedUntil != nil { return .hold }
        switch task.fields.state {
        case .mine?:    return .mine
        case .doing?:   return .doing
        case .waiting?: return .waiting
        case .blocked?: return .blocked
        case .hold?:    return .hold
        case nil:       return kind == .watching ? .waiting : .mine
        }
    }

    enum Tap: Equatable { case open, toggleSelection }

    /// A click on the row opens its page, or in Select mode picks it.
    static func tap(selecting: Bool) -> Tap {
        selecting ? .toggleSelection : .open
    }

    let task: ActionTask
    let kind: ActionSection.Kind
    let displayedDate: Date
    let scoutDirectory: URL
    let selection: Binding<Set<UUID>>?
    let density: ActionItemsDisplay.Density
    let fields: ActionItemsDisplay.Fields
    /// The one-line Recently completed list. Archive groups in that section still use standard rows.
    let inCompletedList: Bool
    /// The workstream's name from `topics.md`, read once for the whole list; nil when it has none.
    let workstreamName: String?
    /// `@MainActor` is load-bearing: with default-MainActor and approachable concurrency, a non-isolated async
    /// closure would carry the WriteOp across an isolation boundary as a `sending` value, and the thunk
    /// over-releases its String payloads (EXC_BAD_ACCESS reading the op in the writer).
    let onOp: @MainActor (WriteOp) async throws -> Void
    let open: () -> Void

    init(task: ActionTask, kind: ActionSection.Kind, displayedDate: Date, scoutDirectory: URL,
         selection: Binding<Set<UUID>>?, density: ActionItemsDisplay.Density = .comfortable,
         fields: ActionItemsDisplay.Fields = .init(), workstreamName: String? = nil,
         inCompletedList: Bool = false,
         onOp: @escaping @MainActor (WriteOp) async throws -> Void, open: @escaping () -> Void) {
        self.task = task
        self.kind = kind
        self.displayedDate = displayedDate
        self.scoutDirectory = scoutDirectory
        self.selection = selection
        self.density = density
        self.fields = fields
        self.inCompletedList = inCompletedList
        self.workstreamName = workstreamName
        self.onOp = onOp
        self.open = open
    }

    @Environment(\.openKBNote) private var openKBNote
    @Environment(\.openCrossRef) private var openCrossRef
    @Environment(\.openURL) private var openURL
    @State private var hovered = false
    @Environment(\.rowBar) private var rowBar
    @Environment(\.rowBarCanReturnFocus) private var canReturnBarFocus
    @Environment(\.rowBarFocusList) private var focusList
    @FocusState private var focusedBar: RowBar?
    /// Remember how the bar opened, even when a different input closes it. Keep a keyboard or
    /// VoiceOver launcher live until focus has returned and then left it.
    @State private var returningBarFocus = false
    @State private var showingSnooze = false
    @Environment(\.actionItemDayFile) private var dayFile
    @State private var inlineError: String?
    @State private var didCopy = false
    @State private var copyReset: Task<Void, Never>?
    @Environment(\.cardClickFocus) private var clickFocus
    @Environment(\.actionItemsWritesEnabled) private var writesEnabled
    @Environment(\.actionItemsKeyboard) private var keyboard
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.briefingRowFacts) private var briefingRowFacts
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale

    var body: some View {
        if task.indentLevel > 0 && !inCompletedList {
            ActionItemNestedRow(task: task, kind: effectiveKind, selection: selection)
        } else {
            row
        }
    }

    /// Honors `--from-kind`: an urgent action item snoozed into the Snoozed section keeps its red dot.
    private var effectiveKind: ActionSection.Kind { task.snoozedFromKind ?? kind }
    /// The prototype's `.row.closed`: done, or put away until a later day.
    private var closed: Bool { task.done || task.snoozedUntil != nil }
    private var isCursor: Bool { keyboard.cursorID == task.id }
    private var isSelected: Bool { selection?.wrappedValue.contains(task.id) == true }
    private var activeBar: RowBar? {
        guard let bar = rowBar?.wrappedValue, bar.rowID == task.id else { return nil }
        return bar
    }

    // MARK: - The row

    private var row: some View {
        Group {
            if inCompletedList {
                completedRow
            } else {
                standardRow
            }
        }
        // The open bar spans this row; the entry exists only while this row's bar is open.
        .transformAnchorPreference(key: RowAgentAnchorKey.self, value: .bounds) { anchors, anchor in
            anchors[task.id]?.row = anchor
        }
        .onChange(of: activeBar) { previous, current in
            guard let previous, current == nil else { return }
            guard rowBar?.wrappedValue == nil, canReturnBarFocus() else {
                returningBarFocus = false
                focusedBar = nil
                return
            }
            // Wait for the field to leave the hierarchy. A replacement bar keeps its own focus.
            let returnToLauncher = returningBarFocus
            DispatchQueue.main.async {
                guard rowBar?.wrappedValue == nil, canReturnBarFocus() else {
                    if activeBar == nil { returningBarFocus = false }
                    return
                }
                if returnToLauncher {
                    focusedBar = previous
                } else {
                    focusedBar = nil
                    focusList(previous.rowID)
                }
            }
        }
        .onChange(of: focusedBar) { _, focused in
            if focused == nil, activeBar == nil { returningBarFocus = false }
        }
        .onDisappear {
            if activeBar != nil { rowBar?.wrappedValue = nil }
        }
    }

    /// Recently completed keeps its one-line label. The comment launcher sits outside the page button.
    @ViewBuilder
    private var completedRow: some View {
        let label = CompletedRowLabel(task: task, selection: selection)
        if selection != nil {
            label.padding(.vertical, 4)
        } else {
            HStack(spacing: 8) {
                Button(action: open) {
                    label
                        .padding(.vertical, 4)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plainHit) // ds-guard: hit area, the completed line
                .help("Open action item")
                if task.indentLevel == 0, CommentRules.canComment(task) {
                    quickButton(.comment, receivesBarFocus: true)
                        .background { barAnchor }
                }
            }
        }
    }

    private var standardRow: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: 14) {
                if let selection {
                    CopySelectionButton(id: task.id, selection: selection)
                }
                Circle()
                    .fill(DS.priorityColor(effectiveKind))
                    .frame(width: 8, height: 8)
                    .padding(.top, 8)
                    .accessibilityHidden(true)
                textColumn
                // Select mode hides the way in, as the prototype's `.selmode .chev` does.
                if selection == nil {
                    openButton
                }
            }
            .padding(.horizontal, 18)
            .padding(.vertical, density == .compact ? 8 : 14)
            // The row's own line opens the page; the error under it is not a way in.
            .contentShape(Rectangle())
            .onTapGesture { tapped() }
            // A click on the line makes it the cursor row and gives the list the keys, beside whatever the
            // click did (a quick action still does its own thing).
            .simultaneousGesture(TapGesture().onEnded { keyboard.focusCard?(task.id) })
            if let inlineError {
                Text(inlineError)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .textSelection(.enabled)
                    .padding(.horizontal, 18)
                    .padding(.bottom, 10)
            }
        }
        .background(hovered ? DS.Paper.hover : Color.clear)
        .onHover { hovered = $0 }
        .dsCursorRing(keyboard.ringID == task.id, cornerRadius: 8, outset: -2)
        .contextMenu { contextMenuItems }
    }

    private func tapped() {
        switch Self.tap(selecting: selection != nil) {
        case .open:
            open()
        case .toggleSelection:
            guard let selection else { return }
            if isSelected { selection.wrappedValue.remove(task.id) } else { selection.wrappedValue.insert(task.id) }
        }
    }

    // MARK: - Text column (the prototype's `.tx`)

    private var textColumn: some View {
        // Worked out once per body pass: `chips` walks the deep links and formats the carried-from date.
        let chips = self.chips
        let summary = Self.showsSummary(density) ? ActionItemSummary.parse(task.summary).lede : ""
        return VStack(alignment: .leading, spacing: 0) {
            InlineMarkdownText(task.subject)
                .dsFont(.headline, .serif, weight: .medium)
                .foregroundStyle(closed ? DS.Ink.p3 : DS.Ink.p1)
                .strikethrough(task.done, color: DS.Ink.decorative)
                .lineLimit(1)
                .frame(maxWidth: .infinity, alignment: .leading)
                // On the title alone, so the row's buttons don't read "Mark done, selected".
                .accessibilityAddTraits(isCursor ? .isSelected : [])
            if !summary.isEmpty {
                InlineMarkdownText(summary)
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p2)
                    .lineLimit(2)
                    .opacity(closed ? 0.6 : 1)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.top, 3)
            }
            if !chips.isEmpty {
                FlowLayout(spacing: 6, lineSpacing: 6) {
                    ForEach(chips) { chip in
                        referenceChip(chip)
                    }
                }
                .padding(.top, 8)
            }
            meta
                .padding(.top, 8)
        }
    }

    /// A chip opens what it names on a click. It is no Tab stop: the row is one stop, and the keyboard reaches
    /// the same references on the action item's page.
    @ViewBuilder
    private func referenceChip(_ chip: TaskChip) -> some View {
        referenceChipControl(chip).dsContainerItem()
    }

    @ViewBuilder
    private func referenceChipControl(_ chip: TaskChip) -> some View {
        let label = Text("\(Self.glyph(for: chip)) \(Self.referenceLabel(for: chip))").dsTag()
        if selection != nil {
            label
        } else if case .note(let path) = chip.inApp, let openKBNote {
            Button { openKBNote(path) } label: { label }
                .buttonStyle(.plainHit).help("Open \(path)")
        } else if case .task(let tag) = chip.inApp, let openCrossRef {
            Button { openCrossRef(tag) } label: { label }
                .buttonStyle(.plainHit).help("Open #\(tag)")
        } else if chip.links.count > 1 {
            Menu {
                ForEach(chip.links) { link in
                    Button(link.label) { openURL(link.url) }
                }
            } label: { label }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .help(chip.links.map { $0.url.absoluteString }.joined(separator: "\n"))
            .accessibilityLabel("Choose a link from \(Self.referenceLabel(for: chip))")
        } else if let url = chip.links.first?.url ?? Self.referenceURL(for: chip) {
            Button { openURL(url) } label: { label }
                .buttonStyle(.plainHit).help(url.absoluteString)
        } else {
            label
        }
    }

    /// The prototype's `REFICON` mark before a chip's label.
    static func glyph(_ glyph: TaskChip.Glyph) -> String {
        switch glyph {
        case .github:   return "⑂"
        case .linear:   return "◆"
        case .slack:    return "#"
        case .entity:   return "▤"
        case .crossRef: return "↔"
        case .carry:    return "↩"
        case .comments: return "✎"
        case .plain:    return "·"
        }
    }

    /// Entity references keep their note target; person notes use the prototype's @ mark.
    static func glyph(for chip: TaskChip) -> String {
        if case .note(let path) = chip.inApp,
           path.split(separator: "/").contains("people") { return "@" }
        if referenceURL(for: chip) != nil { return "↗" }
        return glyph(chip.glyph)
    }

    static func referenceLabel(for chip: TaskChip) -> String {
        referenceURL(for: chip)?.host ?? chip.label
    }

    private static func referenceURL(for chip: TaskChip) -> URL? {
        guard chip.glyph == .plain, let url = URL(string: chip.label),
              url.scheme == "https" || url.scheme == "http" else { return nil }
        return url
    }

    /// The reference chips the View menu's fields let the row show, as a summary: the page lists each
    /// reference as a link. With `refs` off only "carried" stays; the comment count when `comments` is on.
    private var chips: [TaskChip] {
        let carried = task.carriedInFrom.map { shortDate($0) }
        var chips = Self.visibleChips(TaskChip.chips(for: task, carriedLabel: carried), fields: fields)
        if fields.comments && !task.comments.isEmpty {
            chips.append(TaskChip(glyph: .comments, label: "\(task.comments.count)"))
        }
        return chips
    }

    // MARK: - Meta line (the prototype's `.meta`)

    /// The space, workstream, due date and day change wrap onto more lines when the row is narrow, as the
    /// prototype's `flex-wrap` does; the quick actions stay at the first line's trailing edge.
    private var meta: some View {
        let dueLabel = briefingRowFacts.day.flatMap { day in
            DueDate.parse(task.body, near: day, calendar: calendar).map {
                DueDate.label(due: $0, day: day, calendar: calendar, locale: locale)
            }
        }
        return HStack(alignment: .top, spacing: 8) {
            FlowLayout(spacing: 8, lineSpacing: 4) {
                if let tag = task.shortPrefix, let space = briefingRowFacts.spaces[tag] {
                    SpaceChip(space: space)
                }
                if let topic = task.fields.topic, !topic.isEmpty {
                    metaTag(workstreamName ?? "#\(topic)")
                        .help("Workstream #\(topic)")
                }
                if let dueLabel {
                    Text(dueLabel.text)
                        .font(DS.font(.caption2))
                        .foregroundStyle(dueLabel.urgency == .later ? DS.Ink.p3 : DS.Status.warn)
                        .accessibilityLabel("Due \(dueLabel.text)")
                }
                if let tag = task.shortPrefix, let change = briefingRowFacts.changes[tag] {
                    switch change {
                    case .new: DSPill("New today", tone: .accent)
                    case .changed: DSPill("Changed today", tone: .accent)
                    }
                }
                status
            }
            // The quick actions are drawn first and keep their width; the meta texts take what is left.
            .frame(maxWidth: .infinity, minHeight: selection == nil ? QuickActionsPicture.box.height : 0,
                   alignment: .leading)
            if selection == nil {
                quickActionsSlot
                    .layoutPriority(1)
            }
        }
    }

    private func metaTag(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption2, .mono, weight: .medium))
            .foregroundStyle(DS.Ink.p3)
            .lineLimit(1)
            .truncationMode(.middle)
    }

    /// The plan chip, the snooze date, or "Done · 1h" once `/scout-plan` has the time. A plain "Done" is the
    /// stamp's to say (`ActionItemPage.statusChip`).
    @ViewBuilder
    private var status: some View {
        switch ActionItemPage.statusChip(task, fields: fields, today: Date()) {
        case .done(let label):
            DSPill(label, tone: .ok)
        case .snoozed(let until):
            Label(shortDate(until), systemImage: "moon.zzz.fill")
                .labelStyle(RowChipLabelStyle())
                .dsTag(.mono)
        case .plan(let label):
            Label(label, systemImage: "clock")
                .labelStyle(RowChipLabelStyle())
                .dsTag(.mono)
                .help(TaskStatusLabels.planChipHelp(task.plan))
        case .none:
            EmptyView()
        }
    }

    // MARK: - Quick actions (the prototype's `.meta .qa`)

    /// Whether the quick actions are live buttons: under the pointer, on the cursor row (its Done binds
    /// ⌘↵), while one of them is in use. Every other open row draws them as one picture of the same size,
    /// with the buttons as its accessibility representation, so VoiceOver reaches them on every row. Live
    /// buttons on every row cost more layout than a collapsed card did.
    private var liveActions: Bool {
        hovered || isCursor || showingSnooze || didCopy || activeBar != nil || focusedBar != nil || returningBarFocus
    }

    /// One slot of fixed size, the prototype's `.meta .qa`: the picture always there, the live buttons laid
    /// over it box for box, so going live changes no layout. The slot fades from .55 to full strength on
    /// hover or on the cursor row (`transition: opacity .12s`); a closed row's stay at full strength.
    @ViewBuilder
    private var quickActionsSlot: some View {
        let actions = Self.quickActions(for: task)
        Group {
            if task.done {
                // Reopen is a titled button, so there is no picture.
                quickActions(actions, receivesBarFocus: true)
            } else {
                QuickActionsPicture(actions: actions, writesEnabled: writesEnabled)
                    .opacity(liveActions ? 0 : 1)
                    .accessibilityRepresentation { quickActions(actions) }
                    // Live, the buttons over it are the ones VoiceOver reads.
                    .accessibilityHidden(liveActions)
                    .overlay(alignment: .leading) {
                        if liveActions { quickActions(actions, receivesBarFocus: true) }
                    }
            }
        }
        .opacity(hovered || isCursor || closed || focusedBar != nil ? 1 : 0.55)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: hovered || isCursor)
        .background { barAnchor }
    }

    @ViewBuilder
    private var barAnchor: some View {
        if activeBar != nil {
            Color.clear
                .accessibilityHidden(true)
                .anchorPreference(key: RowAgentAnchorKey.self, value: .bounds) { anchor in
                    [task.id: RowAgentAnchor(bounds: anchor, task: task, kind: effectiveKind,
                                             scoutDirectory: scoutDirectory, onLaunchError: { inlineError = $0 },
                                             addComment: addComment, dayFile: dayFile)]
                }
        }
    }

    private func quickActions(_ actions: [QuickAction], receivesBarFocus: Bool = false) -> some View {
        HStack(spacing: QuickActionsPicture.spacing) {
            ForEach(actions, id: \.self) { action in
                quickButton(action, receivesBarFocus: receivesBarFocus)
            }
        }
    }

    @ViewBuilder
    private func quickButton(_ action: QuickAction, receivesBarFocus: Bool) -> some View {
        switch action {
        case .done:
            iconButton(action.systemImage ?? "", label: "Mark done", namesSubject: true,
                       shortcut: keyboard.doneShortcut(for: task.id)) {
                run(TaskActionsView.markDone(task))
            }
            .writeControl(writesEnabled)
        case .snooze:
            iconButton(action.systemImage ?? "", label: "Snooze", namesSubject: true) { showingSnooze = true }
                .writeControl(writesEnabled)
                .popover(isPresented: $showingSnooze) {
                    SnoozePopoverView(sourceDate: displayedDate) { target in
                        await runOp(TaskActionsView.snooze(task, until: target, kind: kind))
                        showingSnooze = false
                    } onCancel: {
                        showingSnooze = false
                    }
                }
        case .copy:
            iconButton(didCopy ? "checkmark" : action.systemImage ?? "", label: "Copy this action item",
                       help: "Copy this action item with its full context") { copy() }
        case .comment, .agent:
            let comment = action == .comment
            let bar: RowBar = comment ? .comment(task.id) : .agent(task.id)
            let launcher = iconButton(action.systemImage ?? "",
                                      label: comment ? "Comment" : "Start an agent session",
                                      help: comment ? nil : "Tell Claude what to do about this action item") {
                // A shortcut can invoke the button without first focusing it. The picture's
                // accessibility representation is also activated without a pointer.
                let event = NSApp.currentEvent?.type
                openBar(bar, returnToLauncher: !receivesBarFocus || event == .keyDown || event == .keyUp)
            }
            .writeControl(!action.needsWrites || writesEnabled)
            .accessibilityIdentifier(comment ? "briefing-row-comment-\(task.id)" : "briefing-row-agent-\(task.id)")
            // Keep the live button's identity stable across open, close and focus return. The picture's
            // accessibility representation never registers a second binding for the same focus state.
            if receivesBarFocus {
                launcher.focused($focusedBar, equals: bar)
                    .onKeyPress(keys: [.return, .space], phases: .down) { press in
                        guard press.modifiers.isEmpty, focusedBar == bar,
                              !action.needsWrites || writesEnabled else { return .ignored }
                        openBar(bar, returnToLauncher: true)
                        return .handled
                    }
            } else {
                launcher
            }
        case .reopen:
            Button("Reopen") { run(TaskActionsView.reopen(task)) }
                .buttonStyle(.ds(.secondary, size: .small))
                .writeControl(writesEnabled)
        }
    }

    /// `namesSubject`: VoiceOver hears which action item the button acts on ("Mark done: Reply to Priya"),
    /// as it moves from row to row without reading each title.
    private func iconButton(_ systemImage: String, label: String, help: String? = nil, namesSubject: Bool = false,
                            shortcut: KeyboardShortcut? = nil, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: systemImage)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p2)
                .frame(width: QuickActionsPicture.box.width, height: QuickActionsPicture.box.height)
                .background(RoundedRectangle(cornerRadius: QuickActionsPicture.radius)
                    .fill(DS.Paper.raised).stroke(DS.Rule.hard, lineWidth: 0.5))
        }
        .buttonStyle(.plainHit) // ds-guard: hit area, an icon button
        .keyboardShortcut(shortcut)
        .help(ShortcutLabel.help(help ?? label, shortcut))
        .accessibilityLabel(namesSubject ? "\(label): \(task.plainSubject)" : label)
    }

    /// The floating field takes the keys, so the click must not hand them to the list.
    private func openBar(_ bar: RowBar, returnToLauncher: Bool) {
        if !returnToLauncher { clickFocus?.claimKeys() }
        returningBarFocus = returnToLauncher
        rowBar?.wrappedValue = bar
    }

    private func copy() {
        TaskActionsView.copy(task, format: .fullContext, scoutDirectory: scoutDirectory)
        didCopy = true
        copyReset?.cancel()
        copyReset = Task { @MainActor in
            try? await Task.sleep(for: .seconds(1.5))
            guard !Task.isCancelled else { return }
            didCopy = false
        }
    }

    // MARK: - The way in (the prototype's `.chev`, or `.stamp` on a closed row)

    private var openButton: some View {
        Button(action: open) {
            Group {
                if closed {
                    RowStamp(done: task.done)
                } else {
                    // The prototype's `›`, as text: one fewer symbol image per row.
                    // Lighter than the title, as the prototype's 16px `.chev` under a 17px title.
                    Text(verbatim: "›")
                        .font(DS.font(.body))
                        .foregroundStyle(DS.Ink.p3)
                        .frame(width: 18, height: 22)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plainHit) // ds-guard: hit area, the row's chevron
        .help("Open action item")
        .accessibilityLabel("Open action item: \(task.plainSubject)")
        .padding(.top, 2)
    }

    // MARK: - Context menu

    @ViewBuilder
    private var contextMenuItems: some View {
        if task.done {
            Button("Reopen") { run(TaskActionsView.reopen(task)) }
                .disabled(!writesEnabled)
        } else {
            Button("Mark Done") { run(TaskActionsView.markDone(task)) }
                .disabled(!writesEnabled)
            Menu("Snooze") {
                ForEach(SnoozePopoverView.presets, id: \.label) { preset in
                    Button(preset.label) { snooze(days: preset.days) }
                }
            }
            .disabled(!writesEnabled)
        }
        Divider()
        Button("Open", action: open)
        Divider()
        Button("Copy") {
            TaskActionsView.copy(task, format: .fullContext, scoutDirectory: scoutDirectory)
        }
        Menu("Copy As") {
            ForEach(ClaudeLauncher.CopyFormat.allCases) { format in
                Button(format.label) {
                    TaskActionsView.copy(task, format: format, scoutDirectory: scoutDirectory)
                }
            }
        }
    }

    private func snooze(days: Int) {
        guard let target = SnoozePopoverView.presetTarget(days: days, from: displayedDate) else { return }
        run(TaskActionsView.snooze(task, until: target, kind: kind))
    }

    // MARK: - Writes

    private func run(_ op: WriteOp) {
        Task { await runOp(op) }
    }

    /// Sends `op` through the List's write path and keeps a failure under the row, in the shared wording.
    private func runOp(_ op: WriteOp) async {
        inlineError = await write(op)
    }

    /// Keep a comment failure inside the floating bar so the rows stay in place.
    private func addComment(_ text: String) async -> String? {
        await write(.addComment(subject: task.matchableSubject, shortPrefix: task.shortPrefix,
                                text: text, author: CommentAuthor.configuredName()))
    }

    private func write(_ op: WriteOp) async -> String? {
        do {
            try await onOp(op)
            return nil
        } catch let err as ActionItemsWriterError {
            let problem = WriteProblem.from(err, action: "save that change")
            return "\(problem.title). \(problem.message)"
        } catch {
            return error.localizedDescription
        }
    }

    /// "Dec 8", in the reader's locale: the same template as the action item page's chips (`PageDates`, whose
    /// formatters are made once per locale and calendar).
    private func shortDate(_ date: Date) -> String {
        PageDates.template("MMMd", date, calendar: calendar, locale: locale)
    }
}

private extension View {
    /// A quick action that saves: off, and dimmed, while writes are (`QuickAction.needsWrites`).
    func writeControl(_ enabled: Bool) -> some View {
        disabled(!enabled).opacity(enabled ? 1 : 0.45)
    }
}

/// An open row's quick actions (Done, Snooze, Copy, Comment, agent) drawn as one view, box for box where the
/// buttons sit: what a row shows until it is hovered or the cursor row (`ActionItemRow.liveActions`).
private struct QuickActionsPicture: View {
    static let box = CGSize(width: 28, height: 26)
    static let spacing: CGFloat = 4
    static let radius: CGFloat = DS.buttonCornerRadius
    /// The row's icon actions (`ActionItemRow.quickActions(for:)`), in order.
    let actions: [ActionItemRow.QuickAction]
    let writesEnabled: Bool

    var body: some View {
        let symbols = actions.compactMap { action in action.systemImage.map { (action, $0) } }
        let count = CGFloat(symbols.count)
        Canvas { context, _ in
            for (index, (action, name)) in symbols.enumerated() {
                let rect = CGRect(x: CGFloat(index) * (Self.box.width + Self.spacing), y: 0,
                                  width: Self.box.width, height: Self.box.height)
                let shape = Path(roundedRect: rect.insetBy(dx: 0.25, dy: 0.25), cornerRadius: Self.radius)
                // An action that saves is dimmed while writes are off, as its button is.
                var cell = context
                cell.opacity = action.needsWrites && !writesEnabled ? 0.45 : 1
                cell.fill(shape, with: .color(DS.Paper.raised))
                cell.stroke(shape, with: .color(DS.Rule.hard), lineWidth: 0.5)
                let symbol = cell.resolve(Text(Image(systemName: name)).font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p2))
                cell.draw(symbol, at: CGPoint(x: rect.midX, y: rect.midY))
            }
        }
        .frame(width: max(0, count * Self.box.width + (count - 1) * Self.spacing), height: Self.box.height)
    }
}

/// The prototype's `.stamp`: "DONE" or "SNOOZED", rotated a little, in the place of the chevron.
struct RowStamp: View {
    let done: Bool
    /// In a line of buttons (the action item page's bar), not at the top of a row.
    var inline = false

    var body: some View {
        let tint = done ? DS.Status.ok : DS.Accent.ink
        Text(done ? "DONE" : "SNOOZED")
            .font(DS.font(.caption2, .mono, weight: .semibold))
            .tracking(0.9)
            .foregroundStyle(tint)
            .padding(.horizontal, 6)
            .padding(.vertical, 1)
            .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(tint, lineWidth: 1.5))
            .rotationEffect(.degrees(-3))
            .padding(.top, inline ? 0 : 4)
    }
}

/// An icon close before its label, for a row's chips.
private struct RowChipLabelStyle: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 4) {
            configuration.icon.font(DS.font(.micro))
            configuration.title
        }
    }
}

/// Select mode's checkbox before a row: picks the action item for copying.
struct CopySelectionButton: View {
    let id: UUID
    let selection: Binding<Set<UUID>>
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let selected = selection.wrappedValue.contains(id)
        Button {
            if selected { selection.wrappedValue.remove(id) } else { selection.wrappedValue.insert(id) }
        } label: {
            Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                .font(DS.font(.headline, weight: .medium))
                .foregroundStyle(selected ? DS.Accent.ink : DS.Ink.p4)
                .contentTransition(reduceMotion ? .identity : .symbolEffect(.replace))
                .frame(width: 24, height: 24)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plainHit) // ds-guard: hit area, a checkbox
        .help(selected ? "Remove from copy selection" : "Add to copy selection")
        .accessibilityLabel(selected ? "Selected for copying" : "Select for copying")
        .accessibilityValue(selected ? "Selected" : "Not selected")
    }
}

/// A sub-item (depth 1 or more): no chrome, no page of its own, indented under its parent so the hierarchy
/// reads at a glance.
struct ActionItemNestedRow: View {
    let task: ActionTask
    let kind: ActionSection.Kind
    let selection: Binding<Set<UUID>>?

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            if let selection {
                CopySelectionButton(id: task.id, selection: selection)
            }
            Circle()
                .fill(DS.priorityColor(kind))
                .frame(width: 5, height: 5)
                .opacity(task.done ? 0.5 : 0.8)
                .padding(.top, 7)
            VStack(alignment: .leading, spacing: 4) {
                InlineMarkdownText(task.subject)
                    .dsFont(.body, .serif)
                    .foregroundStyle(task.done ? DS.Ink.p3 : DS.Ink.p2)
                    .strikethrough(task.done, color: DS.Ink.decorative)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                if !task.summary.isEmpty {
                    InlineMarkdownText(task.summary)
                        .dsFont(.label, .serif)
                        .foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .textSelection(.enabled)
        }
        .padding(.vertical, 6)
        .padding(.leading, CGFloat(task.indentLevel) * 24 + 16)
        .padding(.trailing, 14)
    }
}




