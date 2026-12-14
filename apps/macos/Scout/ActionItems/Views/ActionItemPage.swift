import AppKit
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
    /// Where `topics.md` and `topic-names.md` name the workstreams.
    let actionItemsDirectory: URL
    let crumbs: [BriefingBreadcrumb.Crumb]
    let pager: BriefingPager.Position?
    /// The shared write path (`ActionItemWrites.submit`), with the page's own follow-up after a Done or a
    /// Reopen. Throws when the write did not land.
    let onOp: @MainActor (WriteOp) async throws -> Void
    let onBack: () -> Void
    let onCrumb: (BriefingBreadcrumb.Crumb.Target) -> Void
    let onPage: (UUID) -> Void
    /// Pushes a note page; every note link on this page goes through it, including its own context note.
    let openNote: (String) -> Void
    /// A cross-ref chip (`#TAG`): its action item's page over this one, or a toast when the shown day has none.
    let openCrossRef: (String) -> Void
    let openOnToday: () -> Void
    /// The display profile's fields, as a row reads them: whether the `/scout-plan` chip shows.
    var fields: ActionItemsDisplay.Fields = .init()
    /// Changes on each reparse of the day file (`ActionItemsDocumentService.revision`): the workstream names
    /// are read again then, as the Workstreams view reads `topics.md` again on each new set of sections.
    var reloadKey: Int = 0
    /// The comment box's and the agent prompt's text while the page is away under another (`PageDrafts`).
    var commentDraft: Binding<String>? = nil
    var promptDraft: Binding<String>? = nil

    /// The context note as read in `.task`, never in `body`, with what is worked out from it there.
    @State private var note: TaskContextNote.Note?
    @State private var noteContent: ContextNoteContent?
    @State private var proseBlocks: [MarkdownBodyBlock] = []
    @State private var timelineBlocks: [[MarkdownBodyBlock]] = []
    @State private var carriedExpanded = false
    @State private var linked: [LinkedNotes.Entry] = []
    /// Whether the read has run, so the page doesn't say "no context note yet" before it looked.
    @State private var noteRead = false
    @Environment(\.askFieldFocused) private var askFieldFocused
    @Environment(\.actionItemDayFile) private var dayFile
    /// The workstream's name from `topics.md` (or the user's from `topic-names.md`), read in `.task`.
    @State private var workstreamName: String?
    @State private var snoozeShown = false
    /// The comment box holds text, as the composer reports it (`CommentDraftPendingKey`). Only a mounted box
    /// reports, so it is true only for a box that was there on a day that took writes: when the day turns
    /// read only, that box stays (disabled) while it holds the draft, decided in the same pass that turns the
    /// day, so the box is never dropped and made again with its text lost.
    @State private var draftPending = false
    /// The "Start an agent session" prompt is open.
    @State private var asking = false
    @State private var editorFocused = false
    /// A Done, Snooze or Reopen that did not land, shown at the bar it was pressed in.
    @State private var barError: String?
    /// A comment write that did not land, shown under the comments.
    @State private var commentError: String?
    /// A Done, Snooze or Reopen the page sent has not landed yet (`runOp`).
    @State private var writing = false
    @FocusState private var pageFocused: Bool
    /// Tab brought the keys to the page: only then does its header show the ring (`BriefingPageRing`).
    @State private var keysByTab = false
    /// Off while the engine check fails; the page's day decides the rest (`dayWritable`).
    @Environment(\.actionItemsWritesEnabled) private var writesEnabled
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale

    /// Who sets the page's own note and cross-ref actions (`StableAction`), over the window's.
    private static let actionOwner = "action item page"

    // MARK: - What the page says

    /// Priority (the section title), Workstream (its name from `topics.md`, else its tag, "#BBBB", when set),
    /// Due (when the body has a readable date), Tag ("#XI7391"), then Note created / Note updated
    /// (when the frontmatter has them).
    static func facts(task: ActionTask, section: ActionSection, note: TaskContextNote.Note?,
                      workstreamName: String? = nil, day: Date? = nil, calendar: Calendar, locale: Locale) -> [Fact] {
        var facts = [Fact(label: "Priority", value: section.title)]
        if let space = note?.frontmatter.space {
            facts.append(Fact(label: "Space", value: MeetingsCatalog.spaceLabel(space)))
        }
        if let topic = task.fields.topic, !topic.isEmpty {
            facts.append(Fact(label: "Workstream", value: workstreamName ?? "#\(topic)"))
        }
        if let day, let due = DueDate.parse(task.body, near: day, calendar: calendar) {
            facts.append(Fact(label: "Due", value: DueDate.label(due: due, day: day, calendar: calendar, locale: locale).text))
        }
        if let tag = task.shortPrefix { facts.append(Fact(label: "Tag", value: "#\(tag)")) }
        if let created = note?.frontmatter.created {
            facts.append(Fact(label: "Note created", value: PageDates.long(created, calendar: calendar, locale: locale)))
        }
        if let updated = note?.frontmatter.updated {
            facts.append(Fact(label: "Note updated", value: PageDates.long(updated, calendar: calendar, locale: locale)))
        }
        return facts
    }

    /// The name `topics` gives the workstream `tag`, when one does.
    static func workstreamName(_ tag: String?, in topics: [TopicMeta]) -> String? {
        guard let tag, !tag.isEmpty else { return nil }
        let name = topics.first { $0.tag.uppercased() == tag.uppercased() }?.displayTitle
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return name?.isEmpty == false ? name : nil
    }

    /// "Read only: this is Tuesday, December 8."
    static func readOnlyLine(day: Date, calendar: Calendar, locale: Locale) -> String {
        "Read only: this is \(PageDates.template("EEEEMMMMd", day, calendar: calendar, locale: locale))."
    }

    /// The header's status chip, from the shared rule (`TaskStatusLabels.trailingStatus`, with the profile's
    /// `fields`): `.plan("10:00-10:45 · 45m")` for an open action item with a plan, `.done("Done · 1h")` for a
    /// done one with its time logged. A plain `.done("Done")` becomes `.none`: the bar's stamp says that
    /// already. `.snoozed` is passed on; the page draws its own "snoozed until" chip for it.
    static func statusChip(_ task: ActionTask, fields: ActionItemsDisplay.Fields,
                           today: Date) -> TaskStatusLabels.TrailingStatus {
        let status = TaskStatusLabels.trailingStatus(task, fields: fields, today: today)
        if case .done(let label) = status, label == "Done" { return .none }
        return status
    }

    /// Whether the comment box shows: on a day that takes writes, and on one that turned read only while
    /// the page was open with a draft in the box (it stays, disabled). Never on a day that opened read only.
    static func showsComposer(dayWritable: Bool, keepsDraft: Bool) -> Bool {
        dayWritable || keepsDraft
    }

    /// The shown day takes writes (`DayWriteRule`); an earlier day is read only.
    private var dayWritable: Bool { DayWriteRule.allowsWrites(displayed: displayedDate, today: today) }
    private var writable: Bool { dayWritable && writesEnabled }
    private var kind: ActionSection.Kind { task.snoozedFromKind ?? section.kind }

    /// The page holds the keys itself: not the comment box, the agent prompt or the Snooze popover.
    private var pageOwnsKeys: Bool { pageFocused && !editorFocused && !snoozeShown && !asking }

    // MARK: - Body

    var body: some View {
        BriefingPageFrame(crumbs: crumbs, pager: pager, onBack: onBack, onCrumb: onCrumb, onPage: onPage,
                          scrollsContent: false) {
            header
        } content: {
            BriefingPageColumns { mainColumn } side: { sideColumn }
        } bar: {
            bar
        }
        .preference(key: AskContextPreference.self,
                    value: .actionItem(task: task, dayFile: dayFile))
        .dsFocusContainer($pageFocused, showsCursor: pageOwnsKeys)
        .briefingPageTracksTab(pageFocused, byTab: $keysByTab)
        .onKeyPress(phases: .down) { press in
            guard let action = ActionItemPageKeys.action(for: press.key, modifiers: press.modifiers,
                                                         done: task.done, writable: writable,
                                                         ownsKeys: pageOwnsKeys) else { return .ignored }
            perform(action)
            return .handled
        }
        .onPreferenceChange(CommentEditorFocusedKey.self) { focused in
            // A comment sent or cancelled, the box let go with Esc, or the prompt closed, takes its field away:
            // the page has the keys again.
            if editorFocused, !focused, !askFieldFocused { pageFocused = true }
            editorFocused = focused
        }
        .onChange(of: asking) { _, open in if !open, !askFieldFocused { pageFocused = true } }
        .onChange(of: snoozeShown) { _, open in if !open, !askFieldFocused { pageFocused = true } }
        // The day turned read only (midnight, or the page shows an earlier day now): the Snooze popover goes,
        // and the keys come back to the page. A comment draft stays, in its disabled box; the agent prompt,
        // which writes no file, stays open.
        .onPreferenceChange(CommentDraftPendingKey.self) { draftPending = $0 }
        .onChange(of: dayWritable) { _, writable in
            guard !writable else { return }
            snoozeShown = false
        }
        .pageTakesKeysBackOnClick { BriefingPageKeys.reclaim($pageFocused) }
        // A turn later: until then the page's focus sink isn't in its window, and the focus would be dropped.
        .onAppear {
            // A prompt left half typed when a note opened over the page is open again on Back.
            if promptDraft?.wrappedValue.isEmpty == false { asking = true }
            DispatchQueue.main.async { pageFocused = true }
        }
        // Read again on each reparse too: a run that rewrites the day file rewrites the context note with it.
        .task(id: NoteKey(tag: task.shortPrefix, reload: reloadKey, near: displayedDate, calendar: calendar)) {
            // Off the main actor, as the topics file: the file read and its parse.
            let (tag, directory, parseCalendar, near) = (task.shortPrefix, scoutDirectory, calendar, displayedDate)
            let work = Task.detached(priority: .userInitiated) {
                () -> (TaskContextNote.Note?, ContextNoteContent?, [MarkdownBodyBlock], [[MarkdownBodyBlock]]) in
                let read = TaskContextNote.read(tag: tag, scoutDirectory: directory, timeZone: parseCalendar.timeZone)
                guard !Task.isCancelled, let read else { return (nil, nil, [], []) }
                let content = ContextNoteContent.parse(read.body, near: near, calendar: parseCalendar)
                return (read, content, MarkdownBodyBlock.blocks(from: content.prose),
                        content.timeline.map { MarkdownBodyBlock.blocks(from: $0.text) })
            }
            // Cancel the detached read when this page's load is cancelled or replaced.
            let (read, content, prose, history) = await withTaskCancellationHandler {
                await work.value
            } onCancel: { work.cancel() }
            guard !Task.isCancelled else { return }
            if note?.path != read?.path { carriedExpanded = false }
            note = read
            noteContent = content
            proseBlocks = prose
            timelineBlocks = history
            noteRead = true
        }
        // The action item's own links follow each reparse; the note's, each read.
        .task(id: LinkedKey(task: task, note: note?.body)) {
            linked = LinkedNotes.collect(task: task, contextNote: note?.body)
        }
        .task(id: WorkstreamKey(topic: task.fields.topic, reload: reloadKey)) {
            let topics = await TopicsFileLoader.loadInBackground(from: actionItemsDirectory)
            guard !Task.isCancelled else { return }
            workstreamName = Self.workstreamName(task.fields.topic, in: topics)
        }
        // One way to open a note from the Daily Briefing: on the stack. A note reference and a wikilink in
        // the action item's text open here exactly like a linked note, and a cross-ref opens its page.
        .environment(\.openKBNote, StableAction(owner: Self.actionOwner) { openNote($0) })
        .environment(\.openCrossRef, StableAction(owner: Self.actionOwner) { openCrossRef($0) })
    }

    private struct NoteKey: Equatable {
        let tag: String?
        let reload: Int
        let near: Date
        let calendar: Calendar
    }

    private struct WorkstreamKey: Equatable {
        let topic: String?
        let reload: Int
    }

    /// What `LinkedNotes.collect` reads: the action item's text and links, and the note's body.
    private struct LinkedKey: Equatable {
        let subject: String
        let body: String
        let links: [TaskDeepLink]
        let note: String?

        init(task: ActionTask, note: String?) {
            subject = task.subject
            body = task.body
            links = task.deepLinks
            self.note = note
        }
    }

    private func perform(_ action: ActionItemPageKeys.Action) {
        // D, S and R wait for a write the page sent to land: a second D is not a second Done.
        if writing, action != .back { return }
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

    /// A key's write. `writing` is set now, in the key's own turn, so a second key in the same turn waits too.
    private func run(_ op: WriteOp) {
        writing = true
        Task { await runOp(op, claimed: true) }
    }

    /// Sends `op` and keeps a failure on the page: a comment's under the comments, any other at the bar.
    /// Returns whether it landed, so the composer keeps its text when it did not.
    ///
    /// Done, Snooze and Reopen go one at a time, however they were asked for (a key, the bar, the Snooze
    /// popover): one asked for while another is in flight is dropped. `claimed`: `run` already set `writing`.
    @discardableResult
    private func runOp(_ op: WriteOp, claimed: Bool = false) async -> Bool {
        let isComment: Bool = {
            switch op {
            case .addComment, .editComment, .deleteComment: return true
            default: return false
            }
        }()
        if !isComment {
            if writing, !claimed { return false }
            writing = true
        }
        defer { if !isComment { writing = false } }
        let failure: String?
        do {
            try await onOp(op)
            failure = nil
        } catch let err as ActionItemsWriterError {
            let problem = WriteProblem.from(err, action: "save that change")
            failure = "\(problem.title). \(problem.message)"
        } catch {
            failure = error.localizedDescription
        }
        if isComment { commentError = failure } else { barError = failure }
        return failure == nil
    }

    // MARK: - Header (the prototype's `.mh`)

    private var header: some View {
        BriefingPageHeader(dot: DS.priorityColor(kind), ringed: pageOwnsKeys && keysByTab) {
            InlineMarkdownText(task.subject)
                .foregroundStyle(task.done ? DS.Ink.p3 : DS.Ink.p1)
                .strikethrough(task.done, color: DS.Ink.decorative)
        } meta: {
            metaChips
        }
    }

    /// Priority, workstream, tag, the `/scout-plan` chip, then where it came from: carried in, snoozed until.
    private var metaChips: some View {
        // The prototype's `.mh .tags` wrap: a long workstream name or plan never pushes chips off the page.
        FlowLayout(spacing: 8, lineSpacing: 4) {
            if let space = note?.frontmatter.space { SpaceChip(space: space) }
            DSPill(section.title, tone: kind == .urgent ? .urgent : .neutral)
            if let topic = task.fields.topic, !topic.isEmpty {
                workstreamChip(topic)
            }
            if let tag = task.shortPrefix {
                Text("#\(tag)").dsTag(.mono)
            }
            switch Self.statusChip(task, fields: fields, today: today) {
            case .done(let label):
                DSPill(label, tone: .ok)
            case .plan(let label):
                Label(label, systemImage: "clock")
                    .labelStyle(ChipLabelStyle())
                    .dsTag(.mono)
                    .help(TaskStatusLabels.planChipHelp(task.plan))
            case .snoozed, .none:
                EmptyView()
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

    /// The prototype's workstream tag: its name in the sans voice with the workstream mark, apart from the
    /// action item's own mono `#TAG`. Without a name, the tag as the day file writes it.
    @ViewBuilder
    private func workstreamChip(_ topic: String) -> some View {
        if let workstreamName {
            Label(workstreamName, systemImage: "square.stack.3d.up")
                .labelStyle(ChipLabelStyle())
                .dsTag()
                .help("Workstream #\(topic)")
                .accessibilityLabel("Workstream \(workstreamName)")
        } else {
            Text("#\(topic)").dsTag(.mono)
        }
    }

    /// "Dec 8".
    private func shortDay(_ date: Date) -> String {
        PageDates.template("MMMd", date, calendar: calendar, locale: locale)
    }

    // MARK: - Main column (the prototype's `.dcol`)

    private var mainColumn: some View {
        VStack(alignment: .leading, spacing: BriefingPageColumns<EmptyView, EmptyView>.mainSpacing) {
            let summary = ActionItemSummary.parse(task.body)
            if !summary.lede.isEmpty {
                InlineMarkdownText(summary.lede)
                    .dsReading(TaskBodyView.lede, lineHeight: TaskBodyView.ledeLineHeight)
                    .foregroundStyle(DS.Ink.p1)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let content = noteContent, !content.keyFacts.isEmpty {
                keyFactsGrid(content.keyFacts)
            }
            if !task.details.isEmpty {
                TaskDetailsView(details: task.details)
            }
            contextNoteBox
            comments
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Whether `target` links this action item's own context note (`action-items/context/<TAG>`).
    static func isOwnContextNote(_ target: String, tag: String?) -> Bool {
        guard let tag, let linked = BriefingLinkRoute.contextNoteTag(target) else { return false }
        return linked.caseInsensitiveCompare(tag) == .orderedSame
    }

    /// The prototype's `.notebox`: a card headed "Context note" with the note's path and updated day.
    private var contextNoteBox: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                PageSectionLabel("Context note")
                if let note {
                    // The path gives way in its middle; "updated <date>" always shows whole.
                    HStack(alignment: .firstTextBaseline, spacing: 0) {
                        Button { openNote(note.path) } label: {
                            Text(note.path)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                        .buttonStyle(.ds(.link, size: .small))
                        if let updated = note.frontmatter.updated {
                            Text(" · updated \(PageDates.long(updated, calendar: calendar, locale: locale))")
                                .lineLimit(1)
                                .fixedSize()
                                .layoutPriority(1)
                        }
                    }
                    .font(DS.font(.caption, .mono))
                    .foregroundStyle(DS.Ink.p3)
                    .textSelection(.enabled)
                }
            }
            .padding(.bottom, 10)
            .overlay(alignment: .bottom) { EditorialRule() }
            if note != nil {
                if let content = noteContent {
                    if !content.timeline.isEmpty { contextTimeline(content) }
                    if !proseBlocks.isEmpty {
                        MarkdownBodyView(blocks: proseBlocks, reading: .page)
                    }
                    if !content.carried.isEmpty {
                        carriedDetail(content.carried)
                    }
                }
            } else if noteRead {
                Text("This action item has no context note yet.")
                    .dsFont(.headline, .serif)
                    .foregroundStyle(DS.Ink.p2)
            }
        }
        // The prototype's `.notebox { padding: 16px 18px }`.
        .padding(.horizontal, 2)
        .editorialCard(padding: 16, cornerRadius: 12)
    }

    /// The main column's prototype `.facts`, separate from the rail's one-column Details.
    private func keyFactsGrid(_ facts: [ContextNoteContent.KeyFact]) -> some View {
        VStack(spacing: 1) {
            ForEach(Array(stride(from: 0, to: facts.count, by: 3)), id: \.self) { start in
                HStack(alignment: .top, spacing: 1) {
                    ForEach(0..<3, id: \.self) { column in
                        VStack(alignment: .leading, spacing: 2) {
                            if start + column < facts.count {
                                let fact = facts[start + column]
                                Text(fact.label)
                                    .font(DS.font(.caption2))
                                    .foregroundStyle(DS.Ink.p3)
                                InlineMarkdownText(fact.value)
                                    .font(DS.font(.label, weight: .medium))
                                    .foregroundStyle(DS.Ink.p1)
                                    .textSelection(.enabled)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        .padding(.vertical, 10)
                        .padding(.horizontal, 14)
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                        .background(DS.Paper.raised)
                    }
                }
                .fixedSize(horizontal: false, vertical: true)
            }
        }
        .background(DS.Rule.soft)
        .clipShape(RoundedRectangle(cornerRadius: 10))
        .overlay { RoundedRectangle(cornerRadius: 10).stroke(DS.Rule.soft, lineWidth: 1) }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Key facts")
        .accessibilityIdentifier("context-key-facts")
    }

    private static let timelineReading = MarkdownBodyView.Reading(
        text: .body, lineHeight: 1.55, fullInk: true, heading: .headline, itemSpacing: 6)

    struct TimelineMarker: View {
        let isLatest: Bool

        var fill: Color { isLatest ? DS.Accent.fill : DS.Paper.raised }
        var stroke: Color { isLatest ? DS.Accent.fill : DS.Rule.hard }

        var body: some View {
            Circle()
                .fill(fill)
                .overlay { Circle().stroke(stroke, lineWidth: 2) }
                .frame(width: 12, height: 12)
                .padding(.top, 5)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(isLatest ? "Newest timeline entry" : "Earlier timeline entry")
        }
    }

    /// `.tl` and `.te`: one rule, metadata above paragraphs, all entries retained.
    private func contextTimeline(_ content: ContextNoteContent) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(content.timeline.enumerated()), id: \.element.sourceOrder) { index, entry in
                HStack(alignment: .top, spacing: 14) {
                    TimelineMarker(isLatest: index == 0)
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(timelineWhen(entry))
                                .font(DS.font(.caption2, .mono, weight: .medium))
                                .foregroundStyle(DS.Ink.p2)
                                .accessibilityIdentifier("timeline-when-\(entry.sourceOrder)")
                            if let run = entry.run {
                                Text(run)
                                    .font(DS.font(.micro, weight: .medium))
                                    .foregroundStyle(DS.Ink.p2)
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(DS.Paper.sunk, in: RoundedRectangle(cornerRadius: 4))
                                    .accessibilityIdentifier("timeline-kind-\(entry.sourceOrder)")
                            }
                        }
                        if index < timelineBlocks.count {
                            MarkdownBodyView(blocks: timelineBlocks[index], reading: Self.timelineReading)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.bottom, 16)
            }
        }
        .background {
            Rectangle().fill(DS.Rule.soft).frame(width: 2)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.leading, 5)
                .accessibilityHidden(true)
        }
    }

    private func timelineWhen(_ entry: ContextNoteContent.Entry) -> String {
        let day = PageDates.template("dMMM", entry.date, calendar: calendar, locale: locale)
        return entry.time.map { "\(day) \($0)" } ?? day
    }

    private func carriedDetail(_ passages: [String]) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Button { carriedExpanded.toggle() } label: {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: carriedExpanded ? "chevron.down" : "chevron.right")
                        .font(DS.font(.caption2, weight: .medium))
                        .foregroundStyle(DS.Ink.p3)
                        .accessibilityHidden(true)
                    Text("Carried detail (\(passages.count) older entries moved from the daily file)")
                        .font(DS.font(.body))
                        .foregroundStyle(DS.Ink.p2)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(.vertical, 10)
                .padding(.horizontal, 14)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit)
            .accessibilityValue(carriedExpanded ? "Expanded" : "Collapsed")
            if carriedExpanded {
                VStack(alignment: .leading, spacing: 10) {
                    ForEach(Array(passages.enumerated()), id: \.offset) { _, passage in
                        InlineMarkdownText(passage)
                            .dsFont(.body, .serif)
                            .foregroundStyle(DS.Ink.p2)
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .padding(.horizontal, 16)
                .padding(.bottom, 14)
            }
        }
        .background(DS.Paper.base, in: RoundedRectangle(cornerRadius: 10))
        .overlay { RoundedRectangle(cornerRadius: 10).stroke(DS.Rule.soft, lineWidth: 1) }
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
            // Open from the start, as the prototype's box is, on a day that takes writes. On a day that turned
            // read only it stays, disabled, only when it holds a draft, so nothing typed before midnight is lost.
            if CommentRules.canComment(task), Self.showsComposer(dayWritable: dayWritable, keepsDraft: draftPending) {
                CommentComposerView(task: task, displayedDate: displayedDate, draft: commentDraft) { text in
                    await runOp(.addComment(subject: task.matchableSubject, shortPrefix: task.shortPrefix,
                                            text: text, author: CommentAuthor.configuredName()))
                }
                .disabled(!writable)
            }
            if let commentError {
                Text(commentError)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .textSelection(.enabled)
            }
        }
    }

    // Typed properties: Xcode 26.3 (CI) can't type-check the `cond ? nil : { … }` ternaries inline.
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
        let facts = Self.facts(task: task, section: section, note: note, workstreamName: workstreamName,
                               day: displayedDate, calendar: calendar, locale: locale)
        return VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 10) {
                PageSectionLabel("Details")
                PageFactList(facts: facts)
            }
            if !task.deepLinks.isEmpty {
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
                                        opens: .inApp, help: entry.target) {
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
            if asking {
                PromptBox(context: agentContext, session: task.fields.session, scoutDirectory: scoutDirectory,
                          isOpen: $asking, leadingInset: 0, savedDraft: promptDraft)
            }
            if let barError {
                Text(barError)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Status.err)
                    .textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack(spacing: 8) {
                if !dayWritable {
                    // The prototype's `.pastnote`, then only what does not write: the agent and Copy.
                    Text(Self.readOnlyLine(day: displayedDate, calendar: calendar, locale: locale))
                        .font(DS.font(.body))
                        .foregroundStyle(DS.Ink.p2)
                    Button("Open on today", action: openOnToday)
                        .buttonStyle(.ds(.link, size: .small))
                } else if task.done {
                    // The row's rotated stamp, as the prototype's bar draws a done action item.
                    RowStamp(done: true, inline: true)
                        .padding(.trailing, 6)
                }
                TaskActionsView(task: task, kind: kind, displayedDate: displayedDate,
                                scoutDirectory: scoutDirectory,
                                onOp: { op in _ = await runOp(op) },
                                // Off while a write is in flight: a click then would be dropped (`runOp`).
                                busy: writing,
                                // It writes no file: offered on an earlier day too, as on the row.
                                startAgent: { asking = true },
                                snoozeShown: $snoozeShown,
                                writeControls: dayWritable)
            }
        }
        .padding(.horizontal, 40)
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Paper.sunk)
        .overlay(alignment: .top) { EditorialRule() }
    }

    /// What the agent is told about this action item, as a row's prompt builds it.
    private func agentContext() async -> String {
        await TaskActionsView.agentContext(task, kind: kind, scoutDirectory: scoutDirectory, dayFile: dayFile)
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
