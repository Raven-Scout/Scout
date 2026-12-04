import Foundation
import os

/// What an owner comment is on: the thread, one question (Q3) or one experiment (E2).
nonisolated enum LabCommentTarget: Equatable, Sendable {
    case thread
    case question(String)
    case experiment(String)

    /// The value of `scoutctl lab comment --on`.
    var flag: String {
        switch self {
        case .thread: return "thread"
        case .question(let qid): return qid
        case .experiment(let eid): return eid
        }
    }
}

/// One owner verb on a lab thread, as `scoutctl lab …` runs it.
nonisolated enum LabOp: Equatable, Sendable {
    case approve(slug: String)
    case reject(slug: String, reason: String?)
    case pause(slug: String)
    case resume(slug: String)
    case close(slug: String, reason: String?)
    case reopen(slug: String)
    case comment(slug: String, on: LabCommentTarget, text: String)
    case veto(slug: String, eid: String)
    case stop(slug: String, eid: String)

    var slug: String {
        switch self {
        case .approve(let s), .reject(let s, _), .pause(let s), .resume(let s),
             .close(let s, _), .reopen(let s), .comment(let s, _, _),
             .veto(let s, _), .stop(let s, _):
            return s
        }
    }

    /// The scoutctl verb word (`stop` runs as `lab experiment stop`).
    var verb: String {
        switch self {
        case .approve: return "approve"
        case .reject:  return "reject"
        case .pause:   return "pause"
        case .resume:  return "resume"
        case .close:   return "close"
        case .reopen:  return "reopen"
        case .comment: return "comment"
        case .veto:    return "veto"
        case .stop:    return "stop"
        }
    }

    /// Shown in the Edit menu as "Undo <actionName>".
    var actionName: String {
        switch self {
        case .approve: return "Approve Thread"
        case .reject:  return "Reject Thread"
        case .pause:   return "Pause Thread"
        case .resume:  return "Resume Thread"
        case .close:   return "Close Thread"
        case .reopen:  return "Reopen Thread"
        case .comment: return "Comment"
        case .veto:    return "Veto Experiment"
        case .stop:    return "Stop Experiment"
        }
    }

    /// A veto also lives in the owner's stores, and a stop kills a process: restoring the
    /// vault's bytes takes back neither (ruling P3-c).
    var isUndoable: Bool { notUndoable == nil }

    /// Why this verb has no undo, or nil when it has one. A veto or stop changes an owner record
    /// outside the vault; a comment is vouched for by one (the engine's `scout.lab.vouch`).
    var notUndoable: UndoUnavailable? {
        switch self {
        case .veto, .stop: return .ownerRecord
        case .comment: return .labComment
        default: return nil
        }
    }

    /// `lab: <verb> <slug>[ <target>]`.
    var commitMessage: String {
        let target: String?
        switch self {
        case .comment(_, let on, _): target = on.flag
        case .veto(_, let eid), .stop(_, let eid): target = eid
        default: target = nil
        }
        return (["lab:", verb, slug] + (target.map { [$0] } ?? [])).joined(separator: " ")
    }
}

nonisolated enum LabWriterError: Error, Equatable {
    /// The comment name folds to "scout", the handle the engine keeps for Scout's replies.
    case reservedAuthor
    /// The engine refused the verb. `message` is its last stderr line, without `Error: `.
    case cliNonZeroExit(exitCode: Int32, message: String)
    /// No engine to run (gated), or the process couldn't start.
    case processFailed(String)
    /// The engine couldn't be started even after looking for it again (`EngineLaunchFailure`):
    /// often an engine update in progress, so trying again usually works.
    case engineNotStarted
}

nonisolated struct LabWriteResult: Sendable {
    /// The thread files' bytes before and after, for undo. nil when nothing changed, a file
    /// couldn't be read, or the verb isn't undoable (see `undoUnavailable`).
    let change: VaultChange?
    let undoUnavailable: UndoUnavailable?
    /// A stop's "the stop is pending: …" line, when the engine printed one.
    let note: String?
    /// Why the git commit failed (often a run holding git's lock), or nil when it worked.
    /// The files are written either way; the next run's commit picks them up.
    var commitFailed: String? = nil
}

