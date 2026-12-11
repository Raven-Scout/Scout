import AppKit
import SwiftUI

/// A meeting file on the Daily Briefing's page stack (the prototype's `openMeeting`): a header with the meeting's
/// title, space and day; a main column with the file's path, its Prep parts in one box, its Notes and its
/// Synthesis; a side column with Details and the way to the Knowledge Base.
///
/// A double-click on a Prep part opens it in a text box (`PrepPartView`), and the Notes are typed into their
/// area; both save as they are typed, through the page's `MeetingFileEditor`. The file line says how the save
/// stands, a run's write under unsaved text shows the Knowledge Base's banner, and each save can be undone.
///
/// The file is found off the main actor (`MeetingsCatalog.resolve`); a found file is read through a
/// `MeetingFileEditor`, which the page asks to check the disk whenever the Knowledge Base's watcher scans and the
/// app comes back to the front. A page opened before its file exists looks again on the same signals, and once
/// the file is there it moves its route onto the file's path (`onFound`), keeping its page and its drafts.
///
/// The title and time come from the file, the Status from the day's rail row whose Prep link opens this file;
/// the route's own copies (what the first opener had) are used only when neither has them.
struct MeetingPage: View {
    let ref: MeetingRef
    /// The page's id on the stack (`BriefingStack.pageIDs`): its editor is kept under it in `editors`, outside
    /// this view, so a page pushed over this one and gone back from finds the same editor.
    let pageID: Int
    let editors: MeetingEditors
    let scoutDirectory: URL
    /// "yyyy-MM-dd": the header says "Today" for a meeting of this day.
    let today: String
    let crumbs: [BriefingBreadcrumb.Crumb]
    /// The displayed day's meeting rows, for the Status.
    let railRows: [MeetingRow]
    let onBack: () -> Void
    let onCrumb: (BriefingBreadcrumb.Crumb.Target) -> Void
    /// Opens a link over this page, through `BriefingLinkRoute`.
    let openNote: (String) -> Void
    /// Opens the file on the Knowledge Base page, by its vault-relative path.
    let openInKnowledgeBase: (String) -> Void
    /// The file was found under a route opened before it existed: its vault-relative path.
    let onFound: (String) -> Void

    @EnvironmentObject private var writerBox: KnowledgeBaseWriterBox
    @EnvironmentObject private var knowledgeBase: KnowledgeBaseService
    @EnvironmentObject private var vaultUndo: VaultUndoController
    @Environment(\.undoManager) private var undoManager
    @Environment(\.meetingPageSeams) private var seams
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale

    @State private var lookup: Lookup = .resolving
    /// Bumped to look for a file that was not there.
    @State private var lookupRun = 0
    @State private var shown: Shown?
    @State private var rowStatus: String?
    @State private var askingReload = false
    @FocusState private var pageFocused: Bool
    @State private var keysByTab = false
    /// The open box's text (a part's or the Notes'), as the editor last took it: never anything it did not.
    @State private var boxText = ""
    /// A text area holds the keys: Esc is its, not the page's.
    @State private var textFocused = false
    /// Something was saved, or waits to be, since the page was drawn: the file line says "Saved" after it.
    @State private var editedHere = false
    /// Why a change typed into the open box was not taken, kept while the box stays open on its last text.
    @State private var heldNotice: String?
    @State private var seamUsed = false

    private enum Lookup: Equatable {
        case resolving
        case missing
        case found(path: String, lastMeeting: String?)
    }

    private struct LookupKey: Equatable {
        let target: String
        let run: Int
    }

    private struct RowKey: Equatable {
        let rows: [MeetingRow]
        let path: String?
    }

    // MARK: - What the page shows (pure)

    /// Time, Attendees, Space, Last meeting, Status, in that order; a fact with no value is left out.
    nonisolated static func facts(file: MeetingFile, ref: MeetingRef, status: String?, space: String?,
                                  lastMeeting: String?, dayLabel: (String) -> String) -> [ActionItemPage.Fact] {
        var facts: [ActionItemPage.Fact] = []
        func add(_ label: String, _ value: String?) {
            guard let value = value?.trimmingCharacters(in: .whitespaces), !value.isEmpty else { return }
            facts.append(.init(label: label, value: value))
        }
        add("Time", file.time ?? ref.time)
        add("Attendees", file.attendees)
        add("Space", space.map(MeetingsCatalog.spaceLabel))
        add("Last meeting", lastMeeting.map(dayLabel))
        add("Status", status)
        return facts
    }

