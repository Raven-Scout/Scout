import Foundation
import Testing
@testable import Scout

// MARK: - Test doubles (shared with the Lab page tests)

/// A small synthetic vault holding one lab thread, `summary-drift`, with a planned
/// experiment E2 and a running experiment's untracked output folder.
struct LabTempVault {
    static let slug = "summary-drift"
    static let index = "knowledge-base/lab/lab.md"
    static let front = "knowledge-base/lab/summary-drift/summary-drift.md"
    static let timeline = "knowledge-base/lab/summary-drift/summary-drift-timeline.md"
    static let experiment = "knowledge-base/lab/summary-drift/experiments/summary-drift-E2-section-hash.md"
    static let outputText = "knowledge-base/lab/summary-drift/experiments/summary-drift-E2-section-hash/out.txt"
    static let outputNote = "knowledge-base/lab/summary-drift/experiments/summary-drift-E2-section-hash/notes.md"

    let root: URL

    init() throws {
        root = FileManager.default.temporaryDirectory.appendingPathComponent("lab-writer-\(UUID().uuidString)")
        try write(Self.index, "# Lab\n\n- [[summary-drift]]\n")
        try write(Self.front, "---\nstatus: proposed\n---\n# Summary drift\n\nDo summaries drift when a section changes?\n")
        try write(Self.timeline, "# Timeline\n\n- 2026-11-27 09:00 scout: proposed\n")
        try write(Self.experiment, "---\nid: E2\nstatus: planned\n---\n# E2 section hash\n")
        try write(Self.outputText, "step 1\n")
        try write(Self.outputNote, "running notes\n")
    }

    func url(_ rel: String) -> URL { root.appendingPathComponent(rel) }

