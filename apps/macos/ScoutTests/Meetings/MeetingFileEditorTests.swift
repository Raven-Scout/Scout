import Foundation
import Testing
@testable import Scout

/// The commits a writer asks for.
private actor MeetingCommitLog: GitServiceProtocol {
    nonisolated struct Commit: Equatable, Sendable { let paths: [String]; let message: String }
    private(set) var commits: [Commit] = []
    func commitPaths(_ relPaths: [String], message: String) async throws {
        commits.append(Commit(paths: relPaths, message: message))
    }
}

/// A git whose commit always fails, as when a run holds git's lock. Counts the commits it was asked for.
private actor MeetingFailingGit: GitServiceProtocol {
    struct Failure: LocalizedError { var errorDescription: String? { "index.lock exists" } }
    private(set) var asked = 0
    func commitPaths(_ relPaths: [String], message: String) async throws {
        asked += 1
        throw Failure()
    }
}

/// A git during whose commit a run rewrites the file: the mtime after our write is the run's.
private actor RunWritingGit: GitServiceProtocol {
    let url: URL
    let text: String
    init(url: URL, text: String) { self.url = url; self.text = text }
    func commitPaths(_ relPaths: [String], message: String) async throws {
        try Data(text.utf8).write(to: url)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: 120)],
                                              ofItemAtPath: url.path)
    }
}

/// The waits whose task was cancelled, recorded by the cancellation handler, which runs on no actor.
private final class CancelledWaits: @unchecked Sendable {
    private let lock = NSLock()
    private var ids: Set<UUID> = []
    var count: Int { lock.lock(); defer { lock.unlock() }; return ids.count }
    func add(_ id: UUID) { lock.lock(); ids.insert(id); lock.unlock() }
    func contains(_ id: UUID) -> Bool { lock.lock(); defer { lock.unlock() }; return ids.contains(id) }
}

/// The idle wait, opened by the test: no test waits on a clock. Every wait the editor starts is held until
/// `open()`, which lets the waits not cancelled through; an `open()` that lets none through lets the next wait
/// through. `openForever()` lets every wait through. A cancelled wait throws.
@MainActor
private final class IdleGate {
    private var waiting: [UUID: CheckedContinuation<Void, Error>] = [:]
    private var opens = 0
    private var always = false
    /// The waits the editor started, and those it cancelled.
    private(set) var waits = 0
    nonisolated var cancelled: Int { cancelledWaits.count }
    private nonisolated let cancelledWaits = CancelledWaits()
    private var ended = 0
    private var endWaiters: [(count: Int, continuation: CheckedContinuation<Void, Never>)] = []

    /// Returns once `count` waits have ended, released or cancelled.
    func waitsEnded(_ count: Int) async {
        if ended >= count { return }
        await withCheckedContinuation { endWaiters.append((count, $0)) }
    }

    private func finish() {
        ended += 1
        let ready = endWaiters.filter { $0.count <= ended }
        endWaiters.removeAll { $0.count <= ended }
        for waiter in ready { waiter.continuation.resume() }
    }

    nonisolated var sleep: @Sendable (Duration) async throws -> Void {
        { [self] _ in try await self.wait() }
    }

    func open() {
        var released = false
        for (id, continuation) in waiting {
            if cancelledWaits.contains(id) {
                continuation.resume(throwing: CancellationError())
            } else {
                continuation.resume()
                released = true
            }
        }
        waiting = [:]
        if !released { opens += 1 }
    }

    func openForever() {
        always = true
        open()
    }

    private func wait() async throws {
        waits += 1
        defer { finish() }
        let id = UUID()
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                if Task.isCancelled { continuation.resume(throwing: CancellationError()); return }
                if always { continuation.resume(); return }
                if opens > 0 { opens -= 1; continuation.resume(); return }
                waiting[id] = continuation
            }
        } onCancel: { [cancelledWaits] in
            cancelledWaits.add(id)
            Task { @MainActor in self.cancel(id) }
        }
    }

    private func cancel(_ id: UUID) {
        waiting.removeValue(forKey: id)?.resume(throwing: CancellationError())
    }
}

/// A temporary vault holding Task 1's meeting file. Never the real vault.
private struct MeetingVault {
    let root: URL
    let url: URL
    static let relativePath = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"

    init(text: String? = MeetingFileTests.template, relativePath: String = Self.relativePath) throws {
        root = FileManager.default.temporaryDirectory
            .appendingPathComponent("meeting-editor-\(UUID().uuidString)")
            .resolvingSymlinksInPath()
        url = root.appendingPathComponent(relativePath)
        try FileManager.default.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: root.appendingPathComponent("knowledge-base"),
                                                withIntermediateDirectories: true)
        if let text { try Data(text.utf8).write(to: url) }
    }

    func disk() -> String? { try? String(contentsOf: url, encoding: .utf8) }

    /// Another writer (a run) rewrites the file; its mtime moves on for sure.
    func externalWrite(_ text: String) throws {
        try Data(text.utf8).write(to: url)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: 120)],
                                              ofItemAtPath: url.path)
    }
}

private extension MeetingFileEditor {
    /// Opens the part the page drew at `index` of `file` (stale while an edit is open, as on the page).
    func begin(_ index: Int) -> Bool { beginEdit(of: file.prep[index]) }
}

@MainActor
@Suite("Meeting file editor")
struct MeetingFileEditorTests {
    private let label = "platform-standup/2026-12-08"
    private var commit: MeetingCommitLog.Commit {
        .init(paths: [MeetingVault.relativePath], message: "app: edit platform-standup/2026-12-08")
    }

    private func makeEditor(
        _ vault: MeetingVault, git: GitServiceProtocol? = nil, drafts: KBDraftStore? = nil,
        gate: IdleGate, url: URL? = nil, commitGate: IdleGate? = nil
    ) -> MeetingFileEditor {
        // Without a commit gate the commit wait is a real 30 s no test reaches.
        let editor = MeetingFileEditor(
            fileURL: url ?? vault.url, label: label,
            writer: KnowledgeBaseFileWriter(scoutDirectory: vault.root, gitService: git),
            drafts: drafts ?? KBDraftStore(), idle: .seconds(2), sleep: gate.sleep,
            commitSleep: commitGate?.sleep ?? { try await Task.sleep(for: $0) })
        editor.load()
        return editor
    }

    /// The template with "- Decided" written under Synthesis, as a consolidation run would.
    private var runsRewrite: String {
        MeetingFileTests.template.replacingOccurrences(
            of: "<!-- Scout fills this after the meeting during consolidation -->\n",
            with: "<!-- Scout fills this after the meeting during consolidation -->\n- Decided\n")
    }

    /// The template with `line` added to the Suggested Talking Points: a draft typed elsewhere.
    private func heldText(_ line: String = "- Release plan, held") -> String {
        MeetingFileTests.template.replacingOccurrences(of: "- Release plan", with: line)
    }

    private func holdDraft(_ text: String, in drafts: KBDraftStore, for vault: MeetingVault, baselineDate: Date? = nil) {
        drafts.update(KBDraft(text: text, originalText: MeetingFileTests.template,
                              baselineContents: MeetingFileTests.template, baselineDate: baselineDate), for: vault.url)
    }