    /// The header's tags: "Today 09:30" or "Mon, Dec 7 09:30" (the time from the file, else the ref's), then the
    /// Status when there is one.
    nonisolated static func headerTags(file: MeetingFile, ref: MeetingRef, status: String?, today: String,
                           dayLabel: (String) -> String) -> [String] {
        let day = ref.date.map { $0 == today ? "Today" : dayLabel($0) }
        let when = [day, file.time ?? ref.time].compactMap { $0 }.joined(separator: " ")
        return [when, status ?? ""].filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
    }

    /// The title: the file's `# ` title, else the ref's name.
    nonisolated static func title(file: MeetingFile, ref: MeetingRef) -> String { file.title ?? ref.name }

    /// "No meeting file matches platform-standup/2026-12-08."
    nonisolated static func missingLine(_ ref: MeetingRef) -> String { "No meeting file matches \(ref.target)." }

    /// The space of `knowledge-base/<space>/meetings/...`; nil for any other path.
    nonisolated static func space(of path: String) -> String? {
        let parts = path.split(separator: "/")
        guard parts.count > 2, parts[0] == "knowledge-base" else { return nil }
        return String(parts[1])
    }

    /// The Status cell of the first of `rows` whose Prep link opens the file at `path` (`resolve`:
    /// `MeetingsCatalog.resolve`, a few file checks per row).
    nonisolated static func rowStatus(rows: [MeetingRow], path: String, resolve: (String) -> String?) -> String? {
        rows.first { row in
            row.prepNote.flatMap(resolve).map { $0.caseInsensitiveCompare(path) == .orderedSame } ?? false
        }?.status
    }

    /// The row's Status when it says something, else the ref's.
    nonisolated static func status(row: String?, ref: MeetingRef) -> String? {
        if let row, !row.trimmingCharacters(in: .whitespaces).isEmpty { return row }
        return ref.status
    }

    /// The heading's accessibility identifier for `target`: which file the page shows, for tests.
    nonisolated static func headingIdentifier(_ target: String) -> String { "meeting-page " + target }

    /// A body as the page draws it: Markdown, and each line that is a whole HTML comment as a quiet hint (the
    /// prototype's `.ph`), so nothing in the file is hidden.
    enum Piece {
        case blocks([MarkdownBodyBlock])
        case hint(String)
    }

    nonisolated static func pieces(_ body: String) -> [Piece] {
        var pieces: [Piece] = []
        var run: [String] = []
        func flush() {
            let text = run.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            if !text.isEmpty { pieces.append(.blocks(MarkdownBodyBlock.blocks(from: text))) }
            run = []
        }
        for line in body.components(separatedBy: "\n") {
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("<!--"), trimmed.hasSuffix("-->"), trimmed.count >= 7 {
                flush()
                let inner = trimmed.dropFirst(4).dropLast(3).trimmingCharacters(in: .whitespaces)
                if !inner.isEmpty { pieces.append(.hint(inner)) }
            } else {
                run.append(line)
            }
        }
        flush()
        return pieces
    }

    /// The Prep part's text box, for tests.
    nonisolated static let partEditorID = "meeting-part-editor"
    /// The Notes area, for tests.
    nonisolated static let notesEditorID = "meeting-notes-editor"

    /// The file line's save status: "Saving…" while pending or saving, "Saved" once saved after an edit on this
    /// page, "" before any edit; "Changed on disk" and the failure message as they are.
    nonisolated static func statusLine(_ status: MeetingFileEditor.Status, editedHere: Bool) -> String {
        switch status {
        case .pending, .saving: return "Saving\u{2026}"
        case .saved: return editedHere ? "Saved" : ""
        case .changedOnDisk: return "Changed on disk"
        case .failed(let message): return message
        case .loading, .missing: return ""
        }
    }

    /// Under the Notes area: "Saved as you type. No button needed." while the notes are empty, else the status.
    nonisolated static func notesLine(_ status: MeetingFileEditor.Status, notesEmpty: Bool, editedHere: Bool) -> String {
        notesEmpty ? "Saved as you type. No button needed." : statusLine(status, editedHere: editedHere)
    }

