import Foundation
import Testing
@testable import Scout

private func listFixture() throws -> Data {
    let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "lab-list", withExtension: "json"))
    return try Data(contentsOf: url)
}

private let scoutctlURL = URL(fileURLWithPath: "/opt/scout/bin/scoutctl")

/// A fake `scoutctl` for both the writer and the list: `lab list` answers with the list
/// fixture, and every other call runs `verb` (by default, an approve-shaped edit of the
/// front page and the timeline).
private func makeRunner(
    _ vault: LabTempVault,
    verb: @escaping @Sendable ([String]) throws -> ProcessResult
) throws -> LabRecordingRunner {
    let list = try listFixture()
    let listArguments = LabService.listArguments
    return LabRecordingRunner { args in
        if args.starts(with: listArguments) {
            return ProcessResult(exitCode: 0, stdout: list, stderr: Data())
        }
        return try verb(args)
    }
}

private func editsTheThread(_ vault: LabTempVault) -> @Sendable ([String]) throws -> ProcessResult {
    { args in
        let verb = args.dropFirst().first ?? "?"
        try vault.append(LabTempVault.front, "\n<!-- \(verb) by alex -->\n")
        try vault.append(LabTempVault.timeline, "- 2026-11-28 10:00 alex: \(verb)\n")
        return .labOK()
    }
}

/// An undo manager outside any run-loop event: the test opens the group by hand.
private func manager() -> UndoManager {
    let m = UndoManager()
    m.groupsByEvent = false
    return m
}

@MainActor
private struct Harness {
    let vault: LabTempVault
    let runner: LabRecordingRunner
    let service: LabService
    let undo = VaultUndoController()
    let actions: LabActions
    let notes: NoteLog

    init(
        verb: ((LabTempVault) -> @Sendable ([String]) throws -> ProcessResult)? = nil,
        failingGit: Bool = false
    ) throws {
        let git: any GitServiceProtocol = failingGit ? LabFailingGit() : LabCommitLog()
        let vault = try LabTempVault()
        let runner = try makeRunner(vault, verb: verb?(vault) ?? editsTheThread(vault))
        let writer = LabWriter(
            scoutctl: { scoutctlURL }, argumentsPrefix: [], vault: vault.root,
            runner: runner, git: git, authorName: { "alex" })
        let service = LabService(
            scoutctl: { scoutctlURL }, argumentsPrefix: [], runner: runner,
            vault: vault.root, fileEvents: NoopFS())
        let notes = NoteLog()
        self.vault = vault
        self.runner = runner
        self.service = service
        self.notes = notes
        self.actions = LabActions(writer: writer, service: service, undo: undo, onNote: { notes.lines.append($0) })
    }

    /// `perform` inside one undo group, as a button click would be.
    func perform(_ op: LabOp, _ m: UndoManager) async -> Bool {
        m.beginUndoGrouping()
        let ok = await actions.perform(op, undoManager: m)
        m.endUndoGrouping()
        return ok
    }

    func listCalls() async -> Int {
        await runner.calls.filter { $0.arguments.starts(with: LabService.listArguments) }.count
    }
}

@MainActor
private final class NoteLog {
    var lines: [String] = []
}

@Suite("LabActions")
@MainActor
struct LabActionsTests {
    private let slug = LabTempVault.slug

    @Test func opForVerb() {
        #expect(LabActions.op(for: .approve, slug: slug, eid: nil) == .approve(slug: slug))
        #expect(LabActions.op(for: .reject, slug: slug, eid: nil) == .reject(slug: slug, reason: nil))
        #expect(LabActions.op(for: .pause, slug: slug, eid: nil) == .pause(slug: slug))
        #expect(LabActions.op(for: .resume, slug: slug, eid: nil) == .resume(slug: slug))
        #expect(LabActions.op(for: .close, slug: slug, eid: nil) == .close(slug: slug, reason: nil))
        #expect(LabActions.op(for: .reopen, slug: slug, eid: nil) == .reopen(slug: slug))
        #expect(LabActions.op(for: .veto, slug: slug, eid: "E2") == .veto(slug: slug, eid: "E2"))
        #expect(LabActions.op(for: .stop, slug: slug, eid: "E2") == .stop(slug: slug, eid: "E2"))
        // An experiment verb without its experiment has nothing to act on.
        #expect(LabActions.op(for: .veto, slug: slug, eid: nil) == nil)
        #expect(LabActions.op(for: .stop, slug: slug, eid: nil) == nil)
        for verb in [LabVerb.edit, .open, .comment] {
            #expect(LabActions.op(for: verb, slug: slug, eid: "E2") == nil)
        }
    }

