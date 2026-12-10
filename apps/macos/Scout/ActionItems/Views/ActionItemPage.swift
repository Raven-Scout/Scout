import SwiftUI

/// The page an action item opens into over the Daily Briefing (the prototype's `openItem`): a header with
/// its priority dot, title and meta chips; a main column with the action item's own text, its context note
/// and its comments; a side column with Details, References and Linked notes; and a bar pinned at the
/// bottom with Done, Snooze, Copy and an agent session, or, on an earlier day, the read-only line.
///
/// The page has its own keys while nothing inside it does (`ActionItemPageKeys`): D, S, R and Esc.
struct ActionItemPage: View {
    struct Fact: Equatable {
        let label: String
        let value: String
    }

    let task: ActionTask
    let section: ActionSection
    let displayedDate: Date
    let today: Date
    let scoutDirectory: URL
    let crumbs: [BriefingBreadcrumb.Crumb]
    let pager: BriefingPager.Position?
    /// The shared write path (`ActionItemWrites.submit`), with the page's own follow-up after a Done or a
    /// Reopen. Throws when the write did not land.
    let onOp: @MainActor (WriteOp, Int?) async throws -> Void
    let onBack: () -> Void
    let onCrumb: (BriefingBreadcrumb.Crumb.Target) -> Void
    let onPage: (UUID) -> Void
    /// Pushes a note page; every note link on this page goes through it.
    let openNote: (String) -> Void
    let openOnToday: () -> Void

    /// The context note as read in `.task`, never in `body`.
    @State private var note: TaskContextNote.Note?
    @State private var noteBlocks: [MarkdownBodyBlock] = []
    /// Whether the read has run, so the page doesn't say "no context note yet" before it looked.
    @State private var noteRead = false
    @State private var sideBeside = true
    @State private var snoozeShown = false
    /// The "Start an agent session" prompt is open.
    @State private var asking = false
    @State private var editorFocused = false
    @State private var inlineError: String?
    @FocusState private var pageFocused: Bool
    /// Off while the engine check fails; the page's day decides the rest (`dayWritable`).
    @Environment(\.actionItemsWritesEnabled) private var writesEnabled
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale

    // MARK: - What the page says

    /// Priority (the section title), Workstream (`fields.topic` as its tag, "#BBBB", when set), Tag ("#XI7391"),
    /// Note created / Note updated (when the frontmatter has them), in that order.
    static func facts(task: ActionTask, section: ActionSection, note: TaskContextNote.Note?,
                      calendar: Calendar, locale: Locale) -> [Fact] {
        var facts = [Fact(label: "Priority", value: section.title)]
        if let topic = task.fields.topic, !topic.isEmpty { facts.append(Fact(label: "Workstream", value: "#\(topic)")) }
        if let tag = task.shortPrefix { facts.append(Fact(label: "Tag", value: "#\(tag)")) }
        if let created = note?.frontmatter.created {
            facts.append(Fact(label: "Note created",
                              value: NoteFrontmatter.dayString(created, calendar: calendar, locale: locale)))
        }
        if let updated = note?.frontmatter.updated {
            facts.append(Fact(label: "Note updated",
                              value: NoteFrontmatter.dayString(updated, calendar: calendar, locale: locale)))
        }
        return facts
    }

    /// "Read only: this is Tuesday, December 8."
    static func readOnlyLine(day: Date, calendar: Calendar, locale: Locale) -> String {
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.locale = locale
        formatter.setLocalizedDateFormatFromTemplate("EEEEMMMMd")
        return "Read only: this is \(formatter.string(from: day))."
    }

    /// The shown day takes writes (`DayWriteRule`); an earlier day is read only.
    private var dayWritable: Bool { DayWriteRule.allowsWrites(displayed: displayedDate, today: today) }
    private var writable: Bool { dayWritable && writesEnabled }
    private var kind: ActionSection.Kind { task.snoozedFromKind ?? section.kind }

    /// The page holds the keys itself: not the comment box, the agent prompt or the Snooze popover.
    private var pageOwnsKeys: Bool { pageFocused && !editorFocused && !snoozeShown && !asking }

    // MARK: - Body

