import AppKit
import SwiftUI

/// A meeting file on the Daily Briefing's page stack (the prototype's `openMeeting`): a header with the meeting's
/// title, space and day; a main column with the file's path, its Prep parts in one box, its Notes and its
/// Synthesis; a side column with Details and the way to the Knowledge Base. Read only for now.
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
    var saveIdle: Duration = .seconds(2)

    @EnvironmentObject private var writerBox: KnowledgeBaseWriterBox
    @EnvironmentObject private var knowledgeBase: KnowledgeBaseService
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

    /// The file's parts made ready to draw, once per parse rather than on every body pass.
    private struct Shown {
        struct Part {
            let heading: String?
            let pieces: [Piece]
        }

        let source: MeetingFile
        let prep: [Part]
        let others: [Part]
        let synthesis: [Piece]

        init(_ file: MeetingFile) {
            source = file
            prep = file.prep.map { Part(heading: $0.heading, pieces: MeetingPage.pieces($0.body)) }
            others = file.others.map { Part(heading: $0.heading, pieces: MeetingPage.pieces($0.body)) }
            synthesis = MeetingPage.pieces(file.synthesis)
        }
    }

    // MARK: - Body

    var body: some View {
        BriefingPageFrame(crumbs: crumbs, pager: nil, onBack: back, onCrumb: onCrumb, onPage: { _ in },
                          scrollsContent: false) {
            header
        } content: {
            content
        } bar: {
            EmptyView()
        }
        .readOnlyPageKeys($pageFocused, byTab: $keysByTab, onBack: back)
        .onAppear { knowledgeBase.load() }
        .onDisappear { flush() }
        .task(id: LookupKey(target: ref.target, run: lookupRun)) { await look() }
        .task(id: RowKey(rows: railRows, path: foundPath)) {
            guard let path = foundPath else { rowStatus = nil; return }
            let (rows, directory) = (railRows, scoutDirectory)
            let work = Task.detached(priority: .userInitiated) {
                Self.rowStatus(rows: rows, path: path) { MeetingsCatalog.resolve($0, scoutDirectory: directory) }
            }
            let status = await withTaskCancellationHandler { await work.value } onCancel: { work.cancel() }
            guard !Task.isCancelled else { return }
            rowStatus = status
        }
        .onChange(of: editor?.file, initial: true) { _, file in
            shown = file.map { Shown($0) }
        }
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

    // MARK: - Finding the file

    private func look() async {
        let (target, directory) = (ref.target, scoutDirectory)
        let work = Task.detached(priority: .userInitiated) { () -> Lookup in
            guard let path = MeetingsCatalog.resolve(target, scoutDirectory: directory) else { return .missing }
            return .found(path: path, lastMeeting: MeetingsCatalog.lastMeeting(before: path, scoutDirectory: directory))
        }
        let found = await withTaskCancellationHandler { await work.value } onCancel: { work.cancel() }
        guard !Task.isCancelled else { return }
        lookup = found
        guard case .found(let path, _) = found else { return }
        let url = scoutDirectory.appendingPathComponent(path).resolvingSymlinksInPath()
        // The page's kept editor when it has this file; never one replaced without saving it first.
        _ = editors.editor(for: pageID, fileURL: url) {
            let editor = MeetingFileEditor(fileURL: url, label: Self.label(path), writer: writerBox.writer,
                                           drafts: .shared, idle: saveIdle)
            editor.load()
            return editor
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

    private func back() {
        flush()
        onBack()
    }

    private func flush() {
        guard let editor else { return }
        Task { await editor.flush() }
    }

    private func reloadFromDisk() {
        guard let editor else { return }
        KBEditorView.requestReload(isDirty: editor.isDirty, reload: { Task { await editor.reload() } },
                                   askToDiscard: { askingReload = true })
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
            // `.kbfile`: the path; the save status joins it on this line once the page edits.
            Text(path)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .lineLimit(1)
                .truncationMode(.middle)
                .textSelection(.enabled)
            // `.prephead` sits 10 over the box (its `margin-bottom: -10px` against the column's 20).
            VStack(alignment: .leading, spacing: 10) {
                prepHead(path)
                prepBox(shown.prep, readOnly: editor.isReadOnly)
            }
            Text(editor.isReadOnly
                 ? "Read only: this file starts with a line of three dashes."
                 : "Double-click a section to edit it. Changes save as you type.")
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
            notes(shown.source.notes)
            synthesis(shown.synthesis)
            ForEach(Array(shown.others.enumerated()), id: \.offset) { _, part in
                VStack(alignment: .leading, spacing: 10) {
                    if let heading = part.heading {
                        PageSectionLabel(heading, wraps: true)
                    }
                    pieces(part.pieces)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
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
                    .foregroundStyle(DS.Ink.p2)
                    .frame(width: 26, height: 22)
                    .contentShape(Rectangle())
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .fixedSize()
            .help("Note actions")
            .accessibilityLabel("Note actions")
        }
    }

    /// `.kbdoc`: every Prep part in one box, each under its heading in the label style (`.kbl.h3`).
    private func prepBox(_ parts: [Shown.Part], readOnly: Bool) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            ForEach(Array(parts.enumerated()), id: \.offset) { _, part in
                VStack(alignment: .leading, spacing: 6) {
                    if let heading = part.heading {
                        PageSectionLabel(heading, wraps: true)
                    }
                    if part.pieces.isEmpty {
                        placeholder(readOnly ? "Nothing here yet." : "Nothing here yet. Double-click to write.")
                    } else {
                        pieces(part.pieces)
                    }
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        // The prototype's `.kbdoc { padding: 20px 26px }`.
        .padding(.horizontal, 6)
        .editorialCard(padding: 20, cornerRadius: 12)
    }

    @ViewBuilder
    private func pieces(_ pieces: [Piece]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(pieces.enumerated()), id: \.offset) { _, piece in
                switch piece {
                case .blocks(let blocks):
                    // The prototype's `.kbl`: 15/1.55, the page's reading size.
                    MarkdownBodyView(blocks: blocks, reading: .page)
                case .hint(let text):
                    placeholder(text)
                }
            }
        }
    }

    /// The prototype's `.kbl .ph`: italic, the quietest ink, at the reading size.
    private func placeholder(_ text: String) -> some View {
        Text(text)
            .dsReading(.headline, lineHeight: 1.55)
            .italic()
            .foregroundStyle(DS.Ink.p3)
            .fixedSize(horizontal: false, vertical: true)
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

    /// `.prepsec` Notes: the notes as written, in the box the prototype's `.notesarea` draws.
    private func notes(_ notes: String) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            sectionHead("Notes", note: "from the meeting; kept in the Notes section of this file, "
                        + "which Scout reads when it writes the synthesis")
            Group {
                if notes.isEmpty {
                    placeholder("Write notes during or after the meeting.")
                } else {
                    Text(verbatim: notes)
                        .dsReading(.headline, lineHeight: 1.55)
                        .foregroundStyle(DS.Ink.p1)
                        .textSelection(.enabled)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            // `.notesarea { padding: 12px 14px; border-radius: 10px }`.
            .padding(.horizontal, 2)
            .editorialCard(padding: 12, cornerRadius: 10)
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
                self.pieces(pieces)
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
