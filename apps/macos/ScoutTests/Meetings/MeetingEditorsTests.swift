import Foundation
import Testing
@testable import Scout

/// A git whose commit waits until the test opens it: a save that has written the file but not returned.
private actor GatedGit: GitServiceProtocol {
    private var waiting: [CheckedContinuation<Void, Never>] = []
    private var isOpen = false
    private(set) var asked = 0
    func commitPaths(_ relPaths: [String], message: String) async throws {
        asked += 1
        guard !isOpen else { return }
        await withCheckedContinuation { waiting.append($0) }
    }
    func open() {
        isOpen = true
        waiting.forEach { $0.resume() }
        waiting = []
    }
}

/// A git whose commit always fails, as when a run holds git's lock.
private actor FailingGit: GitServiceProtocol {
    struct Failure: LocalizedError { var errorDescription: String? { "index.lock exists" } }
    func commitPaths(_ relPaths: [String], message: String) async throws { throw Failure() }
}

/// One meeting file editor per meeting page on the stack, held outside the page view (`MeetingEditors`): a page
/// pushed over it and gone back from finds the same editor with its unsaved text; a page that leaves the stack
/// has its text saved, then its editor dropped. Temporary vaults only.
@MainActor
@Suite("Meeting editors")
struct MeetingEditorsTests {
    private static let relativePath = "knowledge-base/work/meetings/platform-standup/2026-12-08.md"
    private static let ref = MeetingRef(target: relativePath, name: "Platform standup", time: "09:30", status: nil)

    /// A temporary vault with the template meeting file. Never the real vault.
    private struct Vault {
        let root: URL
        let url: URL
        init() throws {
            root = FileManager.default.temporaryDirectory
                .appendingPathComponent("meeting-editors-\(UUID().uuidString)").resolvingSymlinksInPath()
            url = root.appendingPathComponent(MeetingEditorsTests.relativePath)
            try FileManager.default.createDirectory(at: url.deletingLastPathComponent(),
                                                    withIntermediateDirectories: true)
            try Data(MeetingFileTests.template.utf8).write(to: url)
        }
        func disk() -> String { (try? String(contentsOf: url, encoding: .utf8)) ?? "" }
        func tearDown() { try? FileManager.default.removeItem(at: root) }
    }

    /// The page's editor, made as the page makes it: loaded, with an idle wait no test reaches.
    private func editor(_ editors: MeetingEditors, page: Int, _ vault: Vault,
                        git: GitServiceProtocol? = nil, drafts: KBDraftStore? = nil) -> MeetingFileEditor {
        editors.editor(for: page, fileURL: vault.url) {
            let made = MeetingFileEditor(fileURL: vault.url, label: "platform-standup/2026-12-08",
                                         writer: KnowledgeBaseFileWriter(scoutDirectory: vault.root, gitService: git),
                                         drafts: drafts ?? KBDraftStore(), idle: .seconds(3600))
            made.load()
            return made
        }
    }

    /// The meeting's page on top of a stack, its editor holding "Sam needs two more days." unsaved.
    private func typedOnTop(_ editors: MeetingEditors, _ vault: Vault, git: GitServiceProtocol? = nil,
                            drafts: KBDraftStore? = nil) throws
        -> (BriefingStack, MeetingFileEditor, Int) {
        var stack = BriefingStack()
        stack.push(.meeting(Self.ref))
        let page = try #require(stack.topID)
        let made = editor(editors, page: page, vault, git: git, drafts: drafts)
        #expect(made.beginNotesEdit())
        #expect(made.type("Sam needs two more days."))
        #expect(made.isDirty)
        return (stack, made, page)
    }

