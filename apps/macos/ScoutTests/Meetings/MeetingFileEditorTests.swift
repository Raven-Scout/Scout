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

/// A git whose commit always fails, as when a run holds git's lock.
private struct MeetingFailingGit: GitServiceProtocol {
    struct Failure: LocalizedError { var errorDescription: String? { "index.lock exists" } }
    func commitPaths(_ relPaths: [String], message: String) async throws { throw Failure() }
}

/// The idle wait, opened by the test: no test waits on a clock. Every wait the editor starts is held until
/// `open()`; an `open()` with nobody waiting lets the next wait through. A cancelled wait throws.
@MainActor
private final class IdleGate {
    private var waiting: [UUID: CheckedContinuation<Void, Error>] = [:]
    private var opens = 0

    nonisolated var sleep: @Sendable (Duration) async throws -> Void {
        { [self] _ in try await self.wait() }
    }

    func open() {
        if waiting.isEmpty { opens += 1; return }
        let all = waiting.values
        waiting = [:]
        for continuation in all { continuation.resume() }
    }

    private func wait() async throws {
        let id = UUID()
        try await withTaskCancellationHandler {
            try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                if Task.isCancelled { continuation.resume(throwing: CancellationError()); return }
                if opens > 0 { opens -= 1; continuation.resume(); return }
                waiting[id] = continuation
            }
        } onCancel: {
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

@MainActor
@Suite("Meeting file editor")
struct MeetingFileEditorTests {
    private let label = "platform-standup/2026-12-08"
    private var commit: MeetingCommitLog.Commit {
        .init(paths: [MeetingVault.relativePath], message: "app: edit platform-standup/2026-12-08")
    }

    private func makeEditor(
        _ vault: MeetingVault, git: GitServiceProtocol? = nil, drafts: KBDraftStore? = nil,
        gate: IdleGate, url: URL? = nil
    ) -> MeetingFileEditor {
        let editor = MeetingFileEditor(
            fileURL: url ?? vault.url, label: label,
            writer: KnowledgeBaseFileWriter(scoutDirectory: vault.root, gitService: git),
            drafts: drafts ?? KBDraftStore(), idle: .seconds(2), sleep: gate.sleep)
        editor.load()
        return editor
    }

    /// The template with "- Decided" written under Synthesis, as a consolidation run would.
    private var runsRewrite: String {
        MeetingFileTests.template.replacingOccurrences(
            of: "<!-- Scout fills this after the meeting during consolidation -->\n",
            with: "<!-- Scout fills this after the meeting during consolidation -->\n- Decided\n")
    }

    @Test func typingSavesAfterTheIdleTime() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.status == .saved)
        #expect(editor.beginEdit(of: editor.file.prep[1]))
        editor.type("- Book the room")
        #expect(editor.status == .pending)
        #expect(vault.disk() == MeetingFileTests.template)
        gate.open()
        await editor.settled()
        #expect(MeetingFile(text: vault.disk() ?? "").prep[1].body == "- Book the room")
        #expect(editor.status == .saved)
        #expect(await git.commits == [commit])
    }

    @Test func typingAgainRestartsTheWait() async throws {
        let vault = try MeetingVault(), git = MeetingCommitLog(), gate = IdleGate()
        let editor = makeEditor(vault, git: git, gate: gate)
        #expect(editor.beginEdit(of: editor.file.prep[1]))
        editor.type("- Book")
        editor.type("- Book the room")
        gate.open()
        await editor.settled()
        #expect(MeetingFile(text: vault.disk() ?? "").prep[1].body == "- Book the room")
        #expect(await git.commits == [commit])
        #expect(editor.status == .saved)
    }

    @Test func endEditSavesAtOnce() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginEdit(of: editor.file.prep[1]))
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
        #expect(editor.beginEdit(of: editor.file.prep[1]))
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

    @Test func aHeldDraftWinsOnLoad() throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        let held = MeetingFileTests.template.replacingOccurrences(of: "- Release plan", with: "- Release plan, held")
        drafts.update(KBDraft(text: held, originalText: MeetingFileTests.template,
                              baselineContents: MeetingFileTests.template,
                              baselineDate: GuardedFileWrite.fsModificationDate(vault.url)), for: vault.url)
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        #expect(editor.text == held)
        #expect(editor.file.prep[3].body == "- Release plan, held\n- On-call rota")
        #expect(editor.isDirty)
        #expect(editor.status == .pending)
    }

    @Test func aMissingFileSaysSo() async throws {
        let vault = try MeetingVault(text: nil), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.status == .missing)
        #expect(!editor.beginNotesEdit())
        #expect(editor.editing == nil)
        editor.type("Mine")
        #expect(editor.text == "")
        await editor.flush()
        #expect(!FileManager.default.fileExists(atPath: vault.url.path))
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

    // MARK: - Edit sessions

    @Test func beginningANotesEditEndsThePartEdit() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let part = editor.file.prep[1]
        #expect(editor.beginEdit(of: part))
        #expect(editor.editing == .part(lines: part.lines))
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

    @Test func typingWithNoOpenEditDoesNothing() throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let drafts = KBDraftStore()
        let editor = makeEditor(vault, drafts: drafts, gate: gate)
        editor.type("Mine")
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
        if let part = editor.file.prep.first { #expect(!editor.beginEdit(of: part)) }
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
            editor.type(typed)
        }
        #expect(editor.text == once)
        await editor.flush()
        #expect(vault.disk() == once)
    }

    @Test func aRewriteDuringAnOpenEditIsAConflictAndReloadClosesTheEdit() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        #expect(editor.beginEdit(of: editor.file.prep[1]))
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
        editor.type("Mine, and more")
        #expect(editor.text.contains("Mine, and more"))
        #expect(drafts.draft(for: vault.url)?.text == editor.text)
        gate.open()
        await editor.settled()
        #expect(editor.status == .changedOnDisk)
        #expect(vault.disk() == runsRewrite)
        #expect(await git.commits.isEmpty)
    }

    @Test func aChangeTheFileRefusesEndsTheEditAndKeepsTheText() async throws {
        // A file with no frontmatter whose first line is a part: a write that leaves `---` first is refused.
        let vault = try MeetingVault(text: "- Alex\n\n## Notes\n\nSome notes.\n"), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        let part = try #require(editor.file.prep.first)
        #expect(part.lines.lowerBound == 0)
        #expect(editor.beginEdit(of: part))
        editor.type("- Alex, Priya")
        let before = editor.text
        editor.type("---")
        #expect(editor.editing == nil)
        #expect(editor.text == before)
        #expect(editor.file.prep.first?.body == "- Alex, Priya")
        guard case .failed = editor.status else {
            Issue.record("expected a failed status, got \(editor.status)")
            return
        }
        await editor.flush()
        #expect(vault.disk() == before)
    }

    @Test func eachSaveIsHandedToThePage() async throws {
        let vault = try MeetingVault(), gate = IdleGate()
        let editor = makeEditor(vault, gate: gate)
        var changes: [VaultChange?] = []
        editor.onSaved = { changes.append($0) }
        #expect(editor.beginNotesEdit())
        editor.type("Mine")
        await editor.flush()
        #expect(changes.count == 1)
        #expect(changes.first??.actionName == "Edit Note")
    }
}
