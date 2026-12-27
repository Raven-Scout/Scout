import AppKit
import os
import SwiftUI

/// A meeting file on the Daily Briefing's page stack (the prototype's `openMeeting`): a header with the meeting's
/// title, space and day; a main column with the file's path, its Prep parts in one box, its Notes and its
/// Synthesis; a side column with Details and the way to the Knowledge Base.
///
/// A double-click on a Prep part opens it in a text box (`PrepPartView`; also its pencil, Return on the page's
/// keyboard cursor, and the accessibility action "Edit"), and the Notes are typed into their area; both save as
/// they are typed, through the page's `MeetingFileEditor`. The file line says how the save stands, and a run's
/// write under unsaved text shows the Knowledge Base's banner. Each edit, from the box opening to it closing,
/// is one step of the window's Undo, which puts back the text from before it; typed saves raise no toast.
///
/// An open part's box closes on Esc, when its keys go elsewhere, and on a click elsewhere on the page; the last
/// two wait out a double-click's interval first, so the first click of a double-click on another part does not
/// fold the open box (and move the part clicked) before the second lands.
///
/// The file is found off the main actor (`MeetingsCatalog.resolve`); a found file is read through a
/// `MeetingFileEditor`, which the page asks to check the disk whenever the Knowledge Base's watcher scans, the
/// app comes back to the front, and the page shows again over a kept editor (Back to it). A page opened before its file exists looks again on the same signals, and once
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
    #if DEBUG
    @Environment(\.meetingPageSeams) private var seams
    #endif
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale

    @State private var lookup: Lookup = .resolving
    /// Bumped to look for a file that was not there.
    @State private var lookupRun = 0
    /// The parse last drawn; `shown` reads the editor's file directly when this one is behind it.
    @State private var shownCache: Shown?
    @State private var rowStatus: String?
    @State private var askingReload = false
    @FocusState private var pageFocused: Bool
    @State private var keysByTab = false
    /// The open box's text (a part's or the Notes'), as the editor last took it: never anything it did not.
    @State private var boxText = ""
    /// A text area holds the keys: Esc is its, not the page's.
    @State private var textFocused = false
    /// Something was saved, or waits to be, since the page was drawn: the file line says "Saved just now" after
    /// it.
    @State private var editedHere = false
    /// Why a change typed into the open box was not taken, kept while the box stays open on its last text.
    @State private var heldNotice: String?
    /// The page's keyboard cursor: a part (`partStop`) or the Notes (`notesStop`), moved with ↑ ↓.
    @State private var cursor: String?
    /// Bumped to give the Notes area the keys.
    @State private var notesFocusRequest = 0
    /// The edit open now, for its undo step.
    @State private var session: EditSession?
    @State private var seamUsed = false
    /// Bumped to give an open part's box the keys again.
    @State private var partFocusRequest = 0
    /// Bumped to call off a box's close that waits out a double-click's interval.
    @State private var closeToken = 0
    /// Bumped each time an arrow key moves the cursor: only then does its stop scroll into view.
    @State private var cursorKeyMove = 0
    /// The latest edit's undo step on its way: the next one waits for it, so steps go on the stack in the
    /// order their edits ended.
    @State private var pendingStep: Task<Void, Never>?
    /// The page's text areas: where a click ends an edit, and the area with the keys.
    @State private var textAreas = MeetingTextAreas()
    /// Open in Knowledge Base waiting for its save (`openOnKnowledgeBasePage`).
    @State private var pendingOpen: Task<Void, Never>?
    /// The editor the page last had, for `leavingEditor`.
    @State private var keptEditor: MeetingFileEditor?

    /// One edit, from its box opening: the text before it, which its undo step puts back.
    private struct EditSession {
        let before: String
        let actionName: String
    }

    /// Why an open part's box is to close.
    enum EndReason {
        /// Esc in the box: now, and the page takes the keys.
        case escape
        /// The box let go of the keys.
        case keysLeft
        /// A click elsewhere on the page.
        case clickedAway
    }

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
        add("Time", (file.time ?? ref.time).map(factText))
        add("Attendees", file.attendees.map(factText))
        add("Space", space.map(MeetingsCatalog.spaceLabel))
        add("Last meeting", lastMeeting.map(dayLabel))
        add("Status", status)
        return facts
    }

    /// A header value from the file as the Details column shows it: a wikilink as its text (its alias, else its
    /// note's name), code spans without their backticks, and a leading link to the people index that only files
    /// the value ("[[people]] Alex (accepted)", "[[people|People]]Alex") left out, so a value that is only that
    /// link reads as nothing and its row is not shown. A person's own link keeps its text, slug form included
    /// ("[[alex-work]] (accepted)" reads "alex-work (accepted)").
    nonisolated static func factText(_ raw: String) -> String {
        var text = raw.trimmingCharacters(in: .whitespaces)
        if let match = leadingIndexLink.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)),
           let range = Range(match.range, in: text) {
            text = String(text[range.upperBound...])
        }
        var out = ""
        var cursor = text.startIndex
        for match in wikilink.matches(in: text, range: NSRange(text.startIndex..., in: text)) {
            guard let whole = Range(match.range, in: text), let target = Range(match.range(at: 1), in: text)
            else { continue }
            out += text[cursor..<whole.lowerBound]
            let alias = Range(match.range(at: 2), in: text).map { String(text[$0]) }
            out += alias.flatMap { $0.trimmingCharacters(in: .whitespaces).isEmpty ? nil : $0 }
                ?? BriefingBreadcrumb.noteName(String(text[target]))
            cursor = whole.upperBound
        }
        out += text[cursor...]
        return out.replacingOccurrences(of: "`", with: "").trimmingCharacters(in: .whitespaces)
    }

    // Literal patterns, so the force tries cannot fail.
    private nonisolated static let wikilink = try! NSRegularExpression(pattern: #"\[\[([^\]|]+)(?:\|([^\]]*))?\]\]"#)
    private nonisolated static let leadingIndexLink = try! NSRegularExpression(pattern: #"^\[\[(?i:people|attendees)(?:\|[^\]]*)?\]\]\s*"#)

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
    /// A Prep part that can be edited, by its index in `file.prep`: its element, which carries "Edit".
    nonisolated static func partIdentifier(_ index: Int) -> String { "meeting-part \(index)" }
    /// The pencil on a part under the pointer or the keyboard cursor.
    nonisolated static func partEditButtonID(_ index: Int) -> String { "meeting-part-edit \(index)" }
    /// The keyboard cursor's stops.
    nonisolated static func partStop(_ id: String) -> String { "part " + id }
    nonisolated static let notesStop = "notes"

    /// The file line's save status (the prototype's `#pstat`): "Saving…" while pending or saving, "Saved just
    /// now" once saved after an edit on this page, "" before any edit; "Changed on disk" and the failure message
    /// as they are.
    nonisolated static func statusLine(_ status: MeetingFileEditor.Status, editedHere: Bool) -> String {
        switch status {
        case .pending, .saving: return "Saving\u{2026}"
        case .saved: return editedHere ? "Saved just now" : ""
        case .changedOnDisk: return "Changed on disk"
        case .failed(let message): return message
        case .loading, .missing: return ""
        }
    }

    /// Under the Notes area while saving is paused (a run wrote the file under unsaved text): what is typed is
    /// kept, and not written until the banner's choice.
    nonisolated static let notSavingLine = "Not saving: the file changed on disk"

    /// Under the Notes area (the prototype's `#nstat`): `notSavingLine` while saving is paused, "Saved as you
    /// type. No button needed." while the notes are empty, "Saved" for notes not edited here yet, else the
    /// status.
    nonisolated static func notesLine(_ status: MeetingFileEditor.Status, notesEmpty: Bool, editedHere: Bool) -> String {
        if status == .changedOnDisk { return notSavingLine }
        if notesEmpty { return "Saved as you type. No button needed." }
        if status == .saved, !editedHere { return "Saved" }
        return statusLine(status, editedHere: editedHere)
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
        keys(BriefingPageFrame(crumbs: crumbs, pager: nil, onBack: back, onCrumb: crumb, onPage: { _ in },
                               scrollsContent: false) {
            header
        } content: {
            // A click in here, not on a text area or a scroller, ends an open edit.
            content.meetingClickArea(textAreas)
        } bar: {
            EmptyView()
        })
        .onAppear {
            knowledgeBase.load()
            // Drawn again over its kept editor (Back to it): a run may have written while it was away.
            editor?.checkDisk()
        }
        // Drawn again on Back, or gone for good: an open box is closed (its text saved) rather than left open
        // under a page that would draw it from a stale copy.
        .onDisappear {
            // A switch to the Knowledge Base still waiting on its save is not made once the page has gone.
            pendingOpen?.cancel()
            pendingOpen = nil
            closeAndSave()
        }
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
        .onChange(of: editor?.file, initial: true) { _, _ in shownCache = shown }
        .onChange(of: editor?.status, initial: true) { _, status in statusChanged(status) }
        .onChange(of: editor?.editing) { _, open in editingChanged(to: open) }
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
        .modifier(TestSeams(open: openNote))
    }

    /// In Debug builds, tests open a note over the page as a link in it would (the harness cannot click a link).
    private struct TestSeams: ViewModifier {
        let open: (String) -> Void
        func body(content: Content) -> some View {
            #if DEBUG
            content.onReceive(NotificationCenter.default.publisher(for: MeetingPage.opensNoteForTests)) { note in
                if let target = note.object as? String { open(target) }
            }
            #else
            content
            #endif
        }
    }

    #if DEBUG
    /// Posted by tests with a note's target as its object: the page opens it over itself.
    static let opensNoteForTests = Notification.Name("MeetingPage.opensNoteForTests")
    #endif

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
                      let action = MeetingPageKeys.action(for: press.key, modifiers: press.modifiers,
                                                          editing: textFocused)
                else { return .ignored }
                switch action {
                case .back:
                    back()
                case .previous, .next:
                    let stops = self.stops
                    guard !stops.isEmpty else { return .ignored }
                    cursor = KeyboardListNavigation.target(from: cursor, in: stops,
                                                           move: action == .next ? .next : .previous)
                    cursorKeyMove += 1
                case .open:
                    guard let cursor, stops.contains(cursor) else { return .ignored }
                    open(cursor)
                }
                return .handled
            }
            .pageTakesKeysBackOnClick { BriefingPageKeys.reclaim($pageFocused) }
            .onAppear { DispatchQueue.main.async { if !textFocused { pageFocused = true } } }
    }

    /// The page's editor, kept outside the page (`MeetingEditors`).
    private var editor: MeetingFileEditor? { editors.editor(for: pageID) }

    /// The page's editor even once the holder has let go of it: a crumb, a page switch or a home request takes
    /// the page off the stack before the page goes, and its open edit is still one undo step.
    private var leavingEditor: MeetingFileEditor? { editor ?? keptEditor }

    /// The editor's file made ready to draw: the parse last drawn while it is still the file's, else a fresh
    /// one, so a box that closes never draws a frame from the parse before its edit.
    private var shown: Shown? {
        guard let file = editor?.file else { return nil }
        if let shownCache, shownCache.source == file { return shownCache }
        return Shown(file)
    }

    /// The keyboard cursor's stops, top to bottom: the parts that can be edited, then the Notes.
    private var stops: [String] {
        guard let editor, !editor.isReadOnly, let shown else { return [] }
        return shown.prep.map { Self.partStop($0.id) } + [Self.notesStop]
    }

    /// Opens the stop `stop`: a part's box, or the keys in the Notes.
    private func open(_ stop: String) {
        guard let editor, let shown else { return }
        if stop == Self.notesStop {
            notesFocusRequest += 1
        } else if let part = shown.prep.first(where: { Self.partStop($0.id) == stop }),
                  editor.file.prep.indices.contains(part.index) {
            if editor.editing == .part(part.index) {
                // Open, and its box lost the keys: they go back, and its close waiting to happen is off. If the
                // box still has no keys once it has had the chance, the close is armed again, so no box stays
                // open without the keys and without a close to come.
                closeToken += 1
                partFocusRequest += 1
                let index = part.index
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                    guard editor.editing == .part(index), !textAreas.hasKeys(Self.partEditorID) else { return }
                    partEnded(index, .keysLeft)
                }
            } else {
                beginPart(editor.file.prep[part.index])
            }
        }
    }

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
        keptEditor = editors.editor(for: pageID, fileURL: url) {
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

    /// How long a box's close waits after a click away or the keys leaving: a double-click's interval.
    private var closeDelay: TimeInterval {
        #if DEBUG
        seams.closeDelay ?? NSEvent.doubleClickInterval
        #else
        NSEvent.doubleClickInterval
        #endif
    }

    /// How long the editor waits after the last keystroke before it saves.
    private var saveIdle: Duration {
        #if DEBUG
        seams.saveIdle
        #else
        .seconds(2)
        #endif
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
        guard let status else { return }
        if status == .pending || status == .saving { editedHere = true }
        #if DEBUG
        // Tests open a part's box the way a double-click does, once the file is read.
        if let editor, let index = seams.startsEditingPart, !seamUsed, status == .saved,
           editor.file.prep.indices.contains(index) {
            seamUsed = true
            beginPart(editor.file.prep[index])
        }
        #endif
    }

    /// Opens the box on `part`, a part of `editor.file`, filled from the editor's fresh parse. Another box open
    /// closes first, its edit one undo step.
    private func beginPart(_ part: MeetingFile.PrepPart) {
        guard let editor else { return }
        heldNotice = nil
        textAreas.commitComposition()
        let (was, before) = (editor.editing, editor.text)
        if editor.beginEdit(of: part), case .part(let index)? = editor.editing, editor.file.prep.indices.contains(index) {
            // `beginEdit` returns true for the part already open, but only Return reaches an open part, and
            // `open` handles that itself.
            if editor.editing != was {
                boxText = editor.file.prep[index].body
                startSession(before: before, actionName: "Edit Prep")
            }
            if let shownPart = shown?.prep.first(where: { $0.index == index }) { cursor = Self.partStop(shownPart.id) }
        }
    }

    /// Opens the Notes edit; another open closes first, its edit one undo step.
    private func beginNotes() -> Bool {
        guard let editor else { return false }
        heldNotice = nil
        let before = editor.text
        guard editor.beginNotesEdit() else { return false }
        startSession(before: before, actionName: "Edit Notes")
        return true
    }

    // MARK: - Undo

    /// One undo step per edit: from its box opening (`before`) to its closing.
    private func startSession(before: String, actionName: String) {
        endSession()
        // A close left waiting by an earlier opening (a click away, then Esc and Return within a double-click's
        // interval) is off: this is the edit open now.
        closeToken += 1
        session = EditSession(before: before, actionName: actionName)
    }

    /// The editor closed or opened an edit: an edit that ended is one undo step; one that opened without the
    /// page asking (the editor took it back after a refusal) starts from the text now.
    private func editingChanged(to open: MeetingFileEditor.Editing?) {
        if open == nil {
            endSession()
        } else if session == nil, let editor {
            session = EditSession(before: editor.text, actionName: open == .notes ? "Edit Notes" : "Edit Prep")
        }
    }

    private static let log = Logger(subsystem: "com.scout.Scout", category: "MeetingPage")

    /// The edit has ended: it is one step of the window's Undo, from the text when it opened to the text when it
    /// ended, once the save that wrote at least that text has landed. Ending the edit asked for that save (or
    /// queued it behind the one under way); this starts and hurries none, so text typed in the next box meanwhile
    /// is saved on its own time and its own edit is the step above. The file need not still equal the end text:
    /// `VaultChange` refuses a stale step when it is undone. No toast: the step is in Edit ▸ Undo. A step is
    /// registered when its save lands, so an action made meanwhile may sit below it on the stack.
    private func endSession() {
        guard let session, let editor = leavingEditor else { return }
        self.session = nil
        let after = editor.text
        guard after != session.before else { return }
        let (url, writer, vaultUndo, undoManager) = (editor.fileURL, writerBox.writer, vaultUndo, undoManager)
        // Holds the editor until its saves under way are done (the page and the holder may both have let go of
        // it on Back). Bounded: `saveSettled` waits for saves already started or asked for, not the idle wait.
        let previous = pendingStep
        pendingStep = Task { [editor] in
            await previous?.value
            // Only a save that wrote the file makes a step (a written file whose commit failed included); a
            // file changed on disk since then is no step either.
            let outcome = await editor.saveSettled()
            guard outcome == .written, editor.status != .changedOnDisk else {
                Self.log.notice("no undo step for \(session.actionName, privacy: .public): its save did not land (\(String(describing: outcome), privacy: .public), \(String(describing: editor.status), privacy: .public))")
                return
            }
            guard let change = VaultChange(actionName: session.actionName, before: [.text(url, session.before)],
                                           after: [.text(url, after)]) else { return }
            // A group of its own, closed at once. Outside an event the undo manager's automatic group stays open
            // until the next event, so two steps registered meanwhile (two edits whose saves land together)
            // would undo as one; an explicit group at level 0 opens that automatic group too. So automatic
            // grouping is off while this group is made, and only when no group is open (inside an event's
            // group the step goes in it, as any action's would).
            let ownGroup = undoManager.map { $0.groupsByEvent && $0.groupingLevel == 0 } ?? false
            if ownGroup, let undoManager {
                undoManager.groupsByEvent = false
                undoManager.beginUndoGrouping()
            }
            vaultUndo.register(.restoring(change) { change, direction in try await writer.restore(change, direction) },
                               with: undoManager, offersToast: false) { [weak editor] in editor?.checkDisk() }
            if ownGroup, let undoManager {
                undoManager.endUndoGrouping()
                undoManager.groupsByEvent = true
            }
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
        var opened = false
        if editor.editing != .notes {
            guard beginNotes() else { return false }
            opened = true
        }
        guard editor.type(body) else { return false }
        boxText = body
        heldNotice = nil
        // A change from an area without the keys (a composition committed as it let them go) is saved, and
        // leaves no edit open behind it.
        if opened, !textAreas.hasKeys(Self.notesEditorID) { editor.endEdit() }
        return true
    }

    private func notesFocused(_ has: Bool) {
        textFocused = has
        guard let editor else { return }
        if has {
            guard editor.editing != .notes else { return }
            if beginNotes() { boxText = editor.file.notes }
            cursor = Self.notesStop
        } else if editor.editing == .notes {
            editor.endEdit()
        }
    }

    /// Esc in the Notes, or a click elsewhere on the page: the edit ends (and saves now, with what an input
    /// method was composing), and the page takes the keys.
    private func notesEnded() {
        textAreas.commitComposition()
        if let editor, editor.editing == .notes { editor.endEdit() }
        giveThePageTheKeys()
    }

    /// The box on part `index` is to close, for `reason`. Only that box: a late report from a box that already
    /// closed (another part opened) leaves the open one alone.
    private func partEnded(_ index: Int, _ reason: EndReason) {
        let open = MeetingFileEditor.Editing.part(index)
        switch reason {
        case .escape:
            textAreas.commitComposition()
            if let editor, editor.editing == open { editor.endEdit() }
            giveThePageTheKeys()
        case .keysLeft, .clickedAway:
            // After a double-click's interval: a second click that opens another part opens it from here, and
            // Return or the pencil on this part calls it off (`closeToken`).
            closeToken += 1
            let token = closeToken
            DispatchQueue.main.asyncAfter(deadline: .now() + closeDelay) {
                guard closeToken == token, let editor, editor.editing == open else { return }
                // The keys came back to the box meanwhile.
                if reason == .keysLeft, textFocused { return }
                let hadKeys = reason == .clickedAway && textFocused
                textAreas.commitComposition()
                editor.endEdit()
                if hadKeys { giveThePageTheKeys() }
            }
        }
    }

    /// The box may leave the window with the keys, without being asked for them.
    private func giveThePageTheKeys() {
        textFocused = false
        BriefingPageKeys.reclaim($pageFocused)
    }

    private func back() {
        closeAndSave()
        onBack()
    }

    /// A crumb, as Back: the open edit ends here, so it is one undo step.
    private func crumb(_ target: BriefingBreadcrumb.Crumb.Target) {
        closeAndSave()
        onCrumb(target)
    }

    /// Closes the open box and saves what it holds. The holder saves too once the page leaves the stack.
    private func closeAndSave() {
        guard let editor = leavingEditor else { return }
        textAreas.commitComposition()
        editor.endEdit()
        endSession()
        Task { await editor.flush() }
    }

    /// Open in Knowledge Base: the open edit ends (one undo step) and its text is saved before the page
    /// switches, so the Knowledge Base reads the typed text as the file, not as an unsaved draft over an older
    /// disk.
    /// One at a time: a second click while the save runs does not switch twice. Cancelled when the page leaves
    /// (Back, a crumb, another page), so the switch is never made late over where the person went.
    private func openOnKnowledgeBasePage(_ path: String) {
        guard let editor else { openInKnowledgeBase(path); return }
        guard pendingOpen == nil else { return }
        textAreas.commitComposition()
        editor.endEdit()
        endSession()
        pendingOpen = Task {
            await Self.saveThenOpen(editor) { openInKnowledgeBase(path) }
            // Cleared only by its own end: a cancelled one (the page left) must not clear a newer switch's
            // handle, which `onDisappear` then could not cancel.
            if !Task.isCancelled { pendingOpen = nil }
        }
    }

    /// Saves what `editor` holds, waiting at most `limit` for it, then calls `open`, unless the task was
    /// cancelled meanwhile (the page left).
    static func saveThenOpen(_ editor: MeetingFileEditor, within limit: Duration = .seconds(3),
                             open: @MainActor () -> Void) async {
        await MeetingFileEditor.flush([editor], within: limit)
        guard !Task.isCancelled else { return }
        open()
    }

    /// Reload from disk: an open box is closed and saved first; with unsaved text left (a failed save, a run's
    /// write) it asks before throwing the text away.
    private func reloadFromDisk() {
        guard let editor else { return }
        textAreas.commitComposition()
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
                    // The changed-on-disk banner stays in view above the scrolling column: the person may be
                    // typing far below the top of the page when a run writes the file. One structure whether it
                    // shows or not, so its coming does not rebuild the text area being typed into.
                    BriefingPageColumns {
                        if editor.status == .changedOnDisk {
                            changedOnDiskBanner(path, editor: editor)
                                .padding(.top, 22)
                        }
                    } main: {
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

    /// The Knowledge Base's changed-on-disk banner, in line with the column: none of the inset a full-width
    /// note column gives it.
    private func changedOnDiskBanner(_ path: String, editor: MeetingFileEditor) -> some View {
        KBEditorView.changedOnDiskBanner(
            name: URL(fileURLWithPath: path).lastPathComponent, horizontalInset: 0,
            saveMine: { Task { await editor.resolve(.overwrite) } },
            reload: reloadFromDisk)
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
                PrepPartView(heading: part.heading, pieces: part.pieces, index: part.index,
                             editable: !editor.isReadOnly, editing: editor.editing == .part(part.index),
                             isCurrent: cursor == Self.partStop(part.id), focusRequest: partFocusRequest,
                             areas: textAreas, keyMove: cursorKeyMove, boxText: boxText,
                             current: {
                                 editor.file.prep.indices.contains(part.index)
                                     ? editor.file.prep[part.index].body : boxText
                             },
                             onBeginEdit: {
                                 guard editor.file.prep.indices.contains(part.index) else { return }
                                 cursor = Self.partStop(part.id)
                                 beginPart(editor.file.prep[part.index])
                             },
                             onEdit: typedInPart,
                             onEndEdit: { reason in partEnded(part.index, reason) },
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
                MeetingTextEditor(style: .notes, text: text, current: { editor.file.notes },
                                  editing: { editor.editing == .notes },
                                  placeholder: "Write notes during or after the meeting\u{2026}",
                                  identifier: Self.notesEditorID, label: "Notes",
                                  focusRequest: notesFocusRequest, areas: textAreas,
                                  onEdit: typedInNotes, onFocus: notesFocused,
                                  onEscape: notesEnded, onClickAway: notesEnded)
                    .dsCursorRing(cursor == Self.notesStop, cornerRadius: 10, outset: 1)
                    .background { MeetingScrollTarget(isCurrent: cursor == Self.notesStop, keyMove: cursorKeyMove) }
                Text(Self.notesLine(editor.status, notesEmpty: text.isEmpty, editedHere: editedHere))
                    .font(DS.font(.caption))
                    .foregroundStyle(editor.status == .changedOnDisk ? DS.Status.warn : DS.Ink.p3)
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
                openOnKnowledgeBasePage(path)
            }
        }
    }
}

#if DEBUG
/// Test seams of the meeting page, set by tests only: how long it waits after the last keystroke before saving,
/// a Prep part (an index into `editor.file.prep`) whose box opens once the file is read, as a double-click
/// would open it, and how long a box's close waits (nil: a double-click's interval), so a test that races the
/// close is not bound to the system setting and the machine's load.
struct MeetingPageSeams {
    var saveIdle: Duration = .seconds(2)
    var startsEditingPart: Int?
    var closeDelay: TimeInterval?
}

extension EnvironmentValues {
    @Entry var meetingPageSeams = MeetingPageSeams()
}
#endif
