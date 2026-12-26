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
    /// How long nothing is typed before what an open edit wrote is committed (`commitIdle`).
    private let commitIdle: Duration
    private let commitSleep: @Sendable (Duration) async throws -> Void

    private(set) var text = ""
    /// Reparsed on load and on `endEdit`, never per keystroke (see the type's comment).
    private(set) var file = MeetingFile(text: "")
    /// The text `file` was parsed from.
    @ObservationIgnored private var parsedText = ""
    private(set) var status: Status = .loading
    private(set) var editing: Editing?
    /// A change the open box could not take (`refusedNotice`), or a part that could not be opened
    /// (`partChangedNotice`); cleared by the next change taken, the next edit that opens, `load` and `reload`.
    /// Apart from `status`, so a save landing meanwhile does not wipe it.
    private(set) var notice: String?
    /// How the last save ended, for the page's undo step (`saveSettled`).
    enum SaveOutcome: Equatable {
        /// The file was written (its commit may have failed: a written file is a step).
        case written
        /// A run wrote the file first; nothing was written.
        case conflict
        /// The write failed.
        case failed
    }
    @ObservationIgnored private(set) var lastSaveOutcome: SaveOutcome?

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
    /// A save wrote the file without committing it (an edit was open): the edit's end, a flush or the commit wait
    /// (`commitIdle` without typing) commits it, while the file still holds `written`.
    @ObservationIgnored private var uncommitted = false
    /// The bytes the last uncommitted write put in the file: the commit is made only while the file still holds
    /// exactly these (`KnowledgeBaseFileWriter.commit(fileURL:label:written:)`).
    @ObservationIgnored private var written: String?
    /// Commits what an open edit wrote once nothing has been typed for `commitIdle`.
    @ObservationIgnored private var commitTask: Task<Void, Never>?
    /// The last commit of what this editor wrote failed; cleared by the next commit that lands or is skipped.
    @ObservationIgnored private(set) var commitFailed = false
    /// An edit ended, or a flush asked: the next save commits, or, with nothing to save, a commit runs alone.
    @ObservationIgnored private var commitWanted = false

    /// `label` names the commit: "platform-standup/2026-12-08" commits as "app: edit platform-standup/2026-12-08"
    /// (`KnowledgeBaseFileWriter.performSave`).
    /// `commitIdle`: while an edit stays open, what it wrote is committed once nothing has been typed for this
    /// long, so a burst of note-taking is one commit and the vault is not left dirty for a whole meeting.
    init(fileURL: URL, label: String, writer: KnowledgeBaseFileWriter, drafts: KBDraftStore,
         idle: Duration = .seconds(2),
         sleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) },
         commitIdle: Duration = .seconds(30),
         commitSleep: @escaping @Sendable (Duration) async throws -> Void = { try await Task.sleep(for: $0) }) {
        self.fileURL = fileURL.resolvingSymlinksInPath()
        self.label = label
        self.writer = writer
        self.drafts = drafts
        self.idle = idle
        self.sleep = sleep
        self.commitIdle = commitIdle
        self.commitSleep = commitSleep
    }

    /// Written text whose commit is still to be made (or failed): Quit says it is saved, not lost.
    var hasUncommittedWrite: Bool { uncommitted }

    /// The text is in the file and not committed yet: a write whose commit failed or waits for the edit's end, or
    /// a save whose write landed while its commit is still under way (a held git; Quit's bound can pass between
    /// the two). Quit lists such a file as kept, not discarded.
    var hasTextOnDiskUncommitted: Bool {
        guard isDirty else { return uncommitted }
        guard !holdsUnshownDraft, uncommitted || saveTask != nil,
              let disk = try? Data(contentsOf: fileURL) else { return false }
        return KnowledgeBaseFileWriter.bytes(disk, match: text)
    }

    /// Unsaved text: typed and not saved, or a held draft for a file that is missing.
    var isDirty: Bool { holdsUnshownDraft || currentDraft.isDirty }

    /// The file is missing and the store holds an unsaved draft for it that this editor has not shown.
    private var holdsUnshownDraft: Bool {
        status == .missing && drafts.draft(for: fileURL)?.isDirty == true
    }
    var isReadOnly: Bool { file.isReadOnly }

    /// Unsaved text, or a save under way: Quit flushes the editor before it asks (`MeetingEditors.flushAll`).
    var needsFlush: Bool { isDirty || saveTask != nil || idleTask != nil || uncommitted }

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
        } else {
            await commitWritten()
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
        switch Self.resolveLoad(diskText: diskText, fileExists: exists, diskDate: diskDate, stashed: stashed) {
        case .unreadable:
            set(KBDraft.fromDisk(nil, date: diskDate))
            unreadable = true
            status = .failed("\(fileURL.lastPathComponent) couldn't be read.")
        case .editing(let loaded, let restored):
            set(loaded)
            status = .saved
            // A held draft the disk already has, byte for byte, is saved: it is let go of.
            if !restored, stashed?.isDirty == true { drafts.update(currentDraft, for: fileURL) }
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

    /// What the editor opens with.
    enum LoadResult: Equatable {
        case editing(KBDraft, restored: Bool)
        case unreadable
    }

    /// An unsaved draft for this file wins over disk (it keeps the baseline it was typed against, so saving still
    /// detects an external change). A file that exists but can't be read is never shown as an empty document. A
    /// draft whose text is the disk's, byte for byte, is saved already (the editor that held it saved it, or is
    /// saving it): disk wins, clean. Pure, so tests can pin the rules.
    static func resolveLoad(diskText: String?, fileExists: Bool, diskDate: Date?,
                            stashed: KBDraft?) -> LoadResult {
        if let stashed, stashed.isDirty, !sameBytes(diskText, stashed.text) {
            return .editing(stashed, restored: true)
        }
        if diskText == nil && fileExists { return .unreadable }
        return .editing(.fromDisk(diskText, date: diskDate), restored: false)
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
    /// parse the edit opened on, so `part` is mapped to the text as it is now by comparing the two texts line by
    /// line (`linesNow`): unchanged lines above it keep it where it was, unchanged lines below it move it by the
    /// change in the file's line count, wherever the change is (the open box, or a `## Notes` section the Notes
    /// box created above or below Prep). After ending the open edit (which reparses `file`), exactly the part
    /// with those lines and `part`'s heading and body, byte for byte, opens. Otherwise nothing opens and `notice`
    /// is `partChangedNotice`: a click taken before the file changed is refused, never moved to another part.
    ///
    /// On true, the page fills the box from `file.prep[index]` (`editing`), never from its own copy of `part`.
    /// False with no notice while loading, missing or changed on disk, and for a read-only file. Asked for the
    /// part already open, it stays open and the answer is true.
    func beginEdit(of part: MeetingFile.PrepPart) -> Bool {
        if case .part(let open) = editing, file.prep.indices.contains(open), Self.identical(file.prep[open], part) {
            notice = nil
            return true
        }
        let target = linesNow(of: part)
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

    /// Where `part`, a part of `file`, is in `text`; nil when it is not a part of `file` or cannot be placed.
    /// The lines that are the same at the start of both texts, and those the same at their end, are unchanged.
    /// A part among the first keeps its lines, one among the last moves by the change in the line count, and
    /// one that is neither touches the change. A part with no text is placed by its heading, the line above it.
    private func linesNow(of part: MeetingFile.PrepPart) -> Range<Int>? {
        guard file.prep.contains(where: { Self.identical($0, part) }) else { return nil }
        let old = Self.lines(parsedText), new = Self.lines(text)
        let limit = min(old.count, new.count)
        var top = 0, bottom = 0
        while top < limit, old[top].elementsEqual(new[top]) { top += 1 }
        while bottom < limit, old[old.count - 1 - bottom].elementsEqual(new[new.count - 1 - bottom]) { bottom += 1 }
        let delta = new.count - old.count
        let needed = part.lines.isEmpty ? max(part.lines.lowerBound - 1, 0)..<part.lines.lowerBound : part.lines
        let kept = needed.upperBound <= top, moved = needed.lowerBound >= old.count - bottom
        // Repeated lines can put a part in both runs. With a shift it is then one of two equal stretches of
        // the new text and nothing here says which, so it is refused; any part in one run only has one place.
        if kept, moved, delta != 0 { return nil }
        if kept { return part.lines }
        guard moved else { return nil }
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

    /// Lines as `MeetingFile` splits them (on "\n"), as bytes.
    private static func lines(_ text: String) -> [Substring.UTF8View] {
        text.utf8.split(separator: 10, omittingEmptySubsequences: false)
    }

    private func reparse() {
        file = MeetingFile(text: text)
        parsedText = text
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
            // The edit ends here: what it wrote is committed, as at any other end.
            closeSession()
            reparse()
            notice = Self.refusedNotice
            cancelIdle()
            commitWanted = true
            save()
            return false
        }
        notice = nil
        text = written
        drafts.update(currentDraft, for: fileURL)
        if status != .changedOnDisk { scheduleSave() }
        scheduleCommit()
        return true
    }

    /// An editor closed: reparse, then save now, and commit what the edit wrote.
    func endEdit() {
        guard session != nil else { return }
        closeSession()
        reparse()
        cancelIdle()
        commitWanted = true
        save()
    }

    private func closeSession() {
        session = nil
        editing = nil
    }

    // MARK: - Saving

    /// Saves now when dirty, commits what was written and not committed yet, and returns when both are done
    /// (Back, the page or the app going, Open in Knowledge Base and Reload call it). An open edit stays open.
    func flush() async {
        cancelIdle()
        await waitForSave()
        commitWanted = true
        save()
        await waitForSave()
    }

    /// Flushes `editors`, one after another, and returns when they are done or after `limit`, whichever is
    /// first (the saves go on after it). For Quit and Open in Knowledge Base, which must not wait on a git that
    /// hangs.
    static func flush(_ editors: [MeetingFileEditor], within limit: Duration) async {
        guard !editors.isEmpty else { return }
        let once = Once()
        await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
            once.continuation = done
            Task { @MainActor in
                for editor in editors { await editor.flush() }
                once.finish()
            }
            Task { @MainActor in
                try? await Task.sleep(for: limit)
                once.finish()
            }
        }
    }

    /// Resumes a wait once, by whichever of its two ends comes first.
    @MainActor private final class Once {
        var continuation: CheckedContinuation<Void, Never>?
        func finish() {
            continuation?.resume()
            continuation = nil
        }
    }

    #if DEBUG
    /// The idle wait and any save it started are done. For tests, which open the idle wait by hand.
    func settled() async {
        while idleTask != nil || saveTask != nil {
            await idleTask?.value
            await waitForSave()
        }
    }

    /// The commit wait has run and the commit it started is done. For tests, which open the wait by hand.
    func commitWaitSettled() async {
        await commitTask?.value
        await waitForSave()
    }
    #endif

    /// Returns when the save under way, and any already asked for behind it, is done, with how the last of
    /// them ended (`lastSaveOutcome`; nil when the editor never saved). It starts none and does not hurry the
    /// idle wait.
    @discardableResult
    func saveSettled() async -> SaveOutcome? {
        await waitForSave()
        return lastSaveOutcome
    }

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

    /// Starts the commit wait again: typing restarts it, so it runs once nothing has been typed for `commitIdle`.
    /// When it runs with written text uncommitted, that text is committed (with a save first if any is due).
    /// The edit's end does not cancel it (accepted, review m2): it holds the editor weakly, does nothing when the
    /// end's commit left nothing uncommitted, and after an end whose commit failed it is one more try.
    private func scheduleCommit() {
        commitTask?.cancel()
        let commitSleep = commitSleep, commitIdle = commitIdle
        commitTask = Task { [weak self] in
            do { try await commitSleep(commitIdle) } catch { return }
            guard !Task.isCancelled, let self else { return }
            self.commitTask = nil
            guard self.uncommitted || self.currentDraft.isDirty else { return }
            self.commitWanted = true
            self.save()
        }
    }

    /// One save at a time; asked for during one, it runs after it. Nothing is saved while the file is missing
    /// or changed on disk.
    ///
    /// A save while an edit is open writes the file and does not commit it (`uncommitted`); the edit's end
    /// (`endEdit`, `flush`) or the commit wait commits everything it wrote in one commit, with the save if there
    /// is one, or alone (`performCommit`). Alone, it is made only while the file still holds the last bytes this
    /// editor wrote: after a run's write (a conflict mid-edit, a reload of its change) the file is the run's to
    /// commit, and what the edit wrote before rides with that commit. Never for a file that is gone.
    private func save() {
        guard saveTask == nil else { saveWanted = true; return }
        if currentDraft.isDirty, canSave {
            let commit = commitWanted || session == nil
            if commit { commitWanted = false }
            performSave(baseline: baseline, commits: commit)
        } else if commitWanted {
            commitWanted = false
            if uncommitted { performCommit() }
        }
    }

    private var canSave: Bool {
        guard !unreadable else { return false }
        switch status {
        case .loading, .missing, .changedOnDisk: return false
        default: return true
        }
    }

    /// `overwrite`: the user chose to write over what is on disk, so a file a run removed comes back.
    /// `commits` false: written only, committed when the edit ends.
    private func performSave(baseline captured: String?, overwrite: Bool = false, commits: Bool = true) {
        let contents = text
        status = .saving
        saveTask = Task { [self, writer, fileURL, label] in
            var failure: String?
            do {
                try await writer.save(fileURL: fileURL, contents: contents, baselineContents: captured,
                                       label: label, missingIsConflict: !overwrite, commits: commits)
                uncommitted = !commits
                written = commits ? nil : contents
                if commits { commitFailed = false }
                // A write made while nothing is typed any more (the commit wait already ran) still gets its commit.
                if !commits, commitTask == nil { scheduleCommit() }
                lastSaveOutcome = .written
                markSaved(contents)
            } catch KBWriterError.conflict {
                lastSaveOutcome = .conflict
                cancelIdle()
                saveWanted = false
                status = .changedOnDisk
                // The edit's end still tries to commit what it wrote before; `performCommit` leaves it to the
                // run's commit when the file no longer holds those bytes, which after a conflict it does not.
                if commits { commitWanted = true }
            } catch {
                // A commit failure means the file itself was written, and is still not committed.
                if case KBWriterError.commitFailed = error {
                    uncommitted = true
                    written = contents
                    commitFailed = true
                    lastSaveOutcome = .written
                    markSaved(contents)
                } else {
                    lastSaveOutcome = .failed
                }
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
            } else if saveWanted || (commitWanted && session == nil) {
                saveWanted = false
                save()
            }
        }
    }

    /// Commits what earlier saves wrote, in the one-save-at-a-time queue, only while the file still holds
    /// exactly the bytes of the last of them. When someone else wrote the file since (a run, Obsidian; a
    /// conflict or a reload of their change), no commit is made: the file is theirs to commit, and what this
    /// editor wrote before rides with their commit. A failure is told as a save's is; the file stays written
    /// and `uncommitted`, so the next end, the commit wait or a flush tries again.
    private func performCommit() {
        guard let bytes = written, FileManager.default.fileExists(atPath: fileURL.path) else {
            // A run removed the file: nothing of ours is left to commit, and its removal is not ours to commit.
            uncommitted = false
            written = nil
            return
        }
        saveTask = Task { [self, writer, fileURL, label] in
            do {
                try await writer.commit(fileURL: fileURL, label: label, written: bytes)
                uncommitted = false
                written = nil
                commitFailed = false
            } catch {
                commitFailed = true
                if status != .changedOnDisk { status = .failed(KBWriterError.message(for: error)) }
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
                                           baselineContents: baseline, draftText: text,
                                           diskText: { try? String(contentsOf: url, encoding: .utf8) }) {
        case .none: break
        case .sameContent(let date): baselineDate = date
        case .matchesDraft(let date):
            // Another editor of this file saved this very text: it is saved.
            markSaved(text)
            baselineDate = date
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
            await commitWritten()
            drop()
        }
    }

    /// Waits for the save under way, then commits what was written and not committed (the unsaved text stays
    /// unsaved: it is about to be dropped).
    private func commitWritten() async {
        await waitForSave()
        if uncommitted {
            performCommit()
            await waitForSave()
        }
    }
}