    var body: some View {
        BriefingPageFrame(crumbs: crumbs, pager: pager, onBack: onBack, onCrumb: onCrumb, onPage: onPage) {
            header
        } content: {
            grid
        } bar: {
            bar
        }
        .dsFocusContainer($pageFocused, showsCursor: pageOwnsKeys)
        .onKeyPress(phases: .down) { press in
            guard let action = ActionItemPageKeys.action(for: press.key, modifiers: press.modifiers,
                                                         done: task.done, writable: writable,
                                                         ownsKeys: pageOwnsKeys) else { return .ignored }
            perform(action)
            return .handled
        }
        .onPreferenceChange(CommentEditorFocusedKey.self) { focused in
            // A comment sent or cancelled, or the prompt closed, takes its field away: the page has the keys
            // again.
            if editorFocused, !focused { pageFocused = true }
            editorFocused = focused
        }
        .onChange(of: asking) { _, open in if !open { pageFocused = true } }
        .onChange(of: snoozeShown) { _, open in if !open { pageFocused = true } }
        // A turn later: until then the page's focus sink isn't in its window, and the focus would be dropped.
        .onAppear { DispatchQueue.main.async { pageFocused = true } }
        .task(id: task.shortPrefix) {
            let read = TaskContextNote.read(tag: task.shortPrefix, scoutDirectory: scoutDirectory,
                                            timeZone: calendar.timeZone)
            note = read
            noteBlocks = read.map { MarkdownBodyBlock.blocks(from: $0.body) } ?? []
            noteRead = true
        }
        // One way to open a note from the Daily Briefing: on the stack. A note reference and a wikilink in
        // the action item's text open here exactly like a linked note.
        .environment(\.openKBNote, StableAction { openNote($0) })
        // Cleared first: every `StableAction` compares equal, so SwiftUI keeps the window's (which opens the
        // Knowledge Base) when one is written straight over it.
        .environment(\.openKBNote, nil)
    }

    private func perform(_ action: ActionItemPageKeys.Action) {
        switch action {
        case .done:
            run(.markDone(subject: task.matchableSubject, shortPrefix: task.shortPrefix))
        case .reopen:
            run(.reopen(subject: task.matchableSubject, shortPrefix: task.shortPrefix))
        case .snooze:
            snoozeShown = true
        case .back:
            onBack()
        }
    }

    private func run(_ op: WriteOp) {
        Task { await runOp(op) }
    }

    /// Sends `op` and keeps a failure on the page. Returns whether it landed, so the composer keeps its text
    /// when it did not.
    @discardableResult
    private func runOp(_ op: WriteOp) async -> Bool {
        do {
            try await onOp(op, task.lineNumber)
            inlineError = nil
            return true
        } catch let err as ActionItemsWriterError {
            let problem = WriteProblem.from(err, action: "save that change")
            inlineError = "\(problem.title). \(problem.message)"
        } catch {
            inlineError = error.localizedDescription
        }
        return false
    }

    // MARK: - Header (the prototype's `.mh`)