    func write(_ rel: String, _ text: String) throws {
        let u = url(rel)
        try FileManager.default.createDirectory(at: u.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data(text.utf8).write(to: u)
    }

    func append(_ rel: String, _ text: String) throws {
        try write(rel, (read(rel) ?? "") + text)
    }

    func read(_ rel: String) -> String? { try? String(contentsOf: url(rel), encoding: .utf8) }
    func bytes(_ rel: String) -> Data? { try? Data(contentsOf: url(rel)) }
}

/// Runs a fake `scoutctl`: records each call (and when it started and ended), then lets
/// `respond` change files the way the real verb would and return its result.
///
/// Both actors here take their `nonisolated protocol` conformance in an extension, not on the
/// declaration. Swift 6.2 (Xcode 26.6) copies the protocol's `nonisolated` onto a type that
/// conforms in its declaration; when another file (LabActionsTests' main-actor harness) builds
/// one of these actors before this file is checked, that copy is then rejected as written
/// source: "'nonisolated' modifier cannot be applied to this declaration". Whether it fires
/// depends on how the build batches files, so incremental builds hid it.
actor LabRecordingRunner {
    struct Call: Sendable { let executable: URL; let arguments: [String]; let workingDirectory: URL? }
    nonisolated enum Event: Equatable, Sendable { case start([String]), end([String]) }

    private(set) var calls: [Call] = []
    private(set) var events: [Event] = []
    private let delayMS: Int
    private let respond: @Sendable ([String]) throws -> ProcessResult

    init(delayMS: Int = 0, respond: @escaping @Sendable ([String]) throws -> ProcessResult = { _ in ProcessResult(exitCode: 0, stdout: Data("ok\n".utf8), stderr: Data()) }) {
        self.delayMS = delayMS
        self.respond = respond
    }
}

extension LabRecordingRunner: ProcessRunner {
    func run(executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?) async throws -> ProcessResult {
        calls.append(Call(executable: executable, arguments: arguments, workingDirectory: workingDirectory))
        events.append(.start(arguments))
        if delayMS > 0 { try? await Task.sleep(nanoseconds: UInt64(delayMS) * 1_000_000) }
        let result = try respond(arguments)
        events.append(.end(arguments))
        return result
    }
}

/// A runner that can't start the process at all.
struct LabThrowingRunner: ProcessRunner {
    struct Failure: LocalizedError { var errorDescription: String? { "launch path not accessible" } }
    func run(executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?) async throws -> ProcessResult {
        throw Failure()
    }
}

/// A gated runner that looked for the engine again and still couldn't start it.
struct LabLaunchFailingRunner: ProcessRunner {
    func run(executable: URL, arguments: [String], environment: [String: String], workingDirectory: URL?) async throws -> ProcessResult {
        throw EngineLaunchFailure(details: "\(executable.path): no such file")
    }
}

/// Records `commitPaths` calls. (Conforms in an extension: see `LabRecordingRunner`.)
actor LabCommitLog {
    nonisolated struct Commit: Equatable, Sendable { let paths: [String]; let message: String }
    private(set) var commits: [Commit] = []
    init() {}
}

extension LabCommitLog: GitServiceProtocol {
    func commitPaths(_ relPaths: [String], message: String) async throws {
        commits.append(Commit(paths: relPaths, message: message))
    }
}

/// A git whose commit always fails, as when a run holds git's lock.
struct LabFailingGit: GitServiceProtocol {
    struct Failure: LocalizedError { var errorDescription: String? { "index.lock exists" } }
    func commitPaths(_ relPaths: [String], message: String) async throws { throw Failure() }
}

extension ProcessResult {
    static func labOK(_ stderr: String = "") -> ProcessResult {
        ProcessResult(exitCode: 0, stdout: Data("ok\n".utf8), stderr: Data(stderr.utf8))
    }
    static func labFailed(_ code: Int32, _ stderr: String) -> ProcessResult {
        ProcessResult(exitCode: code, stdout: Data(), stderr: Data(stderr.utf8))
    }
}

private let scoutctlURL = URL(fileURLWithPath: "/opt/scout/bin/scoutctl")
private let prefix = ["--vault-from-cwd"]

private func makeWriter(
    _ vault: LabTempVault,
    _ runner: any ProcessRunner,
    _ git: LabCommitLog? = LabCommitLog(),
    engine: URL? = scoutctlURL,
    author: String = "alex"
) -> LabWriter {
    LabWriter(
        scoutctl: { engine },
        argumentsPrefix: prefix,
        vault: vault.root,
        runner: runner,
        git: git,
        authorName: { author }
    )
}

/// The runner a real owner verb would be: it appends one line to the front page and the
/// timeline, while the running experiment keeps writing its own output folder.
private func verbRunner(_ vault: LabTempVault, delayMS: Int = 0) -> LabRecordingRunner {
    LabRecordingRunner(delayMS: delayMS) { args in
        let verb = args.dropFirst(prefix.count + 1).first ?? "?"
        try vault.append(LabTempVault.front, "\n<!-- \(verb) by alex -->\n")
        try vault.append(LabTempVault.timeline, "- 2026-11-28 10:00 alex: \(verb)\n")
        try vault.append(LabTempVault.outputText, "step 2\n")
        try vault.append(LabTempVault.outputNote, "more notes\n")
        return .labOK()
    }
}

// MARK: - Tests

@Suite("LabWriter")
struct LabWriterTests {
    @Test func argumentsForEveryVerb() {
        let s = "summary-drift"
        func args(_ op: LabOp) -> [String] { LabWriter.arguments(for: op, author: "alex") }
        #expect(args(.approve(slug: s)) == ["lab", "approve", s, "--author", "alex"])
        #expect(args(.reject(slug: s, reason: nil)) == ["lab", "reject", s, "--author", "alex"])
        #expect(args(.reject(slug: s, reason: "out of scope")) == ["lab", "reject", s, "--author", "alex", "--reason", "out of scope"])
        #expect(args(.pause(slug: s)) == ["lab", "pause", s, "--author", "alex"])
        #expect(args(.resume(slug: s)) == ["lab", "resume", s, "--author", "alex"])
        #expect(args(.close(slug: s, reason: nil)) == ["lab", "close", s, "--author", "alex"])
        #expect(args(.close(slug: s, reason: "answered")) == ["lab", "close", s, "--author", "alex", "--reason", "answered"])
        #expect(args(.reopen(slug: s)) == ["lab", "reopen", s, "--author", "alex"])
        #expect(args(.comment(slug: s, on: .thread, text: "Nice")) == ["lab", "comment", s, "--on", "thread", "--author", "alex", "--text", "Nice"])
        #expect(args(.comment(slug: s, on: .question("Q3"), text: "Why?")) == ["lab", "comment", s, "--on", "Q3", "--author", "alex", "--text", "Why?"])
        #expect(args(.comment(slug: s, on: .experiment("E2"), text: "Go")) == ["lab", "comment", s, "--on", "E2", "--author", "alex", "--text", "Go"])
        #expect(args(.veto(slug: s, eid: "E2")) == ["lab", "veto", s, "E2", "--author", "alex"])
        #expect(args(.stop(slug: s, eid: "E2")) == ["lab", "experiment", "stop", s, "E2", "--author", "alex"])
    }