/// Runs the owner's lab verbs through `scoutctl lab …`, one at a time.
///
/// Each write snapshots the thread's files before and after the call (`lab.md`, the
/// `*.md` directly in the thread folder and directly in its `experiments/` folder, never
/// inside an experiment's own output folder), commits exactly the files that changed, and
/// returns them as a `VaultChange` for Edit ▸ Undo. Veto and stop commit what they changed
/// but have no undo.
actor LabWriter {
    private let scoutctl: @MainActor @Sendable () -> URL?
    private let argumentsPrefix: [String]
    private let vault: URL
    private let runner: any ProcessRunner
    private let git: (any GitServiceProtocol)?
    private let authorName: @Sendable () -> String

    /// Tail of the serial task chain, as `ActionItemsWriter`: the actor alone doesn't
    /// serialise across its own suspensions.
    private var tail: Task<Void, Never>?

    private nonisolated static let log = Logger(subsystem: "com.scout.Scout", category: "LabWriter")

    /// - Parameters:
    ///   - scoutctl: the engine binary, or nil while it is gated (`AppState`'s `gatedEngine`,
    ///     as the Changes tab). Asked on the main actor at each write.
    ///   - git: the git the writes commit through; the app passes `appEditGit`, so each
    ///     successful lab verb also counts as one app edit (engagement), as the other writers.
    ///   - authorName: the configured comment name (`CommentAuthor.configuredName`), read
    ///     at each write.
    init(
        scoutctl: @escaping @MainActor @Sendable () -> URL?,
        argumentsPrefix: [String],
        vault: URL,
        runner: any ProcessRunner,
        git: (any GitServiceProtocol)?,
        authorName: @escaping @Sendable () -> String
    ) {
        self.scoutctl = scoutctl
        self.argumentsPrefix = argumentsPrefix
        self.vault = vault
        self.runner = runner
        self.git = git
        self.authorName = authorName
    }

    /// Run `op`. Writes are strictly serialised, even across concurrent callers.
    @discardableResult
    func submit(_ op: LabOp) async throws -> LabWriteResult {
        let previous = tail
        let task = Task { [scoutctl, argumentsPrefix, vault, runner, git, authorName] in
            _ = await previous?.value
            return try await Self.perform(
                op, scoutctl: scoutctl, argumentsPrefix: argumentsPrefix, vault: vault,
                runner: runner, git: git, authorName: authorName)
        }
        tail = Task { _ = try? await task.value }
        return try await task.value
    }

    /// Undo or redo a change this writer made, in the same serial queue, then commit it.
    func restore(_ change: VaultChange, _ direction: UndoDirection) async throws {
        let previous = tail
        let task = Task { [git, vault] in
            _ = await previous?.value
            try await change.apply(direction, git: git, repo: vault)
        }
        tail = Task { _ = try? await task.value }
        try await task.value
    }

    // MARK: - Arguments

    nonisolated static func arguments(for op: LabOp, author: String) -> [String] {
        func withReason(_ verb: String, _ slug: String, _ reason: String?) -> [String] {
            ["lab", verb, slug, "--author", author] + (reason.map { ["--reason", $0] } ?? [])
        }
        switch op {
        case .approve(let s):        return withReason("approve", s, nil)
        case .reject(let s, let r):  return withReason("reject", s, r)
        case .pause(let s):          return withReason("pause", s, nil)
        case .resume(let s):         return withReason("resume", s, nil)
        case .close(let s, let r):   return withReason("close", s, r)
        case .reopen(let s):         return withReason("reopen", s, nil)
        case .comment(let s, let on, let text):
            return ["lab", "comment", s, "--on", on.flag, "--author", author, "--text", text]
        case .veto(let s, let eid):
            return ["lab", "veto", s, eid, "--author", author]
        case .stop(let s, let eid):
            return ["lab", "experiment", "stop", s, eid, "--author", author]
        }
    }

    /// The comment handle for `configuredName`, refusing "scout" in any case: the engine
    /// keeps that handle for Scout's own replies.
    nonisolated static func authorHandle(_ configuredName: String) throws -> String {
        let handle = CommentAuthor.handle(configuredName)
        guard handle.lowercased() != "scout" else { throw LabWriterError.reservedAuthor }
        return handle
    }

    /// The engine's last non-empty stderr line, without its `Error: ` prefix.
    nonisolated static func engineMessage(_ stderr: String, exitCode: Int32) -> String {
        let last = stderr
            .split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .last { !$0.isEmpty }
        guard let last else { return "Scout's engine refused the change (exit \(exitCode))." }
        return last.hasPrefix("Error: ") ? String(last.dropFirst("Error: ".count)) : last
    }

    // MARK: - Writing

    private nonisolated static func perform(
        _ op: LabOp,
        scoutctl: @MainActor @Sendable () -> URL?,
        argumentsPrefix: [String],
        vault: URL,
        runner: any ProcessRunner,
        git: (any GitServiceProtocol)?,
        authorName: @Sendable () -> String
    ) async throws -> LabWriteResult {
        guard let executable = await scoutctl() else {
            throw LabWriterError.processFailed("the Scout engine isn't ready")
        }
        let author = try authorHandle(authorName())

        let listedBefore = candidates(slug: op.slug, vault: vault)
        // A file that can't be read is nil here, never "missing" (FileSnapshot's rule).
        let before = Dictionary(uniqueKeysWithValues: listedBefore.map { ($0, try? FileSnapshot.capture($0)) })

        let result: ProcessResult
        do {
            result = try await runner.run(
                executable: executable,
                arguments: argumentsPrefix + arguments(for: op, author: author),
                environment: [:],
                workingDirectory: vault)
        } catch is EngineLaunchFailure {
            throw LabWriterError.engineNotStarted
        } catch {
            throw LabWriterError.processFailed(error.localizedDescription)
        }
        let stderr = String(data: result.stderr, encoding: .utf8) ?? ""
        guard result.exitCode == 0 else {
            throw LabWriterError.cliNonZeroExit(
                exitCode: result.exitCode, message: engineMessage(stderr, exitCode: result.exitCode))
        }

        // Read "after" as soon as scoutctl exits. A file the verb created (a new timeline
        // shard) wasn't listed before, so its before side is "no file".
        let urls = Set(listedBefore).union(candidates(slug: op.slug, vault: vault))
            .sorted { $0.path < $1.path }
        var pairs: [(before: FileSnapshot, after: FileSnapshot)] = []
        var unreadable: [URL] = []
        for url in urls {
            let b: FileSnapshot? = before[url] ?? FileSnapshot(url: url, data: nil)
            guard let b, let a = try? FileSnapshot.capture(url) else {
                unreadable.append(url)
                continue
            }
            pairs.append((b, a))
        }
        let change = VaultChange(actionName: op.actionName, before: pairs.map { $0.before }, after: pairs.map { $0.after })

        // Commit the changed files, plus any it couldn't read (they may have changed too).
        let paths = ((change?.urls ?? []) + unreadable)
            .compactMap { BoardWriter.relativePath(of: $0, in: vault) }
            .sorted()
        var commitFailed: String?
        if !paths.isEmpty {
            do {
                try await git?.commitPaths(paths, message: op.commitMessage)
            } catch {
                commitFailed = error.localizedDescription
                // The verb is public; the slug and git's message (which can name the thread's
                // files) stay private.
                log.error("Commit of lab \(op.verb, privacy: .public) \(op.slug, privacy: .private) failed: \(error.localizedDescription, privacy: .private)")
            }
        }

        var note: String?
        if case .stop = op { note = stopPendingLine(stderr) }
        if let why = op.notUndoable {
            return LabWriteResult(change: nil, undoUnavailable: why, note: note, commitFailed: commitFailed)
        }
        if !unreadable.isEmpty {
            return LabWriteResult(change: nil, undoUnavailable: .unreadable, note: note, commitFailed: commitFailed)
        }
        return LabWriteResult(change: change, undoUnavailable: nil, note: note, commitFailed: commitFailed)
    }

    /// The files a write to `slug` may touch: `lab.md`, and the `*.md` directly in the
    /// thread folder and directly in its `experiments/` folder. An experiment's own folder
    /// holds a running experiment's outputs, so it is never snapshotted or committed.
    private nonisolated static func candidates(slug: String, vault: URL) -> [URL] {
        let lab = vault.appendingPathComponent("knowledge-base/lab")
        let thread = lab.appendingPathComponent(slug)
        return [lab.appendingPathComponent("lab.md")]
            + markdownFiles(in: thread)
            + markdownFiles(in: thread.appendingPathComponent("experiments"))
    }

    private nonisolated static func markdownFiles(in dir: URL) -> [URL] {
        let names = (try? FileManager.default.contentsOfDirectory(atPath: dir.path)) ?? []
        return names
            .filter { !$0.hasPrefix(".") && $0.hasSuffix(".md") }
            .map { dir.appendingPathComponent($0) }
            .filter { url in
                let type = (try? FileManager.default.attributesOfItem(atPath: url.path))?[.type] as? FileAttributeType
                return type == .typeRegular
            }
    }

    /// The engine prints `runs.STOP_PENDING` to stderr when the supervisor will stop the
    /// run at its next check rather than now.
    private nonisolated static func stopPendingLine(_ stderr: String) -> String? {
        stderr
            .split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .first { $0.hasPrefix("the stop is pending") }
    }
}