    private var header: some View {
        VStack(spacing: 0) {
            HStack(alignment: .top, spacing: 14) {
                Circle()
                    .fill(DS.priorityColor(kind))
                    .frame(width: 10, height: 10)
                    .padding(.top, 14)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 8) {
                    InlineMarkdownText(task.subject)
                        .dsFont(.display, .serif, weight: .medium)
                        .foregroundStyle(task.done ? DS.Ink.p3 : DS.Ink.p1)
                        .strikethrough(task.done, color: DS.Ink.decorative)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: 900, alignment: .leading)
                        .accessibilityAddTraits(.isHeader)
                    metaChips
                }
            }
            .padding(.horizontal, 40)
            .padding(.top, 24)
            .padding(.bottom, 16)
            .frame(maxWidth: .infinity, alignment: .leading)
            // The page's own place for the keyboard cursor, while the page holds the keys.
            .dsCursorRing(pageOwnsKeys, cornerRadius: 10, outset: -4)
            EditorialRule()
        }
    }

    /// Priority, workstream, tag, then where it came from: carried in, snoozed until.
    private var metaChips: some View {
        HStack(spacing: 8) {
            DSPill(section.title, tone: kind == .urgent ? .urgent : .neutral)
            if let topic = task.fields.topic, !topic.isEmpty {
                Text("#\(topic)").dsTag(.mono)
            }
            if let tag = task.shortPrefix {
                Text("#\(tag)").dsTag(.mono)
            }
            if let carried = task.carriedInFrom {
                Label("carried \(shortDay(carried))", systemImage: "calendar")
                    .labelStyle(ChipLabelStyle())
                    .dsTag(.mono)
            }
            if let until = task.snoozedUntil {
                Label("snoozed until \(shortDay(until))", systemImage: "moon.zzz")
                    .labelStyle(ChipLabelStyle())
                    .dsTag(.mono)
            }
        }
    }

    /// "Dec 8".
    private func shortDay(_ date: Date) -> String {
        let formatter = DateFormatter()
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.locale = locale
        formatter.setLocalizedDateFormatFromTemplate("MMMd")
        return formatter.string(from: date)
    }

    // MARK: - The two columns (the prototype's `.dgrid`)

    private var grid: some View {
        Group {
            if sideBeside {
                HStack(alignment: .top, spacing: 36) {
                    mainColumn
                        .frame(maxWidth: 720, alignment: .leading)
                    sideColumn
                        .frame(width: BriefingLayout.railWidth)
                }
            } else {
                VStack(alignment: .leading, spacing: 28) {
                    mainColumn
                    sideColumn
                }
            }
        }
        .padding(.horizontal, 40)
        .padding(.top, 22)
        .padding(.bottom, 28)
        .frame(maxWidth: .infinity, alignment: .topLeading)
        // Only the boolean is kept, read from the page's width, which the columns cannot change.
        .onGeometryChange(for: Bool.self) {
            $0.size.width >= BriefingLayout.minListWidth + BriefingLayout.railWidth
        } action: { sideBeside = $0 }
    }

    private var mainColumn: some View {
        VStack(alignment: .leading, spacing: 20) {
            if !task.body.isEmpty {
                TaskBodyView(rawBody: task.body)
            }
            if !task.details.isEmpty {
                TaskDetailsView(details: task.details)
            }
            contextNoteBox
            comments
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// The prototype's `.notebox`: a card headed "Context note" with the note's path and updated day.
    private var contextNoteBox: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                PageSectionLabel("Context note")
                if let note {
                    Text(notePlace(note))
                        .font(DS.font(.label, .mono))
                        .foregroundStyle(DS.Ink.p3)
                        .lineLimit(1)
                        .truncationMode(.middle)
                        .textSelection(.enabled)
                }
            }
            .padding(.bottom, 10)
            .overlay(alignment: .bottom) { EditorialRule() }
            if note != nil {
                MarkdownBodyView(blocks: noteBlocks)
            } else if noteRead {
                Text("This action item has no context note yet.")
                    .dsFont(.headline, .serif)
                    .foregroundStyle(DS.Ink.p2)
            }
        }
        .editorialCard(padding: 18, cornerRadius: 12)
    }

    /// "action-items/context/XI7391.md · updated December 8, 2026".
    private func notePlace(_ note: TaskContextNote.Note) -> String {
        guard let updated = note.frontmatter.updated else { return note.path }
        return "\(note.path) · updated \(NoteFrontmatter.dayString(updated, calendar: calendar, locale: locale))"
    }

    private var comments: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                PageSectionLabel("Comments")
                Text("saved under the action item in the daily file; the next run reads them")
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
            }
            if !task.comments.isEmpty {
                CommentListView(comments: task.comments, onEdit: editComment, onDelete: deleteComment)
            }
            if CommentRules.canComment(task), dayWritable {
                CommentComposerView(task: task, displayedDate: displayedDate) { text in
                    await runOp(.addComment(subject: task.matchableSubject, shortPrefix: task.shortPrefix,
                                            text: text, author: CommentAuthor.configuredName()))
                }
                .disabled(!writesEnabled)
            }
            if let inlineError {
                Text(inlineError)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .textSelection(.enabled)
            }
        }
    }

    // Typed properties: the same reason as the card's (Xcode 26.3 can't type-check the ternaries inline).
    private var editComment: ((Int, String) async -> Bool)? {
        guard dayWritable, CommentRules.canChangeComments(task, writesEnabled: writesEnabled) else { return nil }
        return { index, newText in
            guard let selector = task.commentSelector(at: index) else { return false }
            return await runOp(.editComment(subject: task.matchableSubject, shortPrefix: task.shortPrefix,
                                            selector: selector, newText: newText))
        }
    }

    private var deleteComment: ((Int) async -> Void)? {
        guard dayWritable, CommentRules.canChangeComments(task, writesEnabled: writesEnabled) else { return nil }
        return { index in
            guard let selector = task.commentSelector(at: index) else { return }
            await runOp(.deleteComment(subject: task.matchableSubject, shortPrefix: task.shortPrefix,
                                       selector: selector))
        }
    }

    // MARK: - Side column (the prototype's `.drail`)

    private var sideColumn: some View {
        let facts = Self.facts(task: task, section: section, note: note, calendar: calendar, locale: locale)
        let links = task.deepLinks.filter { $0.openURL != nil }
        let linked = LinkedNotes.collect(task: task, contextNote: note?.body)
        return VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 10) {
                PageSectionLabel("Details")
                PageFactList(facts: facts)
            }
            if !links.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    PageSectionLabel("References")
                    TaskLinksView(links: task.deepLinks, asRows: true)
                }
            }
            if !linked.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    PageSectionLabel("Linked notes")
                    VStack(alignment: .leading, spacing: 6) {
                        ForEach(linked) { entry in
                            PageLinkRow(title: entry.name, systemImage: "doc.text",
                                        sublabel: entry.place == .actionItem
                                            ? "linked on the action item" : "linked in the context note",
                                        external: false, help: entry.target) {
                                openNote(entry.target)
                            }
                        }
                    }
                }
            }
        }
    }

    // MARK: - Bar (the prototype's `.mf .bar`)

    private var bar: some View {
        VStack(alignment: .leading, spacing: 10) {
            if asking, dayWritable {
                PromptBox(context: agentContext, session: task.fields.session, scoutDirectory: scoutDirectory,
                          isOpen: $asking, leadingInset: 0)
            }
            HStack(spacing: 8) {
                if dayWritable {
                    if task.done {
                        DSPill("Done", tone: .ok)
                    }
                    TaskActionsView(task: task, kind: kind, displayedDate: displayedDate,
                                    scoutDirectory: scoutDirectory, doneShortcut: nil,
                                    onOp: { op in _ = await runOp(op) },
                                    startAgent: { asking = true },
                                    snoozeShown: $snoozeShown)
                } else {
                    Text(Self.readOnlyLine(day: displayedDate, calendar: calendar, locale: locale))
                        .font(DS.font(.body))
                        .foregroundStyle(DS.Ink.p2)
                    Button("Open on today", action: openOnToday)
                        .buttonStyle(.ds(.link, size: .small))
                    Spacer(minLength: 0)
                }
            }
        }
        .padding(.horizontal, 40)
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Paper.sunk)
        .overlay(alignment: .top) { EditorialRule() }
    }

    /// What the agent is told about this action item, as a row's prompt builds it.
    private func agentContext() -> String {
        BoardPrompt.step(task, state: TaskCardView.plainState(task, kind: kind),
                         contextNote: TaskContextNote.load(tag: task.shortPrefix, scoutDirectory: scoutDirectory))
    }
}