    @Test func opNamesAndUndoability() {
        let s = "summary-drift"
        #expect(LabOp.approve(slug: s).actionName == "Approve Thread")
        #expect(LabOp.pause(slug: s).actionName == "Pause Thread")
        #expect(LabOp.comment(slug: s, on: .thread, text: "x").actionName == "Comment")
        #expect(LabOp.stop(slug: s, eid: "E2").verb == "stop")
        #expect(LabOp.veto(slug: s, eid: "E2").slug == s)
        #expect(LabOp.approve(slug: s).isUndoable)
        #expect(!LabOp.comment(slug: s, on: .thread, text: "x").isUndoable)
        #expect(LabOp.comment(slug: s, on: .thread, text: "x").notUndoable == .labComment)
        #expect(!LabOp.veto(slug: s, eid: "E2").isUndoable)
        #expect(!LabOp.stop(slug: s, eid: "E2").isUndoable)
    }

    @Test func scoutIsAReservedAuthor() throws {
        #expect(throws: LabWriterError.reservedAuthor) { try LabWriter.authorHandle("Scout") }
        #expect(throws: LabWriterError.reservedAuthor) { try LabWriter.authorHandle("scout") }
        #expect(try LabWriter.authorHandle("Alex Smith") == CommentAuthor.handle("Alex Smith"))
    }

    @Test func aReservedAuthorRunsNothing() async throws {
        let vault = try LabTempVault()
        let runner = verbRunner(vault)
        let writer = makeWriter(vault, runner, author: "Scout")
        await #expect(throws: LabWriterError.reservedAuthor) { try await writer.submit(.approve(slug: LabTempVault.slug)) }
        #expect(await runner.calls.isEmpty)
    }

