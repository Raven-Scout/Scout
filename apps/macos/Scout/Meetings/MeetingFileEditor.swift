import Foundation
import Observation

/// Edits one meeting file's Prep parts and Notes and saves them as you type, through the knowledge base's writer
/// (`KnowledgeBaseFileWriter.save`) with the Knowledge Base page's rules: one save at a time, a save refused when
/// the file on disk is no longer the text it was typed against, unsaved text held in `KBDraftStore` so Quit asks.
///
/// The editor owns `text` and at most one edit session (`MeetingFile.PartEdit` or `MeetingFile.NotesEdit`) on
/// it, so a session can never be stale: every keystroke goes through the open session to `text`. A save does not
/// change `text`, so it leaves the session open. Only `load`, `reload`, `checkDisk` and `resolve(.reload)` replace
/// `text` from outside, and each closes the open session first.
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

    /// The live box: a Prep part, by its lines when the edit opened, or the Notes.
    enum Editing: Equatable {
        case part(lines: Range<Int>)
        case notes
    }

    private enum Session {
        case part(MeetingFile.PartEdit)
        case notes(MeetingFile.NotesEdit)
    }

    /// Shown when the open session refuses a change, which it should never do for the text the editor owns.
    nonisolated static let refusedMessage = "This change can't go into the meeting file as typed. Open the box again to go on."

    let fileURL: URL
    private let label: String
    private let writer: KnowledgeBaseFileWriter
    private let drafts: KBDraftStore
    private let idle: Duration
    private let sleep: @Sendable (Duration) async throws -> Void

    private(set) var text = ""
    /// Reparsed on load and on `endEdit`, never per keystroke (see the type's comment).
    private(set) var file = MeetingFile(text: "")
    private(set) var status: Status = .loading
    private(set) var editing: Editing?
    /// Called with each save's change, for the page's undo (`VaultUndoController.register`).
    @ObservationIgnored var onSaved: ((VaultChange?) -> Void)?

    /// The text as last loaded or saved.
    private var savedText = ""
    /// Disk contents the writer's conflict guard compares against (nil: the file was missing at load).
    private var baseline: String?
    /// Disk mtime at load or the last save: the cheap trigger for `checkDisk`.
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
        self.fileURL = fileURL
        self.label = label
        self.writer = writer
        self.drafts = drafts
        self.idle = idle
        self.sleep = sleep
    }

    var isDirty: Bool { currentDraft.isDirty }
    var isReadOnly: Bool { file.isReadOnly }

    private var currentDraft: KBDraft {
        KBDraft(text: text, originalText: savedText, baselineContents: baseline, baselineDate: baselineDate)
    }

    // MARK: - Loading

    /// Reads the file; a held draft for it (`KBDraftStore`) wins, with its baseline, as on the Knowledge Base page.
    func load() {
        replaceText(stashed: drafts.draft(for: fileURL))
    }

    /// Flushes, then reads the file again. With `changedOnDisk` it drops the unsaved text (the page asks first).
    /// When the flush does not land (a failed write, or a run wrote meanwhile) the text is kept and the status
    /// says why.
    func reload() async {
        if status != .changedOnDisk {
            await flush()
            guard !isDirty, status != .changedOnDisk else { return }
        }
        drop()
    }

    /// Drops the unsaved text and reads the file.
    private func drop() {
        cancelIdle()
        saveWanted = false
        drafts.discard(for: fileURL)
        replaceText(stashed: nil)
    }

    /// Closes any open edit, then takes `stashed` (when dirty) or the file on disk.
    private func replaceText(stashed: KBDraft?) {
        closeSession()
        cancelIdle()
        unreadable = false
        let exists = FileManager.default.fileExists(atPath: fileURL.path)
        let diskText = try? String(contentsOf: fileURL, encoding: .utf8)
        let diskDate = GuardedFileWrite.fsModificationDate(fileURL)
        // A missing file is missing even under a held draft: the draft stays in the store (Quit still asks)
        // rather than recreate a file a run removed.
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
            if restored {
                // A held draft may predate a run's write: say so now, else save it.
                checkDisk()
                if status != .changedOnDisk { scheduleSave() }
            }
        }
    }

    private func set(_ draft: KBDraft) {
        text = draft.text
        savedText = draft.originalText
        baseline = draft.baselineContents
        baselineDate = draft.baselineDate
        file = MeetingFile(text: text)
    }

    // MARK: - Editing

    /// Ends any open edit, then opens one on `part` of the current text. False (nothing opened) while loading,
    /// missing or changed on disk, for a read-only file, or when the part is not one of the text's Prep parts.
    func beginEdit(of part: MeetingFile.PrepPart) -> Bool {
        endEdit()
        guard canOpen, let edit = MeetingFile.PartEdit(part: part, in: text) else { return false }
        session = .part(edit)
        editing = .part(lines: part.lines)
        return true
    }

    /// Ends any open edit, then opens one on the Notes. False as for `beginEdit(of:)`.
    func beginNotesEdit() -> Bool {
        endEdit()
        guard canOpen, let edit = MeetingFile.NotesEdit.open(in: text) else { return false }
        session = .notes(edit)
        editing = .notes
        return true
    }

    private var canOpen: Bool {
        switch status {
        case .loading, .missing, .changedOnDisk: return false
        default: return !unreadable && !file.isReadOnly
        }
    }

    /// The open box's whole body, as typed: written through the open session into `text`, mirrored into the
    /// draft store, and the idle wait starts again. Does nothing with no open edit. When the session refuses the
    /// body (it should not: the editor owns the text it is valid for), the edit ends, the text stays as it was,
    /// and the status says so; the change is never put anywhere else.
    func type(_ body: String) {
        guard let session else { return }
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
            file = MeetingFile(text: text)
            status = .failed(Self.refusedMessage)
            return
        }
        text = written
        drafts.update(currentDraft, for: fileURL)
        if status != .changedOnDisk { scheduleSave() }
    }

    /// An editor closed: reparse, then save now.
    func endEdit() {
        guard session != nil else { return }
        closeSession()
        file = MeetingFile(text: text)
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

    /// The idle wait and any save it started are done. For tests, which open the idle wait by hand.
    func settled() async {
        while idleTask != nil || saveTask != nil {
            await idleTask?.value
            await waitForSave()
        }
    }

    private func waitForSave() async {
        while let task = saveTask { await task.value }
    }

    private func scheduleSave() {
        cancelIdle()
        if saveTask == nil { status = .pending }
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
        guard isDirty, !unreadable else { return }
        switch status {
        case .loading, .missing, .changedOnDisk: return
        default: break
        }
        guard saveTask == nil else { saveWanted = true; return }
        performSave(baseline: baseline)
    }

    private func performSave(baseline captured: String?) {
        let contents = text
        status = .saving
        saveTask = Task { [self, writer, fileURL, label] in
            do {
                let change = try await writer.save(fileURL: fileURL, contents: contents,
                                                   baselineContents: captured, label: label)
                markSaved(contents)
                onSaved?(change)
            } catch KBWriterError.conflict {
                cancelIdle()
                saveWanted = false
                status = .changedOnDisk
            } catch {
                // A commit failure means the file itself was written.
                if case KBWriterError.commitFailed = error { markSaved(contents) }
                saveWanted = false
                status = .failed(KBWriterError.message(for: error))
            }
            saveTask = nil
            if saveWanted {
                saveWanted = false
                save()
            }
        }
    }

    private func markSaved(_ contents: String) {
        savedText = contents
        baseline = contents
        baselineDate = GuardedFileWrite.fsModificationDate(fileURL)
        drafts.update(currentDraft, for: fileURL)
        status = isDirty ? .pending : .saved
    }

    // MARK: - Changes on disk

    /// The Knowledge Base page's check (`KBEditorView.externalChange`): the mtime moved and the text differs ->
    /// clean: reload; dirty: `changedOnDisk`. A missing file that appeared is loaded.
    func checkDisk() {
        guard saveTask == nil else { return }
        switch status {
        case .loading: return
        case .missing:
            if FileManager.default.fileExists(atPath: fileURL.path) { replaceText(stashed: nil) }
            return
        default: break
        }
        guard FileManager.default.fileExists(atPath: fileURL.path) else { return }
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

    /// `.overwrite`: save against what is on disk now; `.keepEditing`: stay `changedOnDisk`; `.reload`: drop the
    /// unsaved text and load.
    func resolve(_ choice: KBEditorView.ConflictChoice) async {
        switch choice {
        case .overwrite:
            cancelIdle()
            await waitForSave()
            guard isDirty else { status = .saved; return }
            performSave(baseline: try? String(contentsOf: fileURL, encoding: .utf8))
            await waitForSave()
        case .keepEditing:
            break
        case .reload:
            await waitForSave()
            drop()
        }
    }
}
