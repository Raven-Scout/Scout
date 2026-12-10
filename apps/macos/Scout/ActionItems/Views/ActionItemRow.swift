import SwiftUI

/// One action item in the Daily Briefing's List, the prototype's `rowHtml`: a priority dot, the title in the
/// serif face, a two-line summary, the reference chips, and a meta line with the tag, the workstream, the
/// status and the quick actions; a chevron, or a stamp for a done or snoozed one, at the end. A click opens
/// the action item's page (`open`); in Select mode it picks the row for copying instead.
///
/// Rows sit in one list surface, a hairline between each (`SectionView`), never a card each. The quick
/// actions are on every row for VoiceOver, and the cursor row's Done binds ⌘↵; they fade in by opacity on
/// the row's own hover or while it is the cursor row, and nothing on the list relays out on hover (#83).
/// At rest they are one picture with the buttons as its accessibility representation (`liveActions`).
///
/// Sub-items (`indentLevel > 0`) are the light indented lines they were under a card (`ActionItemNestedRow`).
struct ActionItemRow: View {
    enum QuickAction: Equatable {
        case done, snooze, copy, agent, reopen

        /// Saves to the day file, so it is off while writes are (the engine check, an earlier day).
        var needsWrites: Bool {
            switch self {
            case .done, .snooze, .reopen: return true
            case .copy, .agent: return false
            }
        }
    }

    /// Open (snoozed too: Snooze again changes the date; the engine has no Unsnooze): Done, Snooze, Copy and
    /// an agent session. Done: Reopen.
    static func quickActions(for task: ActionTask) -> [QuickAction] {
        task.done ? [.reopen] : [.done, .snooze, .copy, .agent]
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
    /// The workstream's name from `topics.md`, read once for the whole list; nil when it has none.
    let workstreamName: String?
    /// `@MainActor` for the reason the card gives: the op must not cross an isolation boundary.
    let onOp: @MainActor (WriteOp, Int?) async throws -> Void
    let open: () -> Void

    init(task: ActionTask, kind: ActionSection.Kind, displayedDate: Date, scoutDirectory: URL,
         selection: Binding<Set<UUID>>?, density: ActionItemsDisplay.Density = .comfortable,
         fields: ActionItemsDisplay.Fields = .init(), workstreamName: String? = nil,
         onOp: @escaping @MainActor (WriteOp, Int?) async throws -> Void, open: @escaping () -> Void) {
        self.task = task
        self.kind = kind
        self.displayedDate = displayedDate
        self.scoutDirectory = scoutDirectory
        self.selection = selection
        self.density = density
        self.fields = fields
        self.workstreamName = workstreamName
        self.onOp = onOp
        self.open = open
    }

    @State private var hovered = false
    @State private var asking = false
    @State private var showingSnooze = false
    @State private var inlineError: String?
    @State private var didCopy = false
    @State private var copyReset: Task<Void, Never>?
    @Environment(\.cardClickFocus) private var clickFocus
    @Environment(\.actionItemsWritesEnabled) private var writesEnabled
    @Environment(\.actionItemsKeyboard) private var keyboard
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        if task.indentLevel > 0 {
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

    // MARK: - The row

    private var row: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: 14) {
                if let selection {
                    CopySelectionButton(id: task.id, selection: selection)
                }
                Circle()
                    .fill(DS.priorityColor(effectiveKind))
                    .frame(width: 8, height: 8)
                    .opacity(task.done ? 0.5 : 1)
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
            if asking {
                PromptBox(context: { TaskActionsView.agentContext(task, kind: effectiveKind, scoutDirectory: scoutDirectory) },
                          session: task.fields.session, scoutDirectory: scoutDirectory, isOpen: $asking,
                          leadingInset: 14)
            }
            if let inlineError {
                Text(inlineError)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .textSelection(.enabled)
                    .padding(.horizontal, 18)
                    .padding(.bottom, 10)
            }
        }
        .background(rowFill)
        .contentShape(Rectangle())
        .onHover { hovered = $0 }
        .onTapGesture { tapped() }
        // A click anywhere on the row makes it the cursor row and gives the list the keys, beside whatever
        // the click did (a quick action still does its own thing).
        .simultaneousGesture(TapGesture().onEnded { keyboard.focusCard?(task.id) })
        .dsCursorRing(keyboard.ringID == task.id, cornerRadius: 8, outset: -2)
        .contextMenu { contextMenuItems }
    }