/// A section label on a page (the prototype's `h3.mh5`): small, uppercase, spaced.
struct PageSectionLabel: View {
    let title: String

    init(_ title: String) { self.title = title }

    var body: some View {
        // Upper case in the string, not `.textCase`: that would upper-case the spoken label too.
        Text(title.uppercased())
            .font(DS.font(.caption, weight: .semibold))
            .tracking(0.7)
            .foregroundStyle(DS.Ink.p2)
            .lineLimit(1)
            .fixedSize()
            .accessibilityLabel(title)
            .accessibilityAddTraits(.isHeader)
    }
}

/// The prototype's `.facts` in one column: a label over its value per cell, hairlines between. Shared by the
/// Daily Briefing's pages.
struct PageFactList: View {
    let facts: [ActionItemPage.Fact]

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(facts.enumerated()), id: \.offset) { index, fact in
                VStack(alignment: .leading, spacing: 2) {
                    Text(fact.label)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                    Text(fact.value)
                        .font(DS.font(.body, weight: .medium))
                        .foregroundStyle(DS.Ink.p1)
                        .textSelection(.enabled)
                }
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .overlay(alignment: .top) { if index > 0 { EditorialRule() } }
                .accessibilityElement(children: .combine)
            }
        }
        .editorialCard(padding: 0, cornerRadius: 10)
    }
}

/// An icon and a label for a meta chip, close together.
private struct ChipLabelStyle: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 4) {
            configuration.icon.font(DS.font(.micro))
            configuration.title
        }
    }
}