    @Test func confirmationOnlyForVetoAndStop() throws {
        let veto = try #require(LabActions.confirmation(for: .veto(slug: slug, eid: "E2")))
        #expect(veto.title == "Veto E2?")
        #expect(veto.message == "Scout won't run this experiment. A veto can't be undone.")
        #expect(veto.button == "Veto")
        let stop = try #require(LabActions.confirmation(for: .stop(slug: slug, eid: "E2")))
        #expect(stop.title == "Stop E2?")
        #expect(stop.message == "The running experiment is killed and recorded as stopped by you. This can't be undone.")
        #expect(stop.button == "Stop")
        #expect(LabActions.confirmation(for: .approve(slug: slug)) == nil)
        #expect(LabActions.confirmation(for: .pause(slug: slug)) == nil)
        #expect(LabActions.confirmation(for: .comment(slug: slug, on: .thread, text: "hi")) == nil)
    }

    @Test func performRegistersUndo() async throws {
        let h = try Harness()
        let before = h.vault.bytes(LabTempVault.front)
        let m = manager()

        #expect(await h.perform(.approve(slug: slug), m))
        #expect(m.canUndo)
        #expect(m.undoActionName == "Approve Thread")
        #expect(h.vault.bytes(LabTempVault.front) != before)

        m.undo()
        await h.undo.lastRun?.value
        #expect(h.vault.bytes(LabTempVault.front) == before)
        #expect(h.undo.problem == nil)
    }

    @Test func performVetoNotesNotUndoable() async throws {
        let h = try Harness()
        let m = manager()
        // No undo group: the veto must register nothing (an empty group would read as undoable).
        #expect(await h.actions.perform(.veto(slug: slug, eid: "E2"), undoManager: m))
        #expect(m.canUndo == false)
        #expect(h.undo.latest == nil)
        #expect(h.undo.notice == VaultUndoController.notice(for: "Veto Experiment", .ownerRecord))
    }

    @Test func performFailureSetsAProblem() async throws {
        let h = try Harness(verb: { _ in { _ in .labFailed(1, "Error: cannot approve an active thread\n") } })
        let m = manager()
        #expect(await h.actions.perform(.approve(slug: slug), undoManager: m) == false)
        #expect(h.undo.problem?.message.contains("cannot approve an active thread") == true)
        #expect(h.undo.problem?.title == "Couldn't approve thread")
        #expect(m.canUndo == false)
        // A refusal still re-reads the list, so the page shows what's on disk now.
        #expect(await h.listCalls() == 1)
    }

    @Test func performRefreshesTheList() async throws {
        let h = try Harness()
        #expect(await h.listCalls() == 0)
        #expect(await h.perform(.pause(slug: slug), manager()))
        #expect(await h.listCalls() == 1)
        #expect(h.service.list != nil)
    }

    /// The files are written either way; the owner hears that git didn't take them,
    /// and the write still counts and can still be undone.
    @Test func aFailedCommitStillSucceedsAndSaysSo() async throws {
        let h = try Harness(failingGit: true)
        let m = manager()
        #expect(await h.perform(.approve(slug: slug), m))
        #expect(m.canUndo)
        let problem = try #require(h.undo.problem)
        #expect(problem.kind == .committedOnDiskOnly)
        #expect(problem.title == "Saved, but not committed")
        #expect(problem.message == "index.lock exists")
        #expect(!problem.retryable)
    }

    @Test func aPendingStopPassesItsNoteOn() async throws {
        let h = try Harness(verb: { _ in { _ in .labOK("the stop is pending: the supervisor will stop at its next check\n") } })
        #expect(await h.perform(.stop(slug: slug, eid: "E2"), manager()))
        #expect(h.notes.lines == ["the stop is pending: the supervisor will stop at its next check"])
        #expect(LabActions.noteBanner("the stop is pending: the supervisor will stop at its next check")
                == "The stop is pending: the supervisor will stop at its next check")
    }

    @Test func composerPlaceholders() {
        #expect(LabCommentComposer.placeholder(for: .thread) == "Comment, or start with Q: to ask a new question")
        #expect(LabCommentComposer.placeholder(for: .question("Q3")) == nil)
        #expect(LabCommentComposer.placeholder(for: .experiment("E2")) == nil)
        #expect(LabCommentComposer.accessibilityLabel(for: .thread) == "Comment on this thread")
        #expect(LabCommentComposer.accessibilityLabel(for: .question("Q3")) == "Comment on Q3")
        #expect(LabCommentComposer.accessibilityLabel(for: .experiment("E2")) == "Comment on E2")
    }
}