    @Test func aVerbCommitsOnlyTheFilesItChanged() async throws {
        let vault = try LabTempVault()
        let runner = verbRunner(vault)
        let git = LabCommitLog()
        let result = try await makeWriter(vault, runner, git).submit(.approve(slug: LabTempVault.slug))

        let call = try #require(await runner.calls.first)
        #expect(call.executable == scoutctlURL)
        #expect(call.arguments == prefix + ["lab", "approve", "summary-drift", "--author", "alex"])
        #expect(await git.commits == [.init(
            paths: [LabTempVault.timeline, LabTempVault.front],
            message: "lab: approve summary-drift")])
        let change = try #require(result.change)
        #expect(change.actionName == "Approve Thread")
        #expect(Set(change.urls.map(\.lastPathComponent)) == ["summary-drift.md", "summary-drift-timeline.md"])
        #expect(result.undoUnavailable == nil)
        #expect(result.note == nil)
        #expect(result.commitFailed == nil)
    }

    @Test func aFailedCommitIsReported() async throws {
        let vault = try LabTempVault()
        let result = try await LabWriter(
            scoutctl: { scoutctlURL }, argumentsPrefix: prefix, vault: vault.root,
            runner: verbRunner(vault), git: LabFailingGit(), authorName: { "alex" }
        ).submit(.approve(slug: LabTempVault.slug))
        #expect(result.commitFailed == "index.lock exists")
        #expect(result.change != nil)
        #expect(vault.read(LabTempVault.front)?.contains("<!-- approve by alex -->") == true)
    }

    @Test func aNewTimelineShardIsCommittedToo() async throws {
        let vault = try LabTempVault()
        let shard = "knowledge-base/lab/summary-drift/summary-drift-timeline-2026-11.md"
        let runner = LabRecordingRunner { _ in
            try vault.write(shard, "- 2026-11-28 10:00 alex: resume\n")
            return .labOK()
        }
        let git = LabCommitLog()
        let result = try await makeWriter(vault, runner, git).submit(.resume(slug: LabTempVault.slug))
        #expect(await git.commits.map(\.paths) == [[shard]])
        let change = try #require(result.change)
        try change.undo()
        #expect(vault.read(shard) == nil)
    }

    @Test func aCommentCommitsWithItsTarget() async throws {
        let vault = try LabTempVault()
        let git = LabCommitLog()
        let writer = makeWriter(vault, verbRunner(vault), git)
        _ = try await writer.submit(.comment(slug: LabTempVault.slug, on: .question("Q3"), text: "Which sections?"))
        _ = try await writer.submit(.comment(slug: LabTempVault.slug, on: .thread, text: "Thanks"))
        #expect(await git.commits.map(\.message) == ["lab: comment summary-drift Q3", "lab: comment summary-drift thread"])
    }

    @Test func aRefusedVerbChangesNothing() async throws {
        let vault = try LabTempVault()
        let before = [LabTempVault.index, LabTempVault.front, LabTempVault.timeline, LabTempVault.experiment].map(vault.bytes)
        let runner = LabRecordingRunner { _ in .labFailed(1, "Error: cannot pause a closed thread\n") }
        let git = LabCommitLog()
        await #expect(throws: LabWriterError.cliNonZeroExit(exitCode: 1, message: "cannot pause a closed thread")) {
            try await makeWriter(vault, runner, git).submit(.pause(slug: LabTempVault.slug))
        }
        #expect(await git.commits.isEmpty)
        #expect([LabTempVault.index, LabTempVault.front, LabTempVault.timeline, LabTempVault.experiment].map(vault.bytes) == before)
    }

    @Test func theEngineMessageIsItsLastLine() {
        #expect(LabWriter.engineMessage("warning: slow lock\nError: lock timeout on summary-drift\n\n", exitCode: 1)
                == "lock timeout on summary-drift")
        #expect(LabWriter.engineMessage("", exitCode: 3) == "Scout's engine refused the change (exit 3).")
    }

    @Test func aGatedEngineRunsNothing() async throws {
        let vault = try LabTempVault()
        let runner = verbRunner(vault)
        let git = LabCommitLog()
        await #expect(throws: LabWriterError.processFailed("the Scout engine isn't ready")) {
            try await makeWriter(vault, runner, git, engine: nil).submit(.approve(slug: LabTempVault.slug))
        }
        #expect(await runner.calls.isEmpty)
        #expect(await git.commits.isEmpty)
    }

    @Test func aRunnerThatThrowsIsProcessFailed() async throws {
        let vault = try LabTempVault()
        await #expect(throws: LabWriterError.processFailed("launch path not accessible")) {
            try await makeWriter(vault, LabThrowingRunner()).submit(.approve(slug: LabTempVault.slug))
        }
    }

    @Test func anEngineThatCantBeStartedIsEngineNotStarted() async throws {
        let vault = try LabTempVault()
        let before = vault.bytes(LabTempVault.front)
        await #expect(throws: LabWriterError.engineNotStarted) {
            try await makeWriter(vault, LabLaunchFailingRunner()).submit(.approve(slug: LabTempVault.slug))
        }
        #expect(vault.bytes(LabTempVault.front) == before)
    }

    @Test func undoRestoresTheBytes() async throws {
        let vault = try LabTempVault()
        let frontBefore = vault.bytes(LabTempVault.front)
        let git = LabCommitLog()
        let writer = makeWriter(vault, verbRunner(vault), git)
        let result = try await writer.submit(.approve(slug: LabTempVault.slug))
        #expect(vault.bytes(LabTempVault.front) != frontBefore)

        try await writer.restore(try #require(result.change), .undo)
        #expect(vault.bytes(LabTempVault.front) == frontBefore)
        #expect(await git.commits.last?.message == "app: undo approve thread")
    }

    @Test func undoAfterARunEditIsStale() async throws {
        let vault = try LabTempVault()
        let writer = makeWriter(vault, verbRunner(vault))
        let result = try await writer.submit(.approve(slug: LabTempVault.slug))
        let runLine = "- 2026-11-28 10:05 scout: started E2\n"
        try vault.append(LabTempVault.timeline, runLine)

        await #expect(throws: VaultWriteError.undoStale(file: "summary-drift-timeline.md")) {
            try await writer.restore(try #require(result.change), .undo)
        }
        #expect(vault.read(LabTempVault.timeline)?.hasSuffix(runLine) == true)
        #expect(vault.read(LabTempVault.front)?.contains("<!-- approve by alex -->") == true)
    }

    @Test func vetoAndStopAreNotUndoable() async throws {
        let vault = try LabTempVault()
        let runner = LabRecordingRunner { args in
            if args.contains("veto") {
                try vault.write(LabTempVault.experiment, "---\nid: E2\nstatus: vetoed\n---\n# E2 section hash\n")
                try vault.append(LabTempVault.timeline, "- 2026-11-28 10:00 alex: veto E2\n")
            }
            return .labOK()
        }
        let git = LabCommitLog()
        let writer = makeWriter(vault, runner, git)

        let veto = try await writer.submit(.veto(slug: LabTempVault.slug, eid: "E2"))
        #expect(veto.change == nil)
        #expect(veto.undoUnavailable == .ownerRecord)
        #expect(await git.commits == [.init(
            paths: [LabTempVault.experiment, LabTempVault.timeline],
            message: "lab: veto summary-drift E2")])

        let stop = try await writer.submit(.stop(slug: LabTempVault.slug, eid: "E2"))
        #expect(stop.change == nil)
        #expect(stop.undoUnavailable == .ownerRecord)
        #expect(await git.commits.count == 1)   // the stop changed no vault file
    }

    @Test func stopPendingIsPassedOn() async throws {
        let vault = try LabTempVault()
        let runner = LabRecordingRunner { _ in .labOK("the stop is pending: the supervisor will stop at its next check\n") }
        let result = try await makeWriter(vault, runner).submit(.stop(slug: LabTempVault.slug, eid: "E2"))
        #expect(result.note == "the stop is pending: the supervisor will stop at its next check")

        let quiet = try await makeWriter(vault, LabRecordingRunner()).submit(.stop(slug: LabTempVault.slug, eid: "E2"))
        #expect(quiet.note == nil)
    }

    @Test func writesAreSerialised() async throws {
        let vault = try LabTempVault()
        let runner = verbRunner(vault, delayMS: 80)
        let writer = makeWriter(vault, runner)
        async let first = writer.submit(.pause(slug: LabTempVault.slug))
        async let second = writer.submit(.comment(slug: LabTempVault.slug, on: .thread, text: "hi"))
        _ = try await (first, second)

        let events = await runner.events
        #expect(events.count == 4)
        // Each start is followed by its own end before the next start.
        for pair in stride(from: 0, to: events.count, by: 2) {
            guard case .start(let a) = events[pair], case .end(let b) = events[pair + 1] else {
                Issue.record("interleaved: \(events)")
                return
            }
            #expect(a == b)
        }
    }

    // MARK: Copy

    @Test @MainActor func problemsForLabErrors() {
        let reserved = WriteProblem.from(LabWriterError.reservedAuthor, action: "comment")
        #expect(reserved.message == "Your comment name is 'scout', which is Scout's own. Set another name in Settings ▸ Authorship.")
        #expect(reserved.settingsAnchor == SettingsAnchor.authorship)
        #expect(!reserved.retryable)

        let refused = WriteProblem.from(LabWriterError.cliNonZeroExit(exitCode: 1, message: "cannot approve an active thread"), action: "approve thread")
        #expect(refused.title == "Couldn't approve thread")
        #expect(refused.message == "cannot approve an active thread")
        #expect(!refused.retryable)   // the engine's refusal doesn't change on a retry

        let gated = WriteProblem.from(LabWriterError.processFailed("the Scout engine isn't ready"), action: "approve thread")
        #expect(gated.kind == .environment)
        #expect(gated.details == "the Scout engine isn't ready")

        let notStarted = WriteProblem.from(LabWriterError.engineNotStarted, action: "approve thread")
        #expect(notStarted.kind == .environment)
        #expect(notStarted.message == EngineLaunchFailure.message)
        #expect(notStarted.retryable)
        #expect(notStarted.details == nil)   // never the path the launch failed on
    }

    @Test @MainActor func labCommentNoticeSaysWhy() {
        #expect(VaultUndoController.notice(for: "Comment", .labComment).hasSuffix(
            "A Lab comment can't be undone. To take it back, post a follow-up comment."))
    }

    @Test @MainActor func ownerRecordNoticeSaysWhy() {
        #expect(VaultUndoController.notice(for: "Veto Experiment", .ownerRecord)
                == "A veto or a stop can't be undone. If the work is still wanted, Scout can plan a new experiment.")
    }
}