    /// Picked for copying, the prototype's `.picked`; under the pointer, `.row:hover`.
    private var rowFill: Color {
        if isSelected { return DS.Accent.wash.opacity(0.55) }
        return hovered ? DS.Paper.base : .clear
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
        let summary = Self.showsSummary(density) ? task.summary : ""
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
                        // One Text, the glyph in it as the prototype's `.ref` has it: a row builds no
                        // symbol image per chip.
                        Text("\(Self.glyph(chip.glyph)) \(chip.label)")
                            .dsTag()
                            .help(chip.links.map(\.label).joined(separator: ", "))
                    }
                }
                .padding(.top, 8)
            }
            meta
                .padding(.top, 8)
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

    /// The reference chips the View menu's fields let the row show, as a summary: the page lists each
    /// reference as a link. With `refs` off only "carried" stays; the comment count when `comments` is on.
    private var chips: [TaskChip] {
        let carried = task.carriedInFrom.map { Self.shortDate($0) }
        var chips = TaskCardView.visibleChips(TaskChip.chips(for: task, carriedLabel: carried), fields: fields)
        if fields.comments && !task.comments.isEmpty {
            chips.append(TaskChip(glyph: .comments, label: "\(task.comments.count)"))
        }
        return chips
    }

    // MARK: - Meta line (the prototype's `.meta`)

    private var meta: some View {
        HStack(alignment: .center, spacing: 8) {
            if let tag = task.shortPrefix {
                metaTag("#\(tag)")
            }
            if let topic = task.fields.topic, !topic.isEmpty {
                metaTag(workstreamName ?? "#\(topic)")
                    .help("Workstream #\(topic)")
            }
            status
            Spacer(minLength: 8)
            if selection == nil {
                quickActionsSlot
            }
        }
    }

    private func metaTag(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.caption2, .mono, weight: .medium))
            .foregroundStyle(DS.Ink.p3)
            .lineLimit(1)
    }

    /// The plan chip, the snooze date, or "Done · 1h" once `/scout-plan` has the time. A plain "Done" is the
    /// stamp's to say (`ActionItemPage.statusChip`).
    @ViewBuilder
    private var status: some View {
        switch ActionItemPage.statusChip(task, fields: fields, today: Date()) {
        case .done(let label):
            DSPill(label, tone: .ok)
        case .snoozed(let until):
            Label(Self.shortDate(until), systemImage: "moon.zzz.fill")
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
    /// ⌘↵), while one of them is in use, and on a done row. Every other row draws them as one picture of
    /// the same size, faded, with the buttons as its accessibility representation, so VoiceOver reaches
    /// them on every row: four buttons a row cost more layout than a collapsed card did.
    private var liveActions: Bool {
        task.done || hovered || isCursor || showingSnooze || didCopy
    }

    @ViewBuilder
    private var quickActionsSlot: some View {
        Group {
            if liveActions {
                quickActions
            } else {
                // The prototype's `.meta .qa` at rest; a snoozed row's stay at full strength (`.row.closed`).
                QuickActionsPicture(writesEnabled: writesEnabled)
                    .opacity(closed ? 1 : 0.55)
                    .accessibilityRepresentation { quickActions }
            }
        }
        // A fade, never a relayout: the picture and the buttons take the same room.
        .transition(.opacity)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.12), value: liveActions)
    }

    private var quickActions: some View {
        HStack(spacing: 4) {
            ForEach(Self.quickActions(for: task), id: \.self) { action in
                quickButton(action)
            }
        }
    }

    @ViewBuilder
    private func quickButton(_ action: QuickAction) -> some View {
        switch action {
        case .done:
            iconButton("checkmark", label: "Mark done", shortcut: keyboard.doneShortcut(for: task.id)) {
                run(TaskActionsView.markDone(task))
            }
            .writeControl(writesEnabled)
        case .snooze:
            iconButton("moon.zzz", label: "Snooze") { showingSnooze = true }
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
            iconButton(didCopy ? "checkmark" : "doc.on.doc", label: "Copy this action item",
                       help: "Copy this action item with its full context") { copy() }
        case .agent:
            iconButton("sparkles", label: "Start an agent session",
                       help: "Tell Claude what to do about this action item") { ask() }
        case .reopen:
            Button("Reopen") { run(TaskActionsView.reopen(task)) }
                .buttonStyle(.ds(.secondary, size: .small))
                .writeControl(writesEnabled)
        }
    }

    private func iconButton(_ systemImage: String, label: String, help: String? = nil,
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
        .accessibilityLabel(label)
    }

    /// Opens the box that sends a note about this action item to Claude. Its field takes the keys, so the
    /// click must not hand them to the list.
    private func ask() {
        clickFocus?.claimKeys()
        asking = true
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
                    Text(verbatim: "›")
                        .font(DS.font(.title))
                        .foregroundStyle(DS.Ink.p3)
                        .frame(width: 18, height: 22)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plainHit) // ds-guard: hit area, the row's chevron
        .help("Open action item")
        .accessibilityLabel("Open action item")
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
        do {
            try await onOp(op, task.lineNumber)
            inlineError = nil
        } catch let err as ActionItemsWriterError {
            let problem = WriteProblem.from(err, action: "save that change")
            inlineError = "\(problem.title). \(problem.message)"
        } catch {
            inlineError = error.localizedDescription
        }
    }

    /// "Dec 8". One shared formatter: a row with a snooze date or a carried chip formats per body pass.
    private static let shortDateFormatter: DateFormatter = {
        let fmt = DateFormatter()
        fmt.dateFormat = "MMM d"
        fmt.timeZone = .current
        return fmt
    }()

    static func shortDate(_ date: Date) -> String {
        shortDateFormatter.string(from: date)
    }
}