    /// The file's parts made ready to draw, once per parse rather than on every body pass.
    private struct Shown {
        struct Part: Identifiable {
            /// The heading and how many parts above have the same one: stable when typing moves the lines.
            let id: String
            /// Where the part is in `file.prep` (or `file.others`).
            let index: Int
            let heading: String?
            let pieces: [Piece]
        }

        let source: MeetingFile
        let prep: [Part]
        let others: [Part]
        let synthesis: [Piece]

        init(_ file: MeetingFile) {
            source = file
            prep = Self.parts(file.prep)
            others = Self.parts(file.others)
            synthesis = MeetingPage.pieces(file.synthesis)
        }

        private static func parts(_ parts: [MeetingFile.PrepPart]) -> [Part] {
            var seen: [String: Int] = [:]
            return parts.enumerated().map { index, part in
                let heading = part.heading ?? ""
                let nth = seen[heading, default: 0]
                seen[heading] = nth + 1
                return Part(id: "\(heading)\u{0}\(nth)", index: index, heading: part.heading,
                            pieces: MeetingPage.pieces(part.body))
            }
        }
    }

    // MARK: - Body

    var body: some View {
        keys(BriefingPageFrame(crumbs: crumbs, pager: nil, onBack: back, onCrumb: onCrumb, onPage: { _ in },
                               scrollsContent: false) {
            header
        } content: {
            content
        } bar: {
            EmptyView()
        })
        .onAppear { knowledgeBase.load() }
        // Drawn again on Back, or gone for good: an open box is closed (its text saved) rather than left open
        // under a page that would draw it from a stale copy.
        .onDisappear { closeAndSave() }
        .task(id: LookupKey(target: ref.target, run: lookupRun)) { await look() }
        .task(id: RowKey(rows: railRows, path: foundPath)) {
            guard let path = foundPath else { rowStatus = nil; return }
            let (rows, directory) = (railRows, scoutDirectory)
            let status = await Self.offMain {
                Self.rowStatus(rows: rows, path: path) { MeetingsCatalog.resolve($0, scoutDirectory: directory) }
            }
            guard !Task.isCancelled else { return }
            rowStatus = status
        }
        .onChange(of: editor?.file, initial: true) { _, file in
            shown = file.map { Shown($0) }
        }
        .onChange(of: editor?.status, initial: true) { _, status in statusChanged(status) }
        // The Knowledge Base's watcher scanned (a run, another editor), or the app is in front again.
        .onChange(of: knowledgeBase.indexGeneration) { _, _ in diskMayHaveChanged() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            diskMayHaveChanged()
        }
        .alert("Discard your edits to \(title)?", isPresented: $askingReload) {
            ForEach(KBEditorView.ReloadChoice.allCases, id: \.self) { choice in
                Button(choice.title, role: choice.role) {
                    if choice == .discardAndReload, let editor { Task { await editor.resolve(.reload) } }
                }
            }
        } message: {
            Text("Reloading shows the file as it is on disk and throws away the changes you haven't saved.")
        }
        // A link in the file opens on the stack here, never on the Knowledge Base page.
        .environment(\.openKBNote, StableAction(owner: "meeting page") { openNote($0) })
    }

    /// The page's keys: a focus container whose header rings only when Tab brought the keys, Esc as Back while
    /// the page itself holds them and no text area does (`MeetingPageKeys`), the keys back on a click that
    /// leaves them idle (a click into a text area keeps them there), and the keys taken a turn after the page
    /// appears.
    private func keys(_ page: some View) -> some View {
        page
            .dsFocusContainer($pageFocused, showsCursor: pageFocused)
            .briefingPageTracksTab(pageFocused, byTab: $keysByTab)
            .onKeyPress(phases: .down) { press in
                guard pageFocused,
                      MeetingPageKeys.action(for: press.key, modifiers: press.modifiers, editing: textFocused) == .back
                else { return .ignored }
                back()
                return .handled
            }
            .pageTakesKeysBackOnClick { BriefingPageKeys.reclaim($pageFocused) }
            .onAppear { DispatchQueue.main.async { if !textFocused { pageFocused = true } } }
    }