    @Test func typingSavesAfterTheIdleTime() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.status == .saved)
        #expect(editor.begin(1))
        #expect(editor.type("- Book the room"))
        #expect(editor.status == .pending)
        #expect(vault.disk() == MeetingFileTests.template)
        gate.open()
        await editor.settled()
        #expect(MeetingFile(text: vault.disk() ?? "").prep[1].body == "- Book the room")
        #expect(editor.status == .saved)
        // Written at the pause, committed when the edit ends.
        #expect(await git.commits.isEmpty)
        editor.endEdit()
        await editor.saveSettled()
        #expect(await git.commits == [commit])
    }

    @Test func quitDoesNotCountAnEarlierWriteAsKeepingANewerDraft() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        defer { try? FileManager.default.removeItem(at: vault.root) }
        let editor = makeEditor(vault, git: MeetingCommitLog(), gate: gate)
        try #require(editor.beginNotesEdit())
        try #require(editor.type("Sam is out."))
        gate.open()
        await editor.settled()
        #expect(editor.hasTextOnDiskUncommitted)
        try #require(editor.type("Sam is out. Priya covers."))
        #expect(editor.isDirty && editor.hasUncommittedWrite)
        #expect(!editor.hasTextOnDiskUncommitted)
        gate.open()
        await editor.settled()
        #expect(editor.hasTextOnDiskUncommitted)
        editor.endEdit()
        await editor.flush()
    }

    @Test func typingAgainRestartsTheWait() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.begin(1))
        editor.type("- Book")
        editor.type("- Book the room")
        await gate.waitsEnded(1)   // the first wait, cancelled
        gate.open()
        await editor.settled()
        #expect(gate.waits == 2)
        #expect(gate.cancelled == 1)
        #expect(MeetingFile(text: vault.disk() ?? "").prep[1].body == "- Book the room")
        #expect(editor.status == .saved)
        editor.endEdit()
        await editor.saveSettled()
        #expect(await git.commits == [commit])
    }

    @Test func endEditSavesAtOnce() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.begin(1))
        editor.type("- Book the room")
        editor.endEdit()
        #expect(editor.editing == nil)
        #expect(editor.file.prep[1].body == "- Book the room")
        await editor.settled()
        #expect(MeetingFile(text: vault.disk() ?? "").prep[1].body == "- Book the room")
        #expect(editor.status == .saved)
    }

    @Test func flushSavesWhatIsPending() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.begin(1))
        editor.type("- Book the room")
        #expect(editor.isDirty)
        await editor.flush()
        #expect(MeetingFile(text: vault.disk() ?? "").prep[1].body == "- Book the room")
        #expect(!editor.isDirty)
        #expect(editor.status == .saved)
    }

    @Test func notesAreSavedToTheFile() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginNotesEdit())
        #expect(editor.editing == .notes)
        editor.type("Tomas needs two more days.")
        await editor.flush()
        #expect(MeetingFile(text: vault.disk() ?? "").notes == "Tomas needs two more days.")
    }

    @Test func aRunsWriteIsNotOverwritten() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try vault.externalWrite(runsRewrite)
        gate.open()
        await editor.settled()
        #expect(editor.status == .changedOnDisk)
        #expect(vault.disk()?.contains("- Decided") == true)
        #expect(vault.disk()?.contains("Mine") == false)
        #expect(editor.text.contains("Mine"))
        #expect(editor.isDirty)
        #expect(await git.commits.isEmpty)
    }

    @Test func aChangeOnDiskReloadsWhenClean() throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        #expect(editor.text == runsRewrite)
        #expect(editor.file.synthesis == "- Decided")
        #expect(editor.status == .saved)
    }

    @Test func aCleanReloadClosesTheOpenBox() throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginNotesEdit())
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        #expect(editor.editing == nil)
        #expect(editor.text == runsRewrite)
        #expect(!editor.type("Mine"))
        #expect(editor.text == runsRewrite)
    }

    @Test func aChangeOnDiskUnderAnEditIsAConflict() throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        #expect(editor.status == .changedOnDisk)
        #expect(editor.text.contains("Mine"))
        #expect(vault.disk() == runsRewrite)
    }

    @Test func overwriteSavesMine() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        #expect(editor.status == .changedOnDisk)
        await editor.resolve(.overwrite)
        #expect(MeetingFile(text: vault.disk() ?? "").notes == "Mine")
        #expect(editor.status == .saved)
        #expect(!editor.isDirty)
    }

    @Test func anOverwriteThatConflictsAgainKeepsMine() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        // The file can't be read now: the overwrite has no disk text to save against, and the writer refuses.
        try FileManager.default.setAttributes([.posixPermissions: 0o000], ofItemAtPath: vault.url.path)
        defer { try? FileManager.default.setAttributes([.posixPermissions: 0o644], ofItemAtPath: vault.url.path) }
        await editor.resolve(.overwrite)
        #expect(editor.status == .changedOnDisk)
        #expect(editor.text.contains("Mine"))
        #expect(editor.isDirty)
        try FileManager.default.setAttributes([.posixPermissions: 0o644], ofItemAtPath: vault.url.path)
        #expect(vault.disk() == runsRewrite)
    }

    @Test func overwriteWithCleanTextWritesIt() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        editor.type("")   // typed back to what was loaded: clean, but the disk differs
        #expect(!editor.isDirty)
        await editor.resolve(.overwrite)
        #expect(vault.disk() == editor.text)
        #expect(editor.status == .saved)
    }

    @Test func reloadDropsMine() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        await editor.resolve(.reload)
        #expect(editor.text == runsRewrite)
        #expect(!editor.isDirty)
        #expect(editor.status == .saved)
        #expect(drafts.draft(for: vault.url) == nil)
    }

    @Test func keepEditingStaysInConflict() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        await editor.resolve(.keepEditing)
        #expect(editor.status == .changedOnDisk)
        #expect(editor.text.contains("Mine"))
        #expect(vault.disk() == runsRewrite)
    }

    @Test func unsavedTextIsHeldAsADraft() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        #expect(drafts.draft(for: vault.url)?.text == editor.text)
        #expect(drafts.hasUnsavedDrafts)
        gate.open()
        await editor.settled()
        #expect(drafts.draft(for: vault.url) == nil)
    }

    @Test func aHeldDraftWinsOnLoad() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        holdDraft(heldText(), in: drafts, for: vault, baselineDate: GuardedFileWrite.fsModificationDate(vault.url))
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.text == heldText())
        #expect(editor.file.prep[3].body == "- Release plan, held\n- On-call rota")
        #expect(editor.isDirty)
        #expect(editor.status == .pending)
        gate.open()
        await editor.settled()
        #expect(vault.disk() == heldText())
        #expect(drafts.draft(for: vault.url) == nil)
    }

    @Test func aHeldDraftTypedAgainstOtherTextIsAConflict() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        // A run rewrote the file, and its mtime is the one the draft was typed against: only the content
        // compare can tell.
        try Data(runsRewrite.utf8).write(to: vault.url)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSince1970: 1_765_000_000)],
                                              ofItemAtPath: vault.url.path)
        holdDraft(heldText(), in: drafts, for: vault, baselineDate: GuardedFileWrite.fsModificationDate(vault.url))
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.status == .changedOnDisk)
        #expect(editor.text == heldText())
        gate.openForever()
        await editor.settled()
        #expect(vault.disk() == runsRewrite)
        #expect(drafts.draft(for: vault.url)?.text == heldText())
    }

    @Test func aMissingFileSaysSo() async throws {
        let vault = try MeetingVault(text: nil), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.status == .missing)
        #expect(!editor.isDirty)
        #expect(!editor.beginNotesEdit())
        #expect(editor.editing == nil)
        #expect(!editor.type("Mine"))
        #expect(editor.text == "")
        await editor.flush()
        #expect(!FileManager.default.fileExists(atPath: vault.url.path))
    }

    @Test func aHeldDraftForAMissingFileIsKeptAndAsks() async throws {
        let vault = try MeetingVault(text: nil), gate = IdleGate()
        let drafts = KBDraftStore()
        holdDraft(heldText(), in: drafts, for: vault)
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.status == .missing)
        #expect(editor.isDirty)
        await editor.reload()
        #expect(drafts.draft(for: vault.url)?.text == heldText())
        #expect(editor.isDirty)
        await editor.resolve(.reload)
        #expect(drafts.draft(for: vault.url)?.text == heldText())
        #expect(!FileManager.default.fileExists(atPath: vault.url.path))
    }

    @Test func aHeldDraftLoadsWhenItsFileIsBack() async throws {
        let vault = try MeetingVault(text: nil), gate = IdleGate()
        let drafts = KBDraftStore()
        holdDraft(heldText(), in: drafts, for: vault)
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        try vault.externalWrite(MeetingFileTests.template)
        editor.checkDisk()
        #expect(editor.text == heldText())
        #expect(editor.isDirty)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        #expect(drafts.draft(for: vault.url)?.text.contains("- Release plan, held") == true)
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.notes == "Mine")
        #expect(disk.prep[3].body == "- Release plan, held\n- On-call rota")
    }

    @Test func aHeldDraftWhoseFileCameBackChangedIsAConflict() throws {
        let vault = try MeetingVault(text: nil), gate = IdleGate()
        let drafts = KBDraftStore()
        holdDraft(heldText(), in: drafts, for: vault)
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        #expect(editor.status == .changedOnDisk)
        #expect(editor.text == heldText())
        #expect(vault.disk() == runsRewrite)
    }

    @Test func aFailedCommitStillCountsAsWritten() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, git: MeetingFailingGit(), drafts: drafts, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        await editor.flush()
        #expect(editor.status == .failed("The change was written, but the git commit failed: index.lock exists"))
        #expect(!editor.isDirty)
        #expect(drafts.draft(for: vault.url) == nil)
        #expect(MeetingFile(text: vault.disk() ?? "").notes == "Mine")
    }

    @Test func aFileOutsideTheKnowledgeBaseIsRefused() async throws {
        let vault = try MeetingVault(relativePath: "action-items/2026-12-08.md"), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        await editor.flush()
        #expect(editor.status == .failed("2026-12-08.md is outside the knowledge base."))
        #expect(vault.disk() == MeetingFileTests.template)
        #expect(editor.isDirty)
        #expect(drafts.draft(for: vault.url) != nil)
    }

    @Test func reloadKeepsTheTextWhenItsSaveFails() async throws {
        let vault = try MeetingVault(relativePath: "action-items/2026-12-08.md"), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        await editor.reload()
        #expect(editor.text.contains("Mine"))
        #expect(editor.isDirty)
        #expect(editor.status == .failed("2026-12-08.md is outside the knowledge base."))
        #expect(drafts.draft(for: vault.url) != nil)
    }

    // MARK: - Saves in flight

    @Test func textTypedDuringASaveIsSavedNext() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.begin(1))
        editor.type("- Book the room")
        editor.endEdit()
        #expect(editor.status == .saving)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        gate.openForever()
        await editor.settled()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.prep[1].body == "- Book the room")
        #expect(disk.notes == "Mine")
        #expect(editor.status == .saved)
        // The part's edit is committed; the Notes edit, still open, when it ends.
        #expect(await git.commits == [commit])
        editor.endEdit()
        await editor.saveSettled()
        #expect(await git.commits == [commit, commit])
    }

    @Test func textTypedDuringAFailedCommitIsStillSaved() async throws {
        let vault = try MeetingVault(), git = MeetingFailingGit(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.begin(1))
        editor.type("- Book the room")
        editor.endEdit()
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        gate.openForever()
        await editor.settled()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.prep[1].body == "- Book the room")
        #expect(disk.notes == "Mine")
        #expect(!editor.isDirty)
        #expect(await git.asked == 1)
        // The Notes edit's end commits what it wrote: tried again, and failing again.
        editor.endEdit()
        await editor.saveSettled()
        #expect(await git.asked == 2)
    }

    @Test func aSaveWantedDuringAFailedCommitStillRuns() async throws {
        let vault = try MeetingVault(), git = MeetingFailingGit(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.begin(1))
        editor.type("- Book the room")
        editor.endEdit()
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        editor.endEdit()   // asks for a save while the first is in flight
        gate.openForever()
        await editor.settled()
        #expect(MeetingFile(text: vault.disk() ?? "").notes == "Mine")
        #expect(!editor.isDirty)
        #expect(editor.status == .failed("The change was written, but the git commit failed: index.lock exists"))
    }

    @Test func aConflictWhileNewerTextIsPending() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, git: git, drafts: drafts, gate: gate)
        #expect(editor.begin(1))
        editor.type("- Book the room")
        try vault.externalWrite(runsRewrite)
        editor.endEdit()
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        gate.openForever()
        await editor.settled()
        #expect(editor.status == .changedOnDisk)
        #expect(vault.disk() == runsRewrite)
        #expect(editor.text.contains("Mine"))
        #expect(drafts.draft(for: vault.url)?.text == editor.text)
        #expect(await git.commits.isEmpty)
    }

    @Test func flushWaitsForTheSaveInFlightAndSavesAfterIt() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.begin(1))
        editor.type("- Book the room")
        editor.endEdit()
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        async let first: Void = editor.flush()
        async let second: Void = editor.flush()
        _ = await (first, second)
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.prep[1].body == "- Book the room")
        #expect(disk.notes == "Mine")
        #expect(!editor.isDirty)
        #expect(editor.status == .saved)
        #expect(await git.commits == [commit, commit])
    }

    @Test func aRunsWriteDuringOurCommitIsNotTakenAsOurs() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let git = RunWritingGit(url: vault.url, text: runsRewrite)
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        await editor.flush()
        editor.endEdit()
        #expect(vault.disk() == runsRewrite)
        editor.checkDisk()
        #expect(editor.text == runsRewrite)
    }

    // MARK: - Edit sessions

    @Test func beginningANotesEditEndsThePartEdit() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.begin(1))
        #expect(editor.editing == .part(1))
        editor.type("- Book the room")
        #expect(editor.file.prep[1].body == "")
        #expect(editor.beginNotesEdit())
        #expect(editor.editing == .notes)
        #expect(editor.file.prep[1].body == "- Book the room")
        editor.type("Tomas needs two more days.")
        #expect(editor.file.notes == "")
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.prep[1].heading == "Open Action Items from Last Session")
        #expect(disk.prep[1].body == "- Book the room")
        #expect(disk.notes == "Tomas needs two more days.")
        #expect(disk.prep[3].body == "- Release plan\n- On-call rota")
    }

    @Test func beginningTheNextPartEndsTheFirst() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.begin(1))
        editor.type("- Book the room\n- Ask Priya")
        #expect(editor.begin(2))
        #expect(editor.editing == .part(2))
        #expect(editor.file.prep[2].heading == "Next Session Notes (from inbox)")
        editor.type("- Ask Sam about the release date.\n- Ask Alex too.")
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.prep[1].body == "- Book the room\n- Ask Priya")
        #expect(disk.prep[2].body == "- Ask Sam about the release date.\n- Ask Alex too.")
        #expect(disk.prep[3].body == "- Release plan\n- On-call rota")
        #expect(await git.commits == [commit, commit])
    }

    @Test func aPartNotInTheFileOpensNothing() throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(!editor.beginEdit(of: MeetingFile.PrepPart(heading: "Nope", lines: 3..<4, body: "- nope")))
        #expect(editor.editing == nil)
        #expect(editor.notice == "That section changed. Try again.")
        editor.load()
        #expect(editor.notice == nil)
    }

    @Test func aPartTypedAboveIntoTwoOpensTheOneClicked() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(editor.begin(1))
        editor.type("- x\n### Extra\n- y")
        #expect(editor.beginEdit(of: drawn[2]))
        #expect(editor.editing == .part(3))
        #expect(editor.file.prep[3].heading == "Next Session Notes (from inbox)")
        #expect(editor.file.prep[3].body == "- Ask Sam about the release date.")
        editor.type("- Ask Sam about the release date.\n- Ask Alex too.")
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.prep.map(\.heading) == [
            "Since Last Session (2026-12-01)", "Open Action Items from Last Session", "Extra",
            "Next Session Notes (from inbox)", "Suggested Talking Points",
        ])
        #expect(disk.prep[2].body == "- y")
        #expect(disk.prep[3].body == "- Ask Sam about the release date.\n- Ask Alex too.")
    }

    @Test func aRuleTypedAboveOpensTheOneClicked() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(editor.begin(1))
        editor.type("- x\n***\n- y")
        #expect(editor.beginEdit(of: drawn[2]))
        guard case .part(let index) = editor.editing else {
            Issue.record("no part open")
            return
        }
        #expect(index != 2)
        #expect(editor.file.prep[index].heading == "Next Session Notes (from inbox)")
        editor.type("- Ask Alex too.")
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.prep.first { $0.heading == "Next Session Notes (from inbox)" }?.body == "- Ask Alex too.")
    }

    @Test func aSectionTypedAboveTakesThePartsBelowOutOfPrep() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(editor.begin(1))
        editor.type("- x\n## Other\n- y")
        #expect(!editor.beginEdit(of: drawn[2]))
        #expect(editor.editing == nil)
        #expect(editor.notice == "That section changed. Try again.")
        #expect(!editor.file.prep.contains { $0.heading == "Next Session Notes (from inbox)" })
        await editor.flush()
        #expect(MeetingFile(text: vault.disk() ?? "").prep[1].body == "- x")
    }

    @Test func twoEmptyPartsUnderOneHeadingOpenByPosition() async throws {
        let text = "# Weekly\n\n## Prep\n\n### Ask\n\n### Ask\n\n### Later\n- a\n\n## Notes\n"
        let vault = try MeetingVault(text: text), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.file.prep.map(\.heading) == ["Ask", "Ask", "Later"])
        let drawn = editor.file.prep
        #expect(editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == .part(1))
        editor.type("- second")
        #expect(editor.beginEdit(of: drawn[0]))
        #expect(editor.editing == .part(0))
        editor.type("- first")
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.prep.map(\.body) == ["- first", "- second", "- a"])
    }

    @Test func aPartDrawnBeforeACleanReloadIsRefused() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        try vault.externalWrite(MeetingFileTests.template.replacingOccurrences(
            of: "## Prep\n\n", with: "## Prep\n\n### Added by a run\n- New\n\n"))
        editor.checkDisk()
        #expect(editor.file.prep.count == 5)
        #expect(!editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == nil)
        #expect(editor.notice == "That section changed. Try again.")
    }

    @Test func twinsMadeEqualByTypingOpenTheOneClicked() async throws {
        let text = "# Weekly\n\n## Prep\n\n### Ask\n- x\n\n### Ask\n\n## Notes\n"
        let vault = try MeetingVault(text: text), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(drawn.map(\.body) == ["- x", ""])
        #expect(editor.beginEdit(of: drawn[0]))
        editor.type("")
        #expect(editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == .part(1))
        editor.type("- b")
        await editor.flush()
        #expect(MeetingFile(text: vault.disk() ?? "").prep.map(\.body) == ["", "- b"])
    }

    @Test func twinsMadeEqualTheOtherWayOpenTheOneClicked() async throws {
        let text = "# Weekly\n\n## Prep\n\n### Ask\n\n### Ask\n- x\n\n## Notes\n"
        let vault = try MeetingVault(text: text), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(drawn.map(\.body) == ["", "- x"])
        #expect(editor.beginEdit(of: drawn[0]))
        editor.type("- x")
        #expect(editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == .part(1))
        editor.type("- x\n- b")
        await editor.flush()
        #expect(MeetingFile(text: vault.disk() ?? "").prep.map(\.body) == ["- x", "- x\n- b"])
    }

    @Test func aPartAboveTheOpenOneOpens() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(editor.beginEdit(of: drawn[2]))
        editor.type("- a\n### Below\n- c")
        #expect(editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == .part(1))
        editor.type("- above")
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.prep[1].body == "- above")
        #expect(disk.prep[2].body == "- a")
        #expect(disk.prep[3].heading == "Below")
    }

    @Test func reclickingTheOpenBoxKeepsIt() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(editor.beginEdit(of: drawn[1]))
        editor.type("- Book")
        #expect(editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == .part(1))
        #expect(editor.notice == nil)
        #expect(editor.type("- Book the room"))
        await editor.flush()
        #expect(MeetingFile(text: vault.disk() ?? "").prep[1].body == "- Book the room")
    }

    /// `## Synthesis` above `## Prep` and no `## Notes`: the first notes put the section above the Prep parts.
    /// The two "Ask" parts are six lines apart, the length of the section one line of notes creates.
    private static let synthesisFirst = """
        # Weekly

        ## Synthesis
        - Decided

        ## Prep

        ### Ask
        - a
        - b
        - c
        - d

        ### Ask
        - a
        - b
        - c
        - d

        ### Later
        - z

        """

    @Test func notesCreatedAboveTwinsOpenTheTwinClicked() async throws {
        let vault = try MeetingVault(text: Self.synthesisFirst), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(drawn.map(\.heading) == ["Ask", "Ask", "Later"])
        #expect(drawn.map(\.lines) == [8..<12, 14..<18, 20..<21])
        #expect(editor.beginNotesEdit())
        #expect(editor.type("Mine"))
        #expect(editor.text.components(separatedBy: "\n").count == Self.synthesisFirst.components(separatedBy: "\n").count + 6)
        #expect(editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == .part(1))
        #expect(editor.file.prep.map(\.lines) == [14..<18, 20..<24, 26..<27])
        #expect(editor.notice == nil)
        editor.type("- second")
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.notes == "Mine")
        #expect(disk.prep.map(\.body) == ["- a\n- b\n- c\n- d", "- second", "- z"])
    }

    @Test func aPartBelowNotesCreatedAboveOpensWhereItMoved() async throws {
        let vault = try MeetingVault(text: Self.synthesisFirst), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(editor.beginNotesEdit())
        #expect(editor.type("Mine\nand more"))
        #expect(editor.beginEdit(of: drawn[2]))
        #expect(editor.editing == .part(2))
        #expect(editor.file.prep[2].lines == 27..<28)
        #expect(editor.file.prep[2].heading == "Later")
        editor.type("- later")
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.notes == "Mine\nand more")
        #expect(disk.prep.map(\.body) == ["- a\n- b\n- c\n- d", "- a\n- b\n- c\n- d", "- later"])
    }

    @Test func notesCreatedBelowPrepLeaveThePartsWhereTheyWere() async throws {
        // The last part has no text and its heading is the line above `## Synthesis`, where the section goes.
        let text = "# Weekly\n\n## Prep\n\n### Ask\n- a\n\n### Empty\n## Synthesis\n- Decided\n"
        for clicked in 0..<2 {
            let vault = try MeetingVault(text: text), gate = IdleGate()
            let editor = makeEditor(vault, gate: gate)
            let drawn = editor.file.prep
            #expect(drawn.map(\.lines) == [5..<6, 8..<8])
            #expect(editor.beginNotesEdit())
            #expect(editor.type("Mine"))
            #expect(editor.beginEdit(of: drawn[clicked]))
            #expect(editor.editing == .part(clicked))
            #expect(editor.file.prep.map(\.lines) == [5..<6, 8..<8])
            editor.type("- typed")
            await editor.flush()
            let disk = MeetingFile(text: vault.disk() ?? "")
            #expect(disk.notes == "Mine")
            #expect(disk.prep.map(\.heading) == ["Ask", "Empty"])
            #expect(disk.prep[clicked].body == "- typed")
            #expect(disk.synthesis == "- Decided")
        }
    }

    @Test func notesCreatedAtTheEndLeaveThePartsWhereTheyWere() async throws {
        let text = "# Weekly\n\n## Prep\n\n### Ask\n- a\n\n### Empty\n"
        let vault = try MeetingVault(text: text), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(editor.beginNotesEdit())
        #expect(editor.type("Mine"))
        #expect(editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == .part(1))
        editor.type("- typed")
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.notes == "Mine")
        #expect(disk.prep.map(\.body) == ["- a", "- typed"])
    }

    @Test func notesTypedAbovePrepMoveThePartClicked() async throws {
        let text = "# Weekly\n\n## Notes\n\n- one\n\n## Synthesis\n- Decided\n\n## Prep\n\n### Ask\n- a\n\n### Ask\n- a\n"
        let vault = try MeetingVault(text: text), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(drawn.map(\.lines) == [12..<13, 15..<16])
        #expect(editor.beginNotesEdit())
        // Three lines more: the first twin is now where the second was.
        #expect(editor.type("- one\n- two\n- three\n- four"))
        #expect(editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == .part(1))
        #expect(editor.file.prep.map(\.lines) == [15..<16, 18..<19])
        editor.type("- second")
        #expect(editor.beginNotesEdit())
        #expect(editor.type("- one"))
        #expect(editor.beginEdit(of: editor.file.prep[0]))
        #expect(editor.editing == .part(0))
        #expect(editor.file.prep.map(\.lines) == [12..<13, 15..<16])
        editor.type("- first")
        await editor.flush()
        let disk = MeetingFile(text: vault.disk() ?? "")
        #expect(disk.notes == "- one")
        #expect(disk.prep.map(\.body) == ["- first", "- second"])
    }

    @Test func emptyPartsNextToAnOpenPartThatGrewAndShrankOpen() async throws {
        let text = "# Weekly\n\n## Prep\n\n### Above\n### Open\n- x\n### Below\n## Notes\n"
        for body in ["- x\n- y\n- z", ""] {
            for clicked in [0, 2] {
                let vault = try MeetingVault(text: text), gate = IdleGate()
                let editor = makeEditor(vault, gate: gate)
                let drawn = editor.file.prep
                #expect(drawn.map(\.lines) == [5..<5, 6..<7, 8..<8])
                #expect(editor.beginEdit(of: drawn[1]))
                #expect(editor.type(body))
                #expect(editor.beginEdit(of: drawn[clicked]), "\(clicked) after \(body.debugDescription)")
                #expect(editor.editing == .part(clicked))
                #expect(editor.file.prep.map(\.heading) == ["Above", "Open", "Below"])
                #expect(editor.file.prep[1].body == body)
                editor.type("- typed")
                await editor.flush()
                let disk = MeetingFile(text: vault.disk() ?? "")
                #expect(disk.prep.map(\.heading) == ["Above", "Open", "Below"])
                #expect(disk.prep[clicked].body == "- typed")
                #expect(disk.prep[1].body == body)
                #expect(disk.prep[2 - clicked].body == "")
            }
        }
    }

    @Test func anEmptyPartBelowAnOpenEmptyPartThatGrewOpens() async throws {
        let text = "# Weekly\n\n## Prep\n\n### Open\n### Below\n### Last\n## Notes\n"
        let vault = try MeetingVault(text: text), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(drawn.map(\.lines) == [5..<5, 6..<6, 7..<7])
        #expect(editor.beginEdit(of: drawn[0]))
        #expect(editor.type("- x\n- y"))
        #expect(editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == .part(1))
        editor.type("- below")
        await editor.flush()
        #expect(MeetingFile(text: vault.disk() ?? "").prep.map(\.body) == ["- x\n- y", "- below", ""])
    }

    /// The open box now holds a copy of the part below it, heading and all: the text has two such parts and
    /// the lines alone do not say which one the click was on, so it is refused rather than guessed.
    @Test func aCopyOfThePartBelowTypedAboveItRefusesTheClick() async throws {
        let text = "# Weekly\n\n## Prep\n\n### Open\n- x\n\n### Next\n- n\n\n### Last\n- l\n"
        let vault = try MeetingVault(text: text), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(editor.beginEdit(of: drawn[0]))
        #expect(editor.type("- x\n\n### Next\n- n"))
        #expect(!editor.beginEdit(of: drawn[1]))
        #expect(editor.editing == nil)
        #expect(editor.notice == "That section changed. Try again.")
        #expect(editor.file.prep.map(\.heading) == ["Open", "Next", "Next", "Last"])
        #expect(editor.begin(2))
        #expect(editor.editing == .part(2))
        #expect(editor.notice == nil)
    }

    /// The mirror of the case above: the open box, below a part, now repeats that part's body and the open
    /// heading, so the part above sits in the unchanged lines at the top and in those at the bottom, with a
    /// shift. Two places fit; the click on it is refused rather than guessed, and the next click opens it.
    @Test func aCopyOfThePartAboveTypedBelowItRefusesTheClick() async throws {
        let text = "# Weekly\n\n## Prep\n\n### Above\n- a\n\n### Open\n- x\n"
        let vault = try MeetingVault(text: text), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(drawn.map(\.heading) == ["Above", "Open"])
        #expect(editor.beginEdit(of: drawn[1]))
        #expect(editor.type("- a\n\n### Open\n- x"))
        #expect(!editor.beginEdit(of: drawn[0]))
        #expect(editor.editing == nil)
        #expect(editor.notice == "That section changed. Try again.")
        #expect(editor.file.prep.map(\.heading) == ["Above", "Open", "Open"])
        #expect(editor.begin(0))
        #expect(editor.editing == .part(0))
        #expect(editor.notice == nil)
    }

    @Test func aHeldDraftAgainstOtherBytesOfTheSameTextIsAConflict() throws {
        let nfc = MeetingFileTests.template.replacingOccurrences(of: "- Release plan", with: "- Release plan at the caf\u{E9}")
        let nfd = nfc.decomposedStringWithCanonicalMapping
        #expect(nfc == nfd)
        #expect(!nfc.utf8.elementsEqual(nfd.utf8))
        let vault = try MeetingVault(text: nfd), gate = IdleGate()
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSince1970: 1_765_000_000)],
                                              ofItemAtPath: vault.url.path)
        let drafts = KBDraftStore()
        drafts.update(KBDraft(text: nfc + "\nMine\n", originalText: nfc, baselineContents: nfc,
                              baselineDate: GuardedFileWrite.fsModificationDate(vault.url)), for: vault.url)
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.status == .changedOnDisk)
    }

    @Test func reloadClearsTheNotice() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(!editor.beginEdit(of: MeetingFile.PrepPart(heading: "Nope", lines: 3..<4, body: "- nope")))
        #expect(editor.notice != nil)
        await editor.reload()
        #expect(editor.notice == nil)
    }

    @Test func anEditorThatCannotOpenSaysNothingMisleading() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let drawn = editor.file.prep
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        #expect(editor.status == .changedOnDisk)
        #expect(!editor.beginEdit(of: drawn[1]))
        #expect(editor.notice == nil)

        let missing = makeEditor(try MeetingVault(text: nil), gate: gate)
        #expect(!missing.beginEdit(of: drawn[1]))
        #expect(missing.notice == nil)

        let readOnly = makeEditor(try MeetingVault(text: "---\n# Weekly\n\n### Ask\n- a\n"), gate: gate)
        #expect(readOnly.isReadOnly)
        #expect(!readOnly.beginEdit(of: MeetingFile.PrepPart(heading: "Ask", lines: 4..<5, body: "- a")))
        #expect(readOnly.notice == nil)
    }

    @Test func aRunDeletingTheFileUnderUnsavedTextIsAConflict() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try FileManager.default.removeItem(at: vault.url)
        editor.checkDisk()
        #expect(editor.status == .changedOnDisk)
        #expect(editor.text.contains("Mine"))
        #expect(drafts.draft(for: vault.url)?.text == editor.text)
        gate.openForever()
        await editor.settled()
        #expect(!FileManager.default.fileExists(atPath: vault.url.path))
        await editor.resolve(.reload)
        #expect(editor.status == .missing)
        #expect(drafts.draft(for: vault.url) == nil)
    }

    @Test func overwriteBringsADeletedFileBack() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try FileManager.default.removeItem(at: vault.url)
        editor.checkDisk()
        await editor.resolve(.overwrite)
        #expect(MeetingFile(text: vault.disk() ?? "").notes == "Mine")
        #expect(editor.status == .saved)
    }

    @Test func aCleanFileDeletedIsMissing() throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        try FileManager.default.removeItem(at: vault.url)
        editor.checkDisk()
        #expect(editor.status == .missing)
    }

    @Test func aSaveFindingTheFileGoneIsAConflict() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try FileManager.default.removeItem(at: vault.url)
        await editor.flush()
        #expect(editor.status == .changedOnDisk)
        #expect(!FileManager.default.fileExists(atPath: vault.url.path))
        #expect(editor.text.contains("Mine"))
        #expect(await git.commits.isEmpty)
    }

    @Test func reloadOfAMissingFileReadsTheDiskFirst() async throws {
        let vault = try MeetingVault(text: nil), gate = IdleGate()
        let drafts = KBDraftStore()
        holdDraft(heldText(), in: drafts, for: vault)
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        try Data(MeetingFileTests.template.utf8).write(to: vault.url)
        await editor.reload()
        #expect(editor.text == heldText())
        #expect(editor.status == .pending)
    }

    @Test func typingWithNoOpenEditDoesNothing() throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(!editor.type("Mine"))
        #expect(editor.text == MeetingFileTests.template)
        #expect(editor.status == .saved)
        #expect(!editor.isDirty)
        #expect(drafts.draft(for: vault.url) == nil)
    }

    @Test func aReadOnlyFileOpensNoEdit() throws {
        let vault = try MeetingVault(text: "---\n# Platform standup\n\n## Notes\n\nSome notes.\n"), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.isReadOnly)
        #expect(!editor.beginNotesEdit())
        #expect(!editor.beginEdit(of: MeetingFile.PrepPart(heading: nil, lines: 1..<2, body: "# Platform standup")))
        #expect(editor.editing == nil)
    }

    @Test func notesTypedOneCharacterAtATimeEqualOneWrite() async throws {
        let notes = "## Synthesis\n---\n#XI7391"
        var session = try #require(MeetingFile.NotesEdit.open(in: MeetingFileTests.template))
        let written = session.write(notes, into: MeetingFileTests.template)
        let once = try #require(written)

        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginNotesEdit())
        var typed = ""
        for character in notes {
            typed.append(character)
            #expect(editor.type(typed))
        }
        #expect(editor.text == once)
        await editor.flush()
        #expect(vault.disk() == once)
    }

    @Test func aRewriteDuringAnOpenEditIsAConflictAndReloadClosesTheEdit() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.begin(1))
        editor.type("- Book the room")
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        #expect(editor.status == .changedOnDisk)
        #expect(editor.editing != nil)
        #expect(!editor.beginNotesEdit())
        await editor.resolve(.reload)
        #expect(editor.editing == nil)
        #expect(editor.text == runsRewrite)
        #expect(editor.status == .saved)
    }

    @Test func typingAfterAConflictIsKeptButNotSaved() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, git: git, drafts: drafts, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        try vault.externalWrite(runsRewrite)
        editor.checkDisk()
        #expect(editor.type("Mine, and more"))
        #expect(editor.text.contains("Mine, and more"))
        #expect(drafts.draft(for: vault.url)?.text == editor.text)
        gate.openForever()
        await editor.settled()
        #expect(editor.status == .changedOnDisk)
        #expect(vault.disk() == runsRewrite)
        #expect(await git.commits.isEmpty)
    }

    @Test func aChangeTheFileRefusesEndsTheEditWithANotice() async throws {
        // A file with no frontmatter whose first line is a part: a write that leaves `---` first is refused.
        let vault = try MeetingVault(text: "- Alex\n\n## Notes\n\nSome notes.\n"), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let part = try #require(editor.file.prep.first)
        #expect(part.lines.lowerBound == 0)
        #expect(editor.begin(0))
        #expect(editor.type("- Alex, Priya"))
        let before = editor.text
        #expect(!editor.type("---"))
        #expect(editor.editing == nil)
        #expect(editor.text == before)
        #expect(editor.file.prep.first?.body == "- Alex, Priya")
        #expect(editor.notice == "A meeting file cannot start with a line of three dashes.")
        // The pending save still runs, and does not wipe the notice.
        gate.open()
        await editor.settled()
        #expect(vault.disk() == before)
        #expect(editor.status == .saved)
        #expect(editor.notice == "A meeting file cannot start with a line of three dashes.")
        #expect(editor.begin(0))
        #expect(editor.notice == nil)
    }

    /// The page registers an edit's undo step only when its save wrote the file: a write whose commit failed
    /// counts, a conflict and a failed write do not.
    @Test func aSaveSaysHowItEnded() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let written = makeEditor(vault, gate: gate)
        #expect(await written.saveSettled() == nil)
        #expect(written.beginNotesEdit())
        written.type("Mine")
        written.endEdit()
        #expect(await written.saveSettled() == .written)

        let failing = try MeetingVault()
        let uncommitted = makeEditor(failing, git: MeetingFailingGit(), gate: gate)
        #expect(uncommitted.beginNotesEdit())
        uncommitted.type("Mine")
        uncommitted.endEdit()
        #expect(await uncommitted.saveSettled() == .written)
        #expect(uncommitted.status == .failed("The change was written, but the git commit failed: index.lock exists"))

        let raced = try MeetingVault()
        let conflicted = makeEditor(raced, gate: gate)
        #expect(conflicted.beginNotesEdit())
        conflicted.type("Mine")
        try raced.externalWrite(runsRewrite)
        conflicted.endEdit()
        #expect(await conflicted.saveSettled() == .conflict)
    }

    @Test func aSymlinkedPathKeysTheDraftAsTheKnowledgeBaseDoes() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let link = FileManager.default.temporaryDirectory.appendingPathComponent("meeting-link-\(UUID().uuidString)")
        try FileManager.default.createSymbolicLink(at: link, withDestinationURL: vault.root)
        defer { try? FileManager.default.removeItem(at: link) }
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, drafts: drafts, gate: gate,
                                url: link.appendingPathComponent(MeetingVault.relativePath))
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        #expect(drafts.draft(for: vault.url)?.text == editor.text)
        #expect(drafts.draftedPaths == [vault.url.standardizedFileURL.path])
        await editor.flush()
        #expect(MeetingFile(text: vault.disk() ?? "").notes == "Mine")
        #expect(drafts.draft(for: vault.url) == nil)
    }

    // MARK: - Another editor of the same file

    /// Another editor of this file (the meeting page leaving, the Knowledge Base page) saved exactly the text
    /// this one holds: it is saved, not changed on disk.
    @Test func theDiskTakingExactlyMyTextIsSavedNotAConflict() throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.beginNotesEdit())
        #expect(editor.type("Mine"))
        try vault.externalWrite(editor.text)
        editor.checkDisk()
        #expect(editor.status == .saved)
        #expect(!editor.isDirty)
        #expect(drafts.draft(for: vault.url) == nil)
    }

    /// The store still holds the draft a leaving editor has just written (its commit has not returned): the
    /// next editor of the file opens it clean and lets the draft go, never as changed on disk.
    @Test func aHeldDraftTheDiskAlreadyHasOpensClean() throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        let typed = heldText()
        holdDraft(typed, in: drafts, for: vault)
        try vault.externalWrite(typed)
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.status == .saved)
        #expect(!editor.isDirty)
        #expect(editor.text == typed)
        #expect(drafts.draft(for: vault.url) == nil)
    }

    // MARK: - One commit per edit

    /// `git` in `repo`, its output.
    @discardableResult
    private func git(_ repo: URL, _ args: [String]) throws -> String {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments = ["git", "-C", repo.path] + args
        let out = Pipe()
        process.standardOutput = out
        process.standardError = Pipe()
        try process.run()
        process.waitUntilExit()
        return String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8) ?? ""
    }

    /// The vault made a git repository with the meeting file committed, and a writer that commits through git.
    private func gitVault(text: String = MeetingFileTests.template) throws -> (MeetingVault, GitService) {
        let vault = try MeetingVault(text: text)
        try git(vault.root, ["init", "-q"])
        try git(vault.root, ["config", "user.email", "test@example.com"])
        try git(vault.root, ["config", "user.name", "Scout Test"])
        try git(vault.root, ["add", "-A"])
        try git(vault.root, ["commit", "-q", "-m", "start"])
        return (vault, GitService(repoURL: vault.root, runner: SystemProcessRunner()))
    }

    /// The app's commits of the meeting file, newest first.
    private func appCommits(_ vault: MeetingVault) throws -> [String] {
        try git(vault.root, ["log", "--format=%s"]).split(separator: "\n").map(String.init)
            .filter { $0.hasPrefix("app: ") }
    }

    private func committed(_ vault: MeetingVault) throws -> String {
        try git(vault.root, ["show", "HEAD:\(MeetingVault.relativePath)"])
    }

    /// Three pauses while taking notes write the file three times; the edit's end makes one commit of it all.
    @Test func threePausesInOneEditAreThreeWritesAndOneCommit() async throws {
        let (vault, service) = try gitVault(), gate = IdleGate()
        let editor = makeEditor(vault, git: service, gate: gate)
        #expect(editor.beginNotesEdit())
        for line in ["Sam is out.", "Sam is out. Priya covers.", "Sam is out. Priya covers. Ship Friday."] {
            #expect(editor.type(line))
            gate.open()
            await editor.settled()
            #expect(MeetingFile(text: vault.disk() ?? "").notes == line, "the pause did not write")
        }
        #expect(try appCommits(vault).isEmpty, "a pause committed")
        #expect(editor.needsFlush, "written and not committed is not flushed yet")
        editor.endEdit()
        await editor.saveSettled()
        #expect(try appCommits(vault) == ["app: edit platform-standup/2026-12-08"])
        #expect(try committed(vault) == vault.disk())
        #expect(!editor.needsFlush)
    }

    /// Back with an edit open and its text written at a pause commits it, as the page leaves.
    @Test func backMidEditCommitsWhatWasWritten() async throws {
        let (vault, service) = try gitVault(), gate = IdleGate()
        let editors = MeetingEditors()
        var stack = BriefingStack()
        stack.push(.meeting(MeetingRef(target: MeetingVault.relativePath, name: "Platform standup", time: nil,
                                       status: nil)))
        let page = try #require(stack.topID)
        let editor = editors.editor(for: page, fileURL: vault.url) { makeEditor(vault, git: service, gate: gate) }
        #expect(editor.beginNotesEdit())
        #expect(editor.type("Sam is out."))
        gate.open()
        await editor.settled()
        #expect(try appCommits(vault).isEmpty)
        stack.back()
        await editors.keep(pages: stack.pageIDs).value
        #expect(try appCommits(vault) == ["app: edit platform-standup/2026-12-08"])
        #expect(MeetingFile(text: try committed(vault)).notes == "Sam is out.")
    }

    /// A run writes the file in the middle of an edit, after a pause wrote it, and has not committed yet: when
    /// the edit ends the app makes no commit, since the file holds the run's bytes, not the ones the app wrote.
    /// The run's own commit then carries the pause's text with its line. What was typed after the run's write
    /// stays unsaved.
    @Test func aConflictMidEditLeavesTheFileToTheRunsCommit() async throws {
        let (vault, service) = try gitVault(), gate = IdleGate()
        let editor = makeEditor(vault, git: service, gate: gate)
        #expect(editor.beginNotesEdit())
        #expect(editor.type("Sam is out."))
        gate.open()
        await editor.settled()
        let written = try #require(vault.disk())
        #expect(editor.type("Sam is out. Priya covers."))
        // The run reads the file as written and adds its line under Synthesis, without committing.
        try vault.externalWrite(written + "- Decided\n")
        editor.checkDisk()
        #expect(editor.status == .changedOnDisk)
        editor.endEdit()
        await editor.saveSettled()
        await editor.flush()
        let ours = try appCommits(vault)
        let appBlobs = try git(vault.root, ["log", "-p", "--format=%s", "--grep=^app: edit"])
        #expect(!appBlobs.contains("- Decided"), "an app commit took the run's line:\n\(appBlobs)")
        #expect(ours.isEmpty, "the app committed the run's bytes: \(ours)")
        // The run's commit of its path finds it staged and carries both.
        try git(vault.root, ["add", "--", MeetingVault.relativePath])
        let status = try git(vault.root, ["diff", "--cached", "--name-only"])
        #expect(status.contains(MeetingVault.relativePath), "nothing left for the run to commit")
        try git(vault.root, ["commit", "-q", "-m", "run: consolidation"])
        let theirs = try committed(vault)
        #expect(theirs.contains("- Decided"))
        #expect(MeetingFile(text: theirs).notes == "Sam is out.")
        #expect(editor.isDirty)
        #expect(editor.text.contains("Priya covers."))
    }

    /// A run's uncommitted change loaded under a clean open edit (a clean reload) is not the app's: the edit's
    /// end and the page's leave make no app commit of it.
    @Test func aCleanReloadOfARunsChangeIsNotCommittedByTheApp() async throws {
        let (vault, service) = try gitVault(), gate = IdleGate()
        let editor = makeEditor(vault, git: service, gate: gate)
        #expect(editor.beginNotesEdit())
        #expect(editor.type("Sam is out."))
        gate.open()
        await editor.settled()
        #expect(!editor.isDirty)
        let written = try #require(vault.disk())
        try vault.externalWrite(written + "- Decided\n")
        editor.checkDisk()
        #expect(editor.text.contains("- Decided"), "the clean editor did not reload the run's change")
        editor.endEdit()
        await editor.flush()
        #expect(try appCommits(vault).isEmpty, "the app committed the run's change")
        #expect(!editor.needsFlush)
    }

    /// Once nothing has been typed for the commit wait, what the open edit wrote is committed, the edit staying
    /// open: a burst of note-taking is one commit, and the vault is not dirty while nobody types.
    @Test func aPauseInTypingCommitsWhatTheOpenEditWrote() async throws {
        let (vault, service) = try gitVault(), gate = IdleGate(), commitGate = IdleGate()
        let editor = makeEditor(vault, git: service, gate: gate, commitGate: commitGate)
        #expect(editor.beginNotesEdit())
        for line in ["Sam is out.", "Sam is out. Priya covers.", "Sam is out. Priya covers. Ship Friday."] {
            #expect(editor.type(line))
            gate.open()
            await editor.settled()
        }
        // Each keystroke started the commit wait again.
        #expect(commitGate.cancelled == 2)
        #expect(try appCommits(vault).isEmpty, "a write committed")
        commitGate.open()
        await editor.commitWaitSettled()
        #expect(try appCommits(vault) == ["app: edit platform-standup/2026-12-08"])
        #expect(MeetingFile(text: try committed(vault)).notes == "Sam is out. Priya covers. Ship Friday.")
        #expect(try git(vault.root, ["status", "--porcelain"]).isEmpty, "the vault is still dirty")
        #expect(editor.editing == .notes, "the commit closed the edit")
        // The edit's end has nothing left to commit.
        editor.endEdit()
        await editor.flush()
        #expect(try appCommits(vault).count == 1)
    }

    /// A file that starts with a UTF-8 byte order mark keeps it through the edit's writes, and the edit's end
    /// still commits them: the commit's byte check takes the mark the save put back.
    @Test func aFileWithAByteOrderMarkIsCommittedByItsEdit() async throws {
        let bom = Data([0xEF, 0xBB, 0xBF])
        let (vault, service) = try gitVault(text: "\u{FEFF}" + MeetingFileTests.template), gate = IdleGate()
        #expect(try Data(contentsOf: vault.url).starts(with: bom))
        let editor = makeEditor(vault, git: service, gate: gate)
        #expect(editor.beginNotesEdit())
        #expect(editor.type("Sam is out."))
        gate.open()
        await editor.settled()
        #expect(try appCommits(vault).isEmpty, "a write inside the edit committed")
        editor.endEdit()
        await editor.flush()
        #expect(try appCommits(vault) == ["app: edit platform-standup/2026-12-08"], "the edit's end did not commit")
        #expect(try git(vault.root, ["status", "--porcelain"]).isEmpty, "the vault is still dirty")
        let disk = try Data(contentsOf: vault.url)
        #expect(disk.starts(with: bom), "the save dropped the byte order mark")
        let text = String(decoding: disk.dropFirst(bom.count), as: UTF8.self)
        #expect(MeetingFile(text: text).notes == "Sam is out.")
        // The committed blob, as bytes: decoding it as a `String` could drop the mark.
        let show = Process()
        show.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        show.arguments = ["git", "-C", vault.root.path, "show", "HEAD:\(MeetingVault.relativePath)"]
        let out = Pipe()
        show.standardOutput = out
        show.standardError = Pipe()
        try show.run()
        let blob = out.fileHandleForReading.readDataToEndOfFile()
        show.waitUntilExit()
        #expect(blob == disk, "the commit does not hold the file as written")
    }

    /// A file the editor finds with bytes some earlier editor wrote and never committed (a crash, a failed
    /// commit) is not committed on a guess: only what this editor writes is.
    @Test func anUncommittedFileFoundAtLoadIsLeftAlone() async throws {
        let (vault, service) = try gitVault(), gate = IdleGate()
        try vault.externalWrite(MeetingFileTests.template.replacingOccurrences(of: "## Notes\n",
                                                                               with: "## Notes\n\nLeft over.\n"))
        let editor = makeEditor(vault, git: service, gate: gate)
        #expect(editor.beginNotesEdit())
        editor.endEdit()
        await editor.flush()
        #expect(try appCommits(vault).isEmpty)
        #expect(!editor.needsFlush)
    }

    /// A change the open box refuses ends the edit: what it wrote before is committed, as at any end.
    @Test func aRefusedChangeCommitsWhatTheEditWrote() async throws {
        let (vault, service) = try gitVault(text: "- Alex\n\n## Notes\n\nSome notes.\n"), gate = IdleGate()
        let editor = makeEditor(vault, git: service, gate: gate)
        #expect(editor.begin(0))
        #expect(editor.type("- Alex, Priya"))
        gate.open()
        await editor.settled()
        #expect(try appCommits(vault).isEmpty)
        #expect(!editor.type("---"))
        await editor.saveSettled()
        #expect(try appCommits(vault) == ["app: edit platform-standup/2026-12-08"], "the refused end did not commit")
        #expect(MeetingFile(text: try committed(vault)).prep.first?.body == "- Alex, Priya")
    }

    /// The Knowledge Base page's own save still commits each save.
    @Test func aSaveWithNoEditOpenCommits() async throws {
        let (vault, service) = try gitVault()
        let writer = KnowledgeBaseFileWriter(scoutDirectory: vault.root, gitService: service)
        try await writer.save(fileURL: vault.url, contents: "# Changed\n", baselineContents: MeetingFileTests.template,
                              label: "platform-standup/2026-12-08")
        #expect(try appCommits(vault) == ["app: edit platform-standup/2026-12-08"])
    }
}