private extension View {
    /// A quick action that saves: off, and dimmed, while writes are (`QuickAction.needsWrites`).
    func writeControl(_ enabled: Bool) -> some View {
        disabled(!enabled).opacity(enabled ? 1 : 0.45)
    }
}

/// An open row's four quick actions (Done, Snooze, Copy, agent) drawn as one view, box for box where the
/// buttons sit: what a row shows until it is hovered or the cursor row (`ActionItemRow.liveActions`).
private struct QuickActionsPicture: View {
    static let box = CGSize(width: 28, height: 26)
    static let spacing: CGFloat = 4
    static let radius: CGFloat = 7
    static let symbols = ["checkmark", "moon.zzz", "doc.on.doc", "sparkles"]
    let writesEnabled: Bool

    var body: some View {
        let count = CGFloat(Self.symbols.count)
        Canvas { context, _ in
            for (index, name) in Self.symbols.enumerated() {
                let rect = CGRect(x: CGFloat(index) * (Self.box.width + Self.spacing), y: 0,
                                  width: Self.box.width, height: Self.box.height)
                let shape = Path(roundedRect: rect.insetBy(dx: 0.25, dy: 0.25), cornerRadius: Self.radius)
                // Done and Snooze save: dimmed while writes are off, as the buttons are.
                var cell = context
                cell.opacity = index < 2 && !writesEnabled ? 0.45 : 1
                cell.fill(shape, with: .color(DS.Paper.raised))
                cell.stroke(shape, with: .color(DS.Rule.hard), lineWidth: 0.5)
                let symbol = cell.resolve(Text(Image(systemName: name)).font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p2))
                cell.draw(symbol, at: CGPoint(x: rect.midX, y: rect.midY))
            }
        }
        .frame(width: count * Self.box.width + (count - 1) * Self.spacing, height: Self.box.height)
    }
}

/// The prototype's `.stamp`: "DONE" or "SNOOZED", rotated a little, in the place of the chevron.
private struct RowStamp: View {
    let done: Bool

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
            .padding(.top, 4)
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