    /// The page's editor, kept outside the page (`MeetingEditors`).
    private var editor: MeetingFileEditor? { editors.editor(for: pageID) }

    /// What the page shows: the lookup, or, while a page drawn again on Back looks again, the file its kept
    /// editor has open, so it does not blink through "Finding the meeting file".
    private var shownLookup: Lookup {
        if lookup == .resolving, ref.isResolved, editor != nil { return .found(path: ref.target, lastMeeting: nil) }
        return lookup
    }

    private var foundPath: String? {
        if case .found(let path, _) = shownLookup { return path } else { return nil }
    }

    private var title: String {
        guard let shown else { return ref.name }
        return Self.title(file: shown.source, ref: ref)
    }

    private var status: String? { Self.status(row: rowStatus, ref: ref) }

    private func dayLabel(_ day: String) -> String {
        BriefingBreadcrumb.meetingDay(day, calendar: calendar, locale: locale)
    }

    /// `work` on a detached task, cancelled with the calling one.
    private nonisolated static func offMain<T: Sendable>(_ work: @escaping @Sendable () -> T) async -> T {
        let task = Task.detached(priority: .userInitiated, operation: work)
        return await withTaskCancellationHandler { await task.value } onCancel: { task.cancel() }
    }

    // MARK: - Finding the file

    private func look() async {
        let (target, directory) = (ref.target, scoutDirectory)
        let found = await Self.offMain { () -> Lookup in
            guard let path = MeetingsCatalog.resolve(target, scoutDirectory: directory) else { return .missing }
            return .found(path: path, lastMeeting: MeetingsCatalog.lastMeeting(before: path, scoutDirectory: directory))
        }
        guard !Task.isCancelled else { return }
        lookup = found
        guard case .found(let path, _) = found else { return }
        // A save that fails as the page leaves the stack is told in the window's write feedback.
        editors.problems = vaultUndo
        let url = scoutDirectory.appendingPathComponent(path).resolvingSymlinksInPath()
        // The page's kept editor when it has this file; one for another file is saved before it is replaced.
        let editor = editors.editor(for: pageID, fileURL: url) {
            let editor = MeetingFileEditor(fileURL: url, label: Self.label(path), writer: writerBox.writer,
                                           drafts: .shared, idle: seams.saveIdle)
            editor.load()
            return editor
        }
        // Each save can be undone from the window's Undo, as a save on the Knowledge Base page can.
        let (writer, vaultUndo, undoManager) = (writerBox.writer, vaultUndo, undoManager)
        editor.onSaved = { [weak editor] change in
            guard let change else { return }
            vaultUndo.register(.restoring(change) { change, direction in try await writer.restore(change, direction) },
                               with: undoManager) { editor?.checkDisk() }
        }
        if !ref.isResolved { onFound(path) }
    }

    /// "platform-standup/2026-12-08" for its file: the commit's name.
    nonisolated static func label(_ path: String) -> String {
        let parts = path.split(separator: "/")
        let date = parts.last.map { $0.hasSuffix(".md") ? String($0.dropLast(3)) : String($0) } ?? path
        return parts.count >= 2 ? "\(parts[parts.count - 2])/\(date)" : date
    }

    private func diskMayHaveChanged() {
        switch lookup {
        case .resolving: return
        case .missing: lookupRun += 1
        case .found: editor?.checkDisk()
        }
    }

    // MARK: - Editing

    private func statusChanged(_ status: MeetingFileEditor.Status?) {
        guard let editor, let status else { return }
        if status == .pending || status == .saving { editedHere = true }
        // Tests open a part's box the way a double-click does, once the file is read.
        if let index = seams.startsEditingPart, !seamUsed, status == .saved, editor.file.prep.indices.contains(index) {
            seamUsed = true
            beginPart(editor.file.prep[index])
        }
    }

    /// Opens the box on `part`, a part of `editor.file`, filled from the editor's fresh parse.
    private func beginPart(_ part: MeetingFile.PrepPart) {
        guard let editor else { return }
        heldNotice = nil
        if editor.beginEdit(of: part), case .part(let index)? = editor.editing, editor.file.prep.indices.contains(index) {
            boxText = editor.file.prep[index].body
        }
    }