/// How a meeting editor opens its file under a held draft (`KBDraftStore`): moved here from the Knowledge Base
/// editor, which keeps no drafts any more.
@Suite("Meeting file editor: opening under a held draft")
@MainActor
struct MeetingFileEditorLoadTests {
    private func dirty(_ text: String = "edited") -> KBDraft {
        KBDraft(text: text, originalText: "original",
                baselineContents: "original", baselineDate: Date(timeIntervalSince1970: 1))
    }

    @Test("reopening a file restores its unsaved draft over disk, baseline included")
    func openRestoresDraft() {
        let result = MeetingFileEditor.resolveLoad(
            diskText: "changed on disk", fileExists: true, diskDate: Date(), stashed: dirty())
        // The baseline is what the user typed against, so saving still
        // reports the external change instead of overwriting it.
        #expect(result == .editing(dirty(), restored: true))
    }

    @Test("a clean stash is ignored and disk wins")
    func cleanStashIgnored() {
        let date = Date(timeIntervalSince1970: 5)
        let result = MeetingFileEditor.resolveLoad(
            diskText: "disk", fileExists: true, diskDate: date,
            stashed: .fromDisk("old", date: nil))
        #expect(result == .editing(.fromDisk("disk", date: date), restored: false))
    }

    /// The draft was saved by the editor that held it before its own store entry was cleared: the file opens
    /// clean, never as an unsaved draft that then "changed on disk".
    @Test("a held draft the disk already has opens clean")
    func aDraftTheDiskHasOpensClean() {
        let date = Date(timeIntervalSince1970: 5)
        let held = KBDraft(text: "typed", originalText: "before", baselineContents: "before", baselineDate: nil)
        let result = MeetingFileEditor.resolveLoad(diskText: "typed", fileExists: true, diskDate: date, stashed: held)
        #expect(result == .editing(.fromDisk("typed", date: date), restored: false))
    }

    @Test("a file that exists but can't be read is unreadable")
    func unreadable() {
        #expect(MeetingFileEditor.resolveLoad(diskText: nil, fileExists: true, diskDate: nil, stashed: nil) == .unreadable)
    }
}
