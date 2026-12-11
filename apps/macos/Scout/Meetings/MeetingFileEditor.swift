import Foundation
import Observation

/// Edits one meeting file's Prep parts and Notes and saves them as you type, through the knowledge base's writer
/// (`KnowledgeBaseFileWriter.save`) with the Knowledge Base page's rules: one save at a time, a save refused when
/// the file on disk is no longer the text it was typed against, unsaved text held in `KBDraftStore` so Quit asks.
///
/// The editor owns `text` and at most one edit session (`MeetingFile.PartEdit` or `MeetingFile.NotesEdit`) on
/// it, so a session can never be stale: every keystroke goes through the open session to `text`. A save does not
/// change `text`, so it leaves the session open. Only `load`, `reload`, `checkDisk` and `resolve(.reload)` replace
/// `text` from outside, and each closes the open session first (`editing` becomes nil).
///
/// While no edit is open, `file` is always `MeetingFile(text: text)`. While one is open, `file` is what it was
/// when the edit opened: the page keeps the live box where the edit opened (`editing`) and the other parts where
/// they were, and nothing is reparsed per keystroke.
@MainActor @Observable
final class MeetingFileEditor {
    enum Status: Equatable {
        case loading, missing, saved
        /// Typed, waiting for the idle time.
        case pending
        case saving
        /// A run wrote the file under unsaved text, or a save was refused as a conflict. Saves stop until
        /// `resolve`; an open edit still takes what is typed (held as a draft), so nothing typed is dropped.
        case changedOnDisk
        /// `KBWriterError.message(for:)`. A commit failure counts as written: the text is marked saved.
        case failed(String)
    }

    /// The live box: the Prep part at this index of `file.prep` (the parse the edit opened on), or the Notes.
    enum Editing: Equatable {
        case part(Int)
        case notes
    }

    private enum Session {
        case part(MeetingFile.PartEdit)
        case notes(MeetingFile.NotesEdit)
    }

    /// Why the open box was closed without taking a change. The model refuses a change for one reason that is
    /// not a stale text: a body that would leave a `---` line first in the file, which would turn the text
    /// below it into hidden frontmatter.
    nonisolated static let refusedNotice = "A meeting file cannot start with a line of three dashes."
    /// The part the page drew is not in the file any more (text typed into the box above moved or removed it,
    /// or a run rewrote the file).
    nonisolated static let partChangedNotice = "That section changed. Try again."

    /// The file, symlinks resolved as the Knowledge Base tree's URLs are, so both pages key one draft per file.
    let fileURL: URL
    private let label: String
    private let writer: KnowledgeBaseFileWriter
    private let drafts: KBDraftStore
    private let idle: Duration
    private let sleep: @Sendable (Duration) async throws -> Void

    private(set) var text = ""
    /// Reparsed on load and on `endEdit`, never per keystroke (see the type's comment).
    private(set) var file = MeetingFile(text: "")
    /// The line count of the text `file` was parsed from.
    @ObservationIgnored private var parsedLineCount = 1
    private(set) var status: Status = .loading
    private(set) var editing: Editing?
    /// A change the open box could not take (`refusedNotice`), or a part that could not be opened
    /// (`partChangedNotice`); cleared by the next change taken, the next edit that opens, `load` and `reload`.
    /// Apart from `status`, so a save landing meanwhile does not wipe it.
    private(set) var notice: String?
    /// Called with each save's change, for the page's undo (`VaultUndoController.register`).
    @ObservationIgnored var onSaved: ((VaultChange?) -> Void)?

    /// The text as last loaded or saved.
    private var savedText = ""
    /// Disk contents the writer's conflict guard compares against (nil: the file was missing at load).
    private var baseline: String?
    /// Disk mtime at load: the cheap trigger for `checkDisk`. Nil after a save (a run may write between our
    /// write and reading the mtime), so the next check compares the content.
    private var baselineDate: Date?
    /// The file exists but could not be read: nothing opens, so nothing can be saved over it.
    private var unreadable = false
    @ObservationIgnored private var session: Session?
    @ObservationIgnored private var idleTask: Task<Void, Never>?
    @ObservationIgnored private var idleGeneration = 0
    @ObservationIgnored private var saveTask: Task<Void, Never>?
    /// A save was asked for while one was in flight: save again when it lands.
    @ObservationIgnored private var saveWanted = false