    /// A change typed into the open part's box. One the file cannot take there (a first line of three dashes)
    /// leaves the box open with the text it last took and says why; anything else not taken closes it.
    private func typedInPart(_ body: String) -> Bool {
        guard let editor else { return false }
        let open = editor.editing
        if editor.type(body) {
            boxText = body
            heldNotice = nil
            return true
        }
        let notice = editor.notice
        if case .part(let index)? = open, editor.editing == nil, notice == MeetingFileEditor.refusedNotice,
           editor.file.prep.indices.contains(index), editor.file.prep[index].body == boxText,
           editor.beginEdit(of: editor.file.prep[index]) {
            heldNotice = notice
        }
        return false
    }

    /// A change typed into the Notes area, which opens the Notes edit when none is open.
    private func typedInNotes(_ body: String) -> Bool {
        guard let editor else { return false }
        if editor.editing != .notes {
            heldNotice = nil
            guard editor.beginNotesEdit() else { return false }
        }
        guard editor.type(body) else { return false }
        boxText = body
        heldNotice = nil
        return true
    }

    private func notesFocused(_ has: Bool) {
        textFocused = has
        guard let editor else { return }
        if has {
            guard editor.editing != .notes else { return }
            heldNotice = nil
            if editor.beginNotesEdit() { boxText = editor.file.notes }
        } else if editor.editing == .notes {
            editor.endEdit()
        }
    }

    /// The open box let go of the keys: the edit ends (and saves now). Esc gives the page the keys.
    private func endEdit(byEscape: Bool) {
        if let editor, editor.editing != nil { editor.endEdit() }
        guard byEscape else { return }
        // The box may leave the window with the keys, without being asked for them.
        textFocused = false
        BriefingPageKeys.reclaim($pageFocused)
    }

    private func back() {
        closeAndSave()
        onBack()
    }

    /// Closes the open box and saves what it holds. The holder saves too once the page leaves the stack.
    private func closeAndSave() {
        guard let editor else { return }
        editor.endEdit()
        Task { await editor.flush() }
    }

    /// Reload from disk: an open box is closed and saved first; with unsaved text left (a failed save, a run's
    /// write) it asks before throwing the text away.
    private func reloadFromDisk() {
        guard let editor else { return }
        Task {
            editor.endEdit()
            await editor.flush()
            KBEditorView.requestReload(isDirty: editor.isDirty || editor.status == .changedOnDisk,
                                       reload: { Task { await editor.reload() } },
                                       askToDiscard: { askingReload = true })
        }
    }

    // MARK: - Header (the prototype's `.mh`)

    private var header: some View {
        BriefingPageHeader(dot: DS.Ink.p3, ringed: pageFocused && keysByTab) {
            Text(title)
                .foregroundStyle(DS.Ink.p1)
                .accessibilityIdentifier(Self.headingIdentifier(ref.target))
        } meta: {
            if let path = foundPath, let shown {
                // The prototype's `.mh .meta`: wraps rather than clip at a narrow width or a large type size.
                FlowLayout(spacing: 8, lineSpacing: 4) {
                    if let space = Self.space(of: path) {
                        SpaceChip(space: space)
                    }
                    ForEach(Self.headerTags(file: shown.source, ref: ref, status: status, today: today,
                                            dayLabel: dayLabel), id: \.self) { tag in
                        Text(tag).dsTag(.mono)
                    }
                }
            }
        }
    }

    // MARK: - Content

    @ViewBuilder
    private var content: some View {
        switch shownLookup {
        case .resolving:
            waiting("Finding the meeting file")
        case .missing:
            missing
        case .found(let path, let lastMeeting):
            if let editor, let shown {
                switch editor.status {
                case .loading:
                    waiting("Reading the meeting file")
                case .missing:
                    missing
                case .failed(let message) where editor.text.isEmpty:
                    problem(message)
                default:
                    BriefingPageColumns {
                        mainColumn(path, shown: shown, editor: editor)
                    } side: {
                        sideColumn(path, file: shown.source, lastMeeting: lastMeeting)
                    }
                }
            } else {
                waiting("Reading the meeting file")
            }
        }
    }

    private func waiting(_ label: String) -> some View {
        ProgressView()
            .controlSize(.small)
            .accessibilityLabel(label)
            .padding(.horizontal, 40)
            .padding(.top, 28)
    }