    @Test func aPagePushedOverAndBackKeepsTheEditorAndItsText() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        var (stack, typed, page) = try typedOnTop(editors, vault)
        stack.push(.note("people/priya"))
        await editors.keep(pages: stack.pageIDs).value
        stack.back()
        await editors.keep(pages: stack.pageIDs).value
        #expect(stack.topID == page)
        let back = try #require(editors.editor(for: page))
        #expect(back === typed)
        #expect(back.isDirty)
        #expect(back.text.contains("Sam needs two more days."))
        // Asking again for the same file gives the kept editor, not a new one that reads the disk.
        #expect(editor(editors, page: page, vault) === typed)
    }

    @Test func aPageLeavingTheStackIsSavedThenDropped() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        var (stack, typed, page) = try typedOnTop(editors, vault)
        stack.back()
        await editors.keep(pages: stack.pageIDs).value
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
        #expect(!typed.isDirty)
        #expect(editors.editor(for: page) == nil)
    }

    @Test func aHomeRequestSavesADirtyEditor() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        var (stack, _, page) = try typedOnTop(editors, vault)
        stack.push(.note("people/priya"))
        stack.popToList()
        await editors.keep(pages: stack.pageIDs).value
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
        #expect(editors.editor(for: page) == nil)
    }

    @Test func anEditorForAnotherFileIsSavedBeforeItIsReplaced() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let other = try Vault(); defer { other.tearDown() }
        let editors = MeetingEditors()
        let (_, typed, page) = try typedOnTop(editors, vault)
        let replaced = editor(editors, page: page, other)
        #expect(replaced !== typed)
        await editors.settled()
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
    }

    @Test func theSameMeetingOpenedAgainWhileItsEditorSavesGetsThatEditor() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        let git = GatedGit()
        var (stack, typed, page) = try typedOnTop(editors, vault, git: git)
        stack.back()
        let leaving = editors.keep(pages: stack.pageIDs)
        // The save has written the file and waits on its commit.
        for _ in 0..<200 where await git.asked == 0 { try await Task.sleep(for: .milliseconds(10)) }
        #expect(await git.asked == 1)
        stack.push(.meeting(Self.ref))
        let again = try #require(stack.topID)
        #expect(again != page)
        let reopened = editor(editors, page: again, vault, git: git)
        #expect(reopened === typed, "a second editor was built for the file while the first one saved")
        #expect(editors.leavingCount == 0)
        await git.open()
        await leaving.value
        // Its save landing does not drop it from the page that has it now.
        #expect(editors.editor(for: again) === typed)
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
    }

    @Test func savesThatLandLeaveNothingBehind() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        var (stack, _, _) = try typedOnTop(editors, vault)
        stack.back()
        await editors.keep(pages: stack.pageIDs).value
        #expect(editors.leavingCount == 0)
    }

    @Test func aSaveThatMeetsARunsWriteAsItsPageLeavesIsReported() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        let feedback = VaultUndoController()
        editors.problems = feedback
        var (stack, typed, _) = try typedOnTop(editors, vault)
        // A run rewrites the file under the unsaved text.
        try Data((MeetingFileTests.template + "\nA run's line.\n").utf8).write(to: vault.url)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: 60)],
                                              ofItemAtPath: vault.url.path)
        stack.back()
        await editors.keep(pages: stack.pageIDs).value
        #expect(typed.isDirty)
        let problem = try #require(feedback.problem)
        #expect(problem.title.hasPrefix("Your changes to Platform standup"))
        #expect(problem.title.hasSuffix("were not saved"))
        #expect(problem.message.hasPrefix("They are kept as a draft."))
    }

    @Test func aSaveThatLandsAsItsPageLeavesIsNotReported() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        let feedback = VaultUndoController()
        editors.problems = feedback
        var (stack, _, _) = try typedOnTop(editors, vault)
        stack.back()
        await editors.keep(pages: stack.pageIDs).value
        #expect(feedback.problem == nil)
    }

    /// The view that owned the holder is gone (a sidebar switch) while a page's save is still on its way: the
    /// save that then fails is told all the same.
    @Test func aSaveThatFailsAfterItsHolderIsGoneIsStillReported() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let git = GatedGit()
        let feedback = VaultUndoController()
        var editors: MeetingEditors? = MeetingEditors()
        editors?.problems = feedback
        let (_, typed, _) = try typedOnTop(try #require(editors), vault, git: git)
        // A first save writes the file and waits on its commit.
        let first = Task { await typed.flush() }
        for _ in 0..<200 where await git.asked == 0 { try await Task.sleep(for: .milliseconds(10)) }
        #expect(await git.asked == 1)
        #expect(typed.type("Sam needs two more days. Priya too."))
        // A run rewrites the file under the newer text.
        try Data((MeetingFileTests.template + "\nA run's line.\n").utf8).write(to: vault.url)
        try FileManager.default.setAttributes([.modificationDate: Date(timeIntervalSinceNow: 60)],
                                              ofItemAtPath: vault.url.path)
        // The view goes: every editor is let go of, then the holder with it.
        let leaving = try #require(editors).keep(pages: [])
        editors = nil
        await git.open()
        await first.value
        await leaving.value
        #expect(typed.isDirty)
        let problem = try #require(feedback.problem, "the failed save was not told")
        #expect(problem.title.hasSuffix("were not saved"))
    }

    // MARK: - Quit

    /// Quit right after typing: the meeting editors save first, so the prompt has nothing to ask about, and the
    /// text is in the file with its edit still open.
    /// Quit's own path (`AppDelegate.leftUnsavedAfterFlushing`, which flushes the live holders' editors):
    /// the typed text is saved and committed, and nothing is left to ask about.
    @Test func quitSavesTypedTextBeforeItAsks() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors(), drafts = KBDraftStore()
        let (_, typed, _) = try typedOnTop(editors, vault, drafts: drafts)
        #expect(drafts.unsavedFileNames == ["2026-12-08.md"])
        // Quit flushes the live holders: this one is among them, and needs it. Only this holder is flushed
        // here, so the suites running alongside keep their pending saves.
        #expect(MeetingEditors.liveHolders.contains { $0 === editors })
        #expect(MeetingEditors.anyNeedsFlush)
        let left = await AppDelegate.leftUnsavedAfterFlushing(holders: [editors], drafts: drafts, slots: SlotDraftStore(),
                                                              within: .seconds(60))
        #expect(left.notes.isEmpty, "Quit would still ask about \(left.notes)")
        #expect(left.uncommitted.isEmpty, "Quit lists \(left.uncommitted) as not committed")
        #expect(!typed.hasUncommittedWrite)
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
        #expect(!typed.needsFlush)
        withExtendedLifetime(editors) {}
    }

    @Test func quitStillAsksAboutTextThatCouldNotBeSaved() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors(), drafts = KBDraftStore()
        let (_, typed, _) = try typedOnTop(editors, vault, drafts: drafts)
        try Data((MeetingFileTests.template + "\nA run's line.\n").utf8).write(to: vault.url)
        let left = await AppDelegate.leftUnsavedAfterFlushing(holders: [editors], drafts: drafts, slots: SlotDraftStore(),
                                                              within: .seconds(60))
        #expect(left.notes == ["2026-12-08.md"])
        #expect(typed.status == .changedOnDisk)
        #expect(vault.disk().contains("A run's line."))
        #expect(AppDelegate.quitMessage(left).contains("(2026-12-08.md). Quitting discards them."))
        withExtendedLifetime(editors) {}
    }

    /// Text written whose commit failed is not "discarded" by Quit: the alert says it is saved, not committed.
    @Test func quitSaysWrittenTextWithoutItsCommitIsSaved() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors(), drafts = KBDraftStore()
        let (_, typed, _) = try typedOnTop(editors, vault, git: FailingGit(), drafts: drafts)
        let left = await AppDelegate.leftUnsavedAfterFlushing(holders: [editors], drafts: drafts, slots: SlotDraftStore(),
                                                              within: .seconds(60))
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
        #expect(typed.hasUncommittedWrite)
        #expect(left.notes.isEmpty)
        #expect(left.uncommitted.contains("Platform standup"))
        let mine = AppDelegate.Unsaved(notes: [], slots: [], uncommitted: ["Platform standup"])
        #expect(AppDelegate.quitMessage(mine) == "1 meeting file is saved but not committed to git yet "
                + "(Platform standup). Quitting keeps the text; the file's next commit includes it.")
        #expect(!AppDelegate.quitMessage(mine).contains("discards"))
        withExtendedLifetime(editors) {}
    }

    /// The flush is bounded: with git held, Quit's path returns while the save is still under way, well within
    /// a generous bound (a flush that ignores its limit fails here rather than hanging). The text is in the file
    /// by then, only its commit is held: Quit lists it as kept, not discarded.
    @Test func quitWaitsForSavesOnlySoLong() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors(), drafts = KBDraftStore(), git = GatedGit()
        let (_, typed, _) = try typedOnTop(editors, vault, git: git, drafts: drafts)
        let clock = ContinuousClock(), started = clock.now
        let flushed = Task { @MainActor in
            await AppDelegate.leftUnsavedAfterFlushing(holders: [editors], drafts: drafts, slots: SlotDraftStore(),
                                                       within: .milliseconds(300))
        }
        // The commit stays held until the flush returns, so a flush that honours its limit always finds it held,
        // however slow the runner (CI's starved main actor once took 40 s to fire a 300 ms bound). A flush that
        // ignores its limit waits on the held commit until the safety release at 60 s, and fails below.
        let release = Task { try await Task.sleep(for: .seconds(60)); await git.open() }
        let left = await flushed.value
        #expect(clock.now - started < .seconds(60), "the flush waited for the held commit")
        #expect(typed.needsFlush, "the flush waited for the held commit")
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.", "the write did not land")
        #expect(left.notes.isEmpty, "Quit says quitting discards \(left.notes)")
        #expect(left.uncommitted == ["Platform standup"])
        #expect(!AppDelegate.quitMessage(left).contains("discards"))
        release.cancel()
        await git.open()
        await typed.flush()
        #expect(!typed.needsFlush)
        withExtendedLifetime(editors) {}
    }

    /// Quit lists only the meeting files of the holders it flushed: another holder's file waiting for its commit
    /// is not among them.
    @Test func quitListsOnlyTheHoldersItFlushed() async throws {
        let vault = try Vault(), other = try Vault(); defer { vault.tearDown(); other.tearDown() }
        let editors = MeetingEditors(), others = MeetingEditors()
        let (_, failed, _) = try typedOnTop(others, other, git: FailingGit())
        await failed.flush()
        #expect(failed.hasUncommittedWrite)
        _ = try typedOnTop(editors, vault)
        let left = await AppDelegate.leftUnsavedAfterFlushing(holders: [editors], drafts: KBDraftStore(),
                                                              slots: SlotDraftStore(), within: .seconds(60))
        #expect(left.uncommitted.isEmpty, "Quit lists \(left.uncommitted) from a holder it did not flush")
        withExtendedLifetime((editors, others)) {}
    }

    /// A commit that fails as the page leaves is told, not dropped: the text is in the file, its commit is not.
    @Test func aCommitThatFailsAsItsPageLeavesIsReported() async throws {
        let vault = try Vault(); defer { vault.tearDown() }
        let editors = MeetingEditors()
        let feedback = VaultUndoController()
        editors.problems = feedback
        var (stack, _, _) = try typedOnTop(editors, vault, git: FailingGit())
        stack.back()
        await editors.keep(pages: stack.pageIDs).value
        #expect(MeetingFile(text: vault.disk()).notes == "Sam needs two more days.")
        let problem = try #require(feedback.problem, "the failed commit was not told")
        #expect(problem.kind == .committedOnDiskOnly)
        #expect(problem.title == "Your changes to Platform standup were saved but not committed")
        #expect(problem.message.hasPrefix("The change was written, but the git commit failed."))
    }
}