    /// `label` names the commit: "platform-standup/2026-12-08" commits as "app: edit platform-standup/2026-12-08"
    /// (`KnowledgeBaseFileWriter.performSave`).
    init(fileURL: URL, label: String, writer: KnowledgeBaseFileWriter, drafts: KBDraftStore,
         idle: Duration = .seconds(2),
         sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) }) {
        self.fileURL = fileURL.resolvingSymlinksInPath()
        self.label = label
        self.writer = writer
        self.drafts = drafts
        self.idle = idle
        self.sleep = sleep
    }

    /// Unsaved text: typed and not saved, or a held draft for a file that is missing.
    var isDirty: Bool { holdsUnshownDraft || currentDraft.isDirty }

    /// The file is missing and the store holds an unsaved draft for it that this editor has not shown.
    private var holdsUnshownDraft: Bool {
        status == .missing && drafts.draft(for: fileURL)?.isDirty == true
    }
    var isReadOnly: Bool { file.isReadOnly }

    private var currentDraft: KBDraft {
        KBDraft(text: text, originalText: savedText, baselineContents: baseline, baselineDate: baselineDate)
    }

    // MARK: - Loading

    /// Reads the file; a held draft for it (`KBDraftStore`) wins, with its baseline, as on the Knowledge Base
    /// page. A held draft typed against other text than the disk has now loads as `changedOnDisk`.
    func load() {
        replaceText(stashed: drafts.draft(for: fileURL))
    }

    /// Flushes, then reads the file again. With `changedOnDisk` it drops the unsaved text (the page asks first).
    /// When the flush does not land (a failed write, a run wrote meanwhile, the file is missing under a held
    /// draft) the text is kept and the status says why.
    func reload() async {
        notice = nil
        // Missing: whatever is on disk now (and a held draft, which wins) is what there is to read.
        if status == .missing { load(); return }
        if status != .changedOnDisk {
            await flush()
            guard !isDirty, status != .changedOnDisk else { return }
        }
        drop()
    }

    /// Drops the unsaved text and reads the file. A draft the editor never showed stays in the store.
    private func drop() {
        cancelIdle()
        saveWanted = false
        if holdsUnshownDraft { load(); return }
        drafts.discard(for: fileURL)
        replaceText(stashed: nil)
    }

    /// Closes any open edit, then takes `stashed` (when dirty) or the file on disk.
    private func replaceText(stashed: KBDraft?) {
        closeSession()
        cancelIdle()
        unreadable = false
        notice = nil
        let exists = FileManager.default.fileExists(atPath: fileURL.path)
        let diskText = try? String(contentsOf: fileURL, encoding: .utf8)
        let diskDate = GuardedFileWrite.fsModificationDate(fileURL)
        // A missing file is missing even under a held draft: the draft stays in the store (Quit still asks, and
        // it loads when the file is back) rather than recreate a file a run removed.
        guard exists else {
            set(KBDraft.fromDisk(nil, date: nil))
            status = .missing
            return
        }
        switch KBEditorView.resolveLoad(diskText: diskText, fileExists: exists, diskDate: diskDate, stashed: stashed) {
        case .unreadable:
            set(KBDraft.fromDisk(nil, date: diskDate))
            unreadable = true
            status = .failed("\(fileURL.lastPathComponent) couldn't be read.")
        case .editing(let loaded, let restored):
            set(loaded)
            status = .saved
            guard restored else { return }
            // A held draft may predate a run's write: compare the content, not only the mtime.
            if !Self.sameBytes(diskText, loaded.baselineContents) {
                status = .changedOnDisk
            } else {
                baselineDate = diskDate
                scheduleSave()
            }
        }
    }

    private static func sameBytes(_ one: String?, _ other: String?) -> Bool {
        guard let one, let other else { return one == nil && other == nil }
        return one.utf8.elementsEqual(other.utf8)
    }

    private func set(_ draft: KBDraft) {
        text = draft.text
        savedText = draft.originalText
        baseline = draft.baselineContents
        baselineDate = draft.baselineDate
        reparse()
    }

    // MARK: - Editing

    /// Opens an edit on `part`, the Prep part the page drew from `file`. While an edit is open, `file` is the
    /// parse the edit opened on, and the new text differs from it only inside the open box's lines; so `part`
    /// keeps its lines when it ends at or before the open box and moves by the change in the file's line count
    /// when it starts at or after it. After ending the open edit (which reparses `file`), exactly the part with
    /// those lines and `part`'s heading and body, byte for byte, opens. With no edit open, `part` must be one of
    /// `file.prep`, lines included. Otherwise nothing opens and `notice` is `partChangedNotice`: a click taken
    /// before the file changed is refused, never moved to another part.
    ///
    /// On true, the page fills the box from `file.prep[index]` (`editing`), never from its own copy of `part`.
    /// False with no notice while loading, missing or changed on disk, and for a read-only file. Asked for the
    /// part already open, it stays open and the answer is true.
    func beginEdit(of part: MeetingFile.PrepPart) -> Bool {
        if case .part(let open) = editing, file.prep.indices.contains(open), Self.identical(file.prep[open], part) {
            notice = nil
            return true
        }
        let target = linesAfterTheEdit(of: part)
        endEdit()
        guard canOpen else { return false }
        guard let target,
              let index = file.prep.firstIndex(where: { $0.lines == target && Self.same($0, part) }),
              let edit = MeetingFile.PartEdit(part: file.prep[index], in: text) else {
            notice = Self.partChangedNotice
            return false
        }
        session = .part(edit)
        editing = .part(index)
        notice = nil
        return true
    }

    /// Where `part`, a part of `file`, is once the open edit's text is parsed; nil when it is not a part of
    /// `file` or lies inside the open box.
    private func linesAfterTheEdit(of part: MeetingFile.PrepPart) -> Range<Int>? {
        guard file.prep.contains(where: { Self.identical($0, part) }) else { return nil }
        let open: Range<Int>?
        switch editing {
        case nil: return part.lines
        case .part(let index)?: open = file.prep.indices.contains(index) ? file.prep[index].lines : nil
        case .notes?: open = file.notesLines
        }
        guard let open else { return part.lines }
        if part.lines.upperBound <= open.lowerBound { return part.lines }
        guard part.lines.lowerBound >= open.upperBound else { return nil }
        let delta = Self.lineCount(text) - parsedLineCount
        return (part.lines.lowerBound + delta)..<(part.lines.upperBound + delta)
    }

    /// The same part, wherever its lines are: heading and body, byte for byte.
    private static func same(_ one: MeetingFile.PrepPart, _ other: MeetingFile.PrepPart) -> Bool {
        sameBytes(one.heading, other.heading) && sameBytes(one.body, other.body)
    }

    /// The same part at the same lines.
    private static func identical(_ one: MeetingFile.PrepPart, _ other: MeetingFile.PrepPart) -> Bool {
        one.lines == other.lines && same(one, other)
    }

    /// Lines as `MeetingFile` splits them (on "\n").
    private static func lineCount(_ text: String) -> Int {
        text.utf8.reduce(1) { $1 == 10 ? $0 + 1 : $0 }
    }

    private func reparse() {
        file = MeetingFile(text: text)
        parsedLineCount = Self.lineCount(text)
    }

    /// Ends any open edit, then opens one on the Notes. False while loading, missing or changed on disk, and for
    /// a read-only file.
    func beginNotesEdit() -> Bool {
        endEdit()
        guard canOpen, let edit = MeetingFile.NotesEdit.open(in: text) else { return false }
        session = .notes(edit)
        editing = .notes
        notice = nil
        return true
    }

    private var canOpen: Bool {
        switch status {
        case .loading, .missing, .changedOnDisk: return false
        default: return !unreadable && !file.isReadOnly
        }
    }

    /// The open box's whole body, as typed: written through the open session into `text`, mirrored into the
    /// draft store, and the idle wait starts again. Returns whether the text was taken. False with no open edit
    /// (a reload closed it: `editing` is nil), and when the session refuses the body: then the edit ends, the
    /// text stays as it was, `notice` says why, and the change is never put anywhere else.
    @discardableResult
    func type(_ body: String) -> Bool {
        guard let session else { return false }
        let written: String?
        switch session {
        case .part(var edit):
            written = edit.write(body, into: text)
            self.session = .part(edit)
        case .notes(var edit):
            written = edit.write(body, into: text)
            self.session = .notes(edit)
        }
        guard let written else {
            closeSession()
            reparse()
            notice = Self.refusedNotice
            return false
        }
        notice = nil
        text = written
        drafts.update(currentDraft, for: fileURL)
        if status != .changedOnDisk { scheduleSave() }
        return true
    }

    /// An editor closed: reparse, then save now.
    func endEdit() {
        guard session != nil else { return }
        closeSession()
        reparse()
        cancelIdle()
        save()
    }

    private func closeSession() {
        session = nil
        editing = nil
    }

    // MARK: - Saving

    /// Saves now when dirty, and returns when the save is done (Back and the page going call it).
    func flush() async {
        cancelIdle()
        await waitForSave()
        save()
        await waitForSave()
    }

    #if DEBUG
    /// The idle wait and any save it started are done. For tests, which open the idle wait by hand.
    func settled() async {
        while idleTask != nil || saveTask != nil {
            await idleTask?.value
            await waitForSave()
        }
    }
    #endif

    private func waitForSave() async {
        while let task = saveTask { await task.value }
    }

    /// Starts the idle wait again. `showPending` false keeps a failure on show while a retry waits.
    private func scheduleSave(showPending: Bool = true) {
        cancelIdle()
        if showPending, saveTask == nil { status = .pending }
        idleGeneration += 1
        let generation = idleGeneration
        let sleep = sleep, idle = idle
        idleTask = Task { [weak self] in
            let slept: Bool
            do { try await sleep(idle); slept = !Task.isCancelled } catch { slept = false }
            guard let self, generation == self.idleGeneration else { return }
            self.idleTask = nil
            if slept { self.save() }
        }
    }

    private func cancelIdle() {
        idleTask?.cancel()
        idleTask = nil
        idleGeneration += 1
    }

    /// One save at a time; asked for during one, it runs after it. Nothing is saved while the file is missing
    /// or changed on disk.
    private func save() {
        guard currentDraft.isDirty, !unreadable else { return }
        switch status {
        case .loading, .missing, .changedOnDisk: return
        default: break
        }
        guard saveTask == nil else { saveWanted = true; return }
        performSave(baseline: baseline)
    }

    /// `overwrite`: the user chose to write over what is on disk, so a file a run removed comes back.
    private func performSave(baseline captured: String?, overwrite: Bool = false) {
        let contents = text
        status = .saving
        saveTask = Task { [self, writer, fileURL, label] in
            var failure: String?
            do {
                let change = try await writer.save(fileURL: fileURL, contents: contents,
                                                   baselineContents: captured, label: label,
                                                   missingIsConflict: !overwrite)
                markSaved(contents)
                onSaved?(change)
            } catch KBWriterError.conflict {
                cancelIdle()
                saveWanted = false
                status = .changedOnDisk
            } catch {
                // A commit failure means the file itself was written.
                if case KBWriterError.commitFailed = error { markSaved(contents) }
                failure = KBWriterError.message(for: error)
                status = .failed(failure ?? "")
            }
            saveTask = nil
            if failure != nil {
                // Text typed during the failed save is still saved, after the idle time (a failure is not
                // retried in a loop), and the failure stays on show meanwhile.
                let newer = saveWanted || idleTask != nil
                saveWanted = false
                if newer && currentDraft.isDirty && !contents.utf8.elementsEqual(text.utf8) {
                    scheduleSave(showPending: false)
                }
            } else if saveWanted {
                saveWanted = false
                save()
            }
        }
    }

    private func markSaved(_ contents: String) {
        savedText = contents
        baseline = contents
        baselineDate = nil
        drafts.update(currentDraft, for: fileURL)
        status = currentDraft.isDirty ? .pending : .saved
    }

    // MARK: - Changes on disk

    /// The Knowledge Base page's check (`KBEditorView.externalChange`): the mtime moved and the text differs ->
    /// clean: reload; dirty: `changedOnDisk`. A missing file that is back loads as `load()` does. A file a run
    /// removed: clean, `missing`; dirty, `changedOnDisk` (text and draft kept; `.overwrite` writes it back,
    /// `.reload` goes to `missing`).
    func checkDisk() {
        guard saveTask == nil else { return }
        switch status {
        case .loading: return
        case .missing:
            if FileManager.default.fileExists(atPath: fileURL.path) { load() }
            return
        default: break
        }
        guard FileManager.default.fileExists(atPath: fileURL.path) else {
            if isDirty {
                cancelIdle()
                status = .changedOnDisk
            } else {
                replaceText(stashed: nil)
            }
            return
        }
        if unreadable {
            if (try? String(contentsOf: fileURL, encoding: .utf8)) != nil { replaceText(stashed: nil) }
            return
        }
        let url = fileURL
        switch KBEditorView.externalChange(isDirty: isDirty, baselineDate: baselineDate,
                                           currentDate: GuardedFileWrite.fsModificationDate(url),
                                           baselineContents: baseline,
                                           diskText: { try? String(contentsOf: url, encoding: .utf8) }) {
        case .none: break
        case .sameContent(let date): baselineDate = date
        case .reload: replaceText(stashed: nil)
        case .conflict:
            cancelIdle()
            status = .changedOnDisk
        }
    }

    /// `.overwrite`: save the text against what is on disk now; `.keepEditing`: stay `changedOnDisk`;
    /// `.reload`: drop the unsaved text and load.
    func resolve(_ choice: KBEditorView.ConflictChoice) async {
        switch choice {
        case .overwrite:
            guard status == .changedOnDisk else { return }
            cancelIdle()
            await waitForSave()
            performSave(baseline: try? String(contentsOf: fileURL, encoding: .utf8), overwrite: true)
            await waitForSave()
        case .keepEditing:
            break
        case .reload:
            await waitForSave()
            drop()
        }
    }
}