    /// "No meeting file matches platform-standup/2026-12-08." and a way to look in Obsidian.
    private var missing: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(Self.missingLine(ref))
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p2)
                .fixedSize(horizontal: false, vertical: true)
            if let url = KBNoteRequest.fallbackURL(for: ref.target) {
                Button("Open in Obsidian") { NSWorkspace.shared.open(url) }
                    .buttonStyle(.ds(.secondary, size: .small))
            }
        }
        .padding(.horizontal, 40)
        .padding(.top, 28)
    }

    private func problem(_ message: String) -> some View {
        Text(message)
            .dsFont(.headline, .serif)
            .foregroundStyle(DS.Ink.p2)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 40)
            .padding(.top, 28)
    }

    // MARK: - Main column (the prototype's `.dcol`)

    private func mainColumn(_ path: String, shown: Shown, editor: MeetingFileEditor) -> some View {
        VStack(alignment: .leading, spacing: BriefingPageColumns<EmptyView, EmptyView>.mainSpacing) {
            fileLine(path, editor: editor)
            if editor.status == .changedOnDisk {
                KBEditorView.changedOnDiskBanner(
                    name: URL(fileURLWithPath: path).lastPathComponent,
                    saveMine: { Task { await editor.resolve(.overwrite) } },
                    reload: reloadFromDisk)
                    // The banner's own inset is for a full-width note column; here it lines up with the column.
                    .padding(.horizontal, -20)
            }
            // `.prephead` sits 10 over the box (its `margin-bottom: -10px` against the column's 20).
            VStack(alignment: .leading, spacing: 10) {
                prepHead(path)
                prepBox(shown.prep, editor: editor)
            }
            Text(prepHint(editor))
                .font(DS.font(.caption))
                .foregroundStyle(heldNotice ?? editor.notice != nil ? DS.Ink.p2 : DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
            notes(shown.source.notes, editor: editor)
            synthesis(shown.synthesis)
            ForEach(Array(shown.others.enumerated()), id: \.offset) { _, part in
                VStack(alignment: .leading, spacing: 10) {
                    if let heading = part.heading {
                        PageSectionLabel(heading, wraps: true)
                    }
                    MeetingPiecesView(pieces: part.pieces)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// `.kbfile`: the path, then the save status (`#pstat`).
    private func fileLine(_ path: String, editor: MeetingFileEditor) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(path)
                .lineLimit(1)
                .truncationMode(.middle)
                .textSelection(.enabled)
            let line = Self.statusLine(editor.status, editedHere: editedHere)
            if !line.isEmpty {
                Text(line)
                    .fixedSize(horizontal: false, vertical: true)
                    .layoutPriority(1)
            }
        }
        .font(DS.font(.caption))
        .foregroundStyle(DS.Ink.p3)
    }

    /// Under the Prep box: why a change or a click was not taken, the read-only line, or how editing works.
    private func prepHint(_ editor: MeetingFileEditor) -> String {
        if editor.isReadOnly { return "Read only: this file starts with a line of three dashes." }
        return heldNotice ?? editor.notice ?? "Double-click a section to edit it. Changes save as you type."
    }

    private func prepHead(_ path: String) -> some View {
        HStack(spacing: 10) {
            PageSectionLabel("Prep")
                .frame(maxWidth: .infinity, alignment: .leading)
            Button(action: reloadFromDisk) {
                Image(systemName: "arrow.clockwise")
                    .font(DS.font(.caption, weight: .semibold))
            }
            .buttonStyle(.ds(.secondary, size: .small))
            .accessibilityLabel("Reload from disk")
            .help("Reload from disk")
            // The prototype's second `.btn.sm.icon`: a menu drawn as the same small secondary button.
            Menu {
                Button("Reveal in Finder") {
                    NSWorkspace.shared.activateFileViewerSelecting([scoutDirectory.appendingPathComponent(path)])
                }
                if let url = KBEditorView.obsidianURL(forRelativePath: path) {
                    Button("Open in Obsidian") { NSWorkspace.shared.open(url) }
                }
            } label: {
                Image(systemName: "ellipsis")
                    .font(DS.font(.caption, weight: .semibold))
            }
            .menuStyle(.button)
            .buttonStyle(.ds(.secondary, size: .small))
            .menuIndicator(.hidden)
            .fixedSize()
            .help("Note actions")
            .accessibilityLabel("Note actions")
        }
    }

    /// `.kbdoc`: every Prep part in one box, each under its heading in the label style (`.kbl.h3`). The open
    /// part is drawn as its box from `editing`; the others stay as drawn, since `file` holds still while a box
    /// is open.
    private func prepBox(_ parts: [Shown.Part], editor: MeetingFileEditor) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            ForEach(parts) { part in
                PrepPartView(heading: part.heading, pieces: part.pieces, editable: !editor.isReadOnly,
                             editing: editor.editing == .part(part.index), boxText: boxText,
                             onBeginEdit: {
                                 guard editor.file.prep.indices.contains(part.index) else { return }
                                 beginPart(editor.file.prep[part.index])
                             },
                             onEdit: typedInPart,
                             onEndEdit: { byEscape in
                                 if case .part = editor.editing { endEdit(byEscape: byEscape) }
                                 else if byEscape { BriefingPageKeys.reclaim($pageFocused) }
                             },
                             onFocus: { textFocused = $0 })
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        // The prototype's `.kbdoc { padding: 20px 26px }`.
        .padding(.horizontal, 6)
        .editorialCard(padding: 20, cornerRadius: 12)
    }

    /// `.mb h3.mh5` with its `.c` line: the label, then a quieter note on the same line.
    private func sectionHead(_ title: String, note: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            PageSectionLabel(title)
            Text(note)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    /// `.prepsec` Notes: the `.notesarea` the notes are typed into, saved as they are typed, and its status line
    /// (`#nstat`). A read-only file shows them as written.
    private func notes(_ notes: String, editor: MeetingFileEditor) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            sectionHead("Notes", note: "from the meeting; kept in the Notes section of this file, "
                        + "which Scout reads when it writes the synthesis")
                .padding(.bottom, 4)
            if editor.isReadOnly {
                Group {
                    if notes.isEmpty {
                        MeetingPlaceholder("Nothing here yet.")
                    } else {
                        Text(verbatim: notes)
                            .dsReading(.headline, lineHeight: 1.55)
                            .foregroundStyle(DS.Ink.p1)
                            .textSelection(.enabled)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 2)
                .editorialCard(padding: 12, cornerRadius: 10)
            } else {
                let editingNotes = editor.editing == .notes
                let text = editingNotes ? boxText : notes
                MeetingTextEditor(style: .notes, text: text,
                                  placeholder: "Write notes during or after the meeting\u{2026}",
                                  identifier: Self.notesEditorID, label: "Notes",
                                  onEdit: typedInNotes, onFocus: notesFocused,
                                  onEscape: { endEdit(byEscape: true) })
                Text(Self.notesLine(editor.status, notesEmpty: text.isEmpty, editedHere: editedHere))
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func synthesis(_ pieces: [Piece]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            sectionHead("Synthesis", note: "written by Scout after the meeting")
            if pieces.isEmpty {
                Text("Not written yet. Scout fills this in on the next consolidation run after the meeting.")
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
            } else {
                MeetingPiecesView(pieces: pieces)
            }
        }
    }

    // MARK: - Side column (the prototype's `.drail`)

    private func sideColumn(_ path: String, file: MeetingFile, lastMeeting: String?) -> some View {
        let facts = Self.facts(file: file, ref: ref, status: status, space: Self.space(of: path),
                               lastMeeting: lastMeeting, dayLabel: dayLabel)
        return VStack(alignment: .leading, spacing: 14) {
            if !facts.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    PageSectionLabel("Details")
                    PageFactList(facts: facts)
                }
            }
            PageLinkRow(title: "Open in Knowledge Base", systemImage: "doc.text",
                        sublabel: "with the file tree, links and graph", opens: .inApp, help: path) {
                openInKnowledgeBase(path)
            }
        }
    }
}

/// Test seams of the meeting page, set by tests only: how long it waits after the last keystroke before saving,
/// and a Prep part (an index into `editor.file.prep`) whose box opens once the file is read, as a double-click
/// would open it.
struct MeetingPageSeams {
    var saveIdle: Duration = .seconds(2)
    var startsEditingPart: Int?
}

extension EnvironmentValues {
    @Entry var meetingPageSeams = MeetingPageSeams()
}
