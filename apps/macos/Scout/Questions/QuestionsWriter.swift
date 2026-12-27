import Foundation
import os

/// One owner verb on a question, as `scoutctl questions …` runs it.
nonisolated enum QuestionOp: Equatable, Sendable {
    case answer(id: String, text: String)
    /// "Let Scout decide": the next run picks the most likely answer and records that it guessed.
    case decide(id: String)
    /// "Don't ask again": the question goes on the stoplist.
    case dismiss(id: String)
    /// "Ask me tomorrow": `until` is `YYYY-MM-DD`, or nil for the engine's default (tomorrow).
    case snooze(id: String, until: String? = nil)
    /// Drops the snooze, the inbox entry and the stoplist row, whichever exist.
    case reopen(id: String)

    var id: String {
        switch self {
        case .answer(let id, _), .decide(let id), .dismiss(let id), .snooze(let id, _), .reopen(let id):
            return id
        }
    }

    var verb: String {
        switch self {
        case .answer:  return "answer"
        case .decide:  return "decide"
        case .dismiss: return "dismiss"
        case .snooze:  return "snooze"
        case .reopen:  return "reopen"
        }
    }

    /// Shown in the Edit menu as "Undo <actionName>".
    var actionName: String {
        switch self {
        case .answer:  return "Answer Question"
        case .decide:  return "Let Scout Decide"
        case .dismiss: return "Dismiss Question"
        case .snooze:  return "Snooze Question"
        case .reopen:  return "Reopen Question"
        }
    }

    /// `Answer a question: q-3f9a1c2b7d10`. The subject names the question by id only, never by its words:
    /// repo sync copies a laptop commit's subject to the mirror, and a question can come from a private or
    /// Local-Only note. The id finds the entry in the diff.
    var commitMessage: String {
        let lead: String
        switch self {
        case .answer:  lead = "Answer a question"
        case .decide:  lead = "Let Scout decide"
        case .dismiss: lead = "Dismiss a question"
        case .snooze:  lead = "Snooze a question"
        case .reopen:  lead = "Reopen a question"
        }
        return "\(lead): \(id)"
    }
}

/// A verb the engine took. The files are written even when `commitFailed` is set.
nonisolated struct QuestionWrite: Equatable, Sendable {
    /// The files' bytes before and after, for Edit ▸ Undo. nil when no byte changed, a file couldn't be read,
    /// or the change is not this verb's alone (`undoUnavailable`).
    let change: VaultChange?
    /// Why the git commit failed (often a run holding git's lock), or nil when it worked. The next run's
    /// commit picks the files up.
    let commitFailed: String?
    /// Why a write that changed bytes has no undo: `.mixedEdit` when another entry of the answers inbox
    /// changed in the same moment (a run removing one it has acted on).
    var undoUnavailable: UndoUnavailable? = nil
}

/// Why a question verb didn't land.
nonisolated enum QuestionsWriterError: Error, Equatable {
    /// The id is in no note, inbox entry or state row any more (the engine's exit 2, "that question is no
    /// longer there"): a run may have settled it.
    case gone
    /// The engine has no `scoutctl questions`.
    case engineTooOld
    /// The engine refused the verb. `message` is its last stderr line, without `Error: `.
    case cliNonZeroExit(exitCode: Int32, message: String)
    /// No engine to run (gated), or the process couldn't start.
    case processFailed(String)
    /// The engine couldn't be started even after looking for it again (`EngineLaunchFailure`).
    case engineNotStarted
}

/// A `WriteProblem` is what `QuestionsWriter.run` fails with.
extension WriteProblem: Error {}

/// Runs the owner's question verbs through `scoutctl questions …`, one at a time, then commits what
/// changed, registers Edit ▸ Undo and re-reads the list.
///
/// Each write snapshots the two files a verb may change (the answers inbox and the questions state file),
/// runs the verb with `--json`, commits exactly the files its `changed` names through `appEditGit`, and
/// keeps the before and after bytes as a `VaultChange`. A failure is returned as a `WriteProblem`; the
/// caller shows it (e.g. through `VaultUndoController.problem`), as it does a `commitFailed`.
@MainActor
final class QuestionsWriter {
    /// The questions state file (snoozes, stoplist), vault-relative. The engine's `STATE_REL` in
    /// `scout/questions/cli.py`: the layout contract (`vault-layout.json`) has no key for it, so it is not
    /// in `VaultLayout`, where every path is pinned to that fixture.
    nonisolated static let statePath = ".scout-state/questions.json"

    /// The files a verb may write, vault-relative.
    nonisolated static let candidatePaths = [VaultLayout.answersInbox, statePath]

    private let scoutctl: @MainActor @Sendable () -> URL?
    private let argumentsPrefix: [String]
    private let vault: URL
    private let runner: any ProcessRunner
    private let git: (any GitServiceProtocol)?
    private let service: QuestionsService
    private let undo: VaultUndoController
    /// Tail of the serial chain, as `LabWriter`: a write starts once the one before has finished.
    private var tail: Task<Void, Never>?

    private nonisolated static let log = Logger(subsystem: "com.scout.Scout", category: "QuestionsWriter")

    /// - Parameters:
    ///   - scoutctl: the engine binary, or nil while it is gated (`AppState`'s `gatedEngine`).
    ///   - git: the app passes `appEditGit`, so each verb also counts as one app edit (engagement).
    ///   - service: re-read after every write, landed or not.
    ///   - undo: the window's undo controller; a landed write with changed bytes registers there.
    init(
        scoutctl: @escaping @MainActor @Sendable () -> URL?,
        argumentsPrefix: [String],
        vault: URL,
        runner: any ProcessRunner,
        git: (any GitServiceProtocol)?,
        service: QuestionsService,
        undo: VaultUndoController
    ) {
        self.scoutctl = scoutctl
        self.argumentsPrefix = argumentsPrefix
        self.vault = vault
        self.runner = runner
        self.git = git
        self.service = service
        self.undo = undo
    }

    /// Run `op`. Writes are strictly serialised, even across concurrent callers.
    /// - Parameter undoManager: the window's, for Edit ▸ Undo; nil registers the toast's Undo only.
    func run(_ op: QuestionOp, undoManager: UndoManager? = nil) async -> Result<QuestionWrite, WriteProblem> {
        let previous = tail
        let message = op.commitMessage
        let executable = scoutctl()
        let task = Task { [argumentsPrefix, vault, runner, git] in
            _ = await previous?.value
            return await Self.perform(op, executable: executable, message: message, argumentsPrefix: argumentsPrefix,
                                      vault: vault, runner: runner, git: git)
        }
        tail = Task { _ = await task.value }
        let outcome = await task.value
        await service.refresh()
        switch outcome {
        case .failure(let error):
            return .failure(Self.problem(for: error, op: op))
        case .success(let write):
            if let change = write.change {
                let service = service
                undo.register(
                    .restoring(change) { [weak self] change, direction in
                        try await self?.restore(change, direction)
                    },
                    with: undoManager
                ) { await service.refresh() }
            } else if let why = write.undoUnavailable {
                undo.noteNotUndoable(op.actionName, why)
            }
            return .success(write)
        }
    }

    /// Undo or redo a change this writer made, in the same serial chain, then commit it.
    func restore(_ change: VaultChange, _ direction: UndoDirection) async throws {
        let previous = tail
        let task = Task { [git, vault] in
            _ = await previous?.value
            try await change.apply(direction, git: git, repo: vault)
        }
        tail = Task { _ = try? await task.value }
        try await task.value
    }

    // MARK: - Arguments and problems

    nonisolated static func arguments(for op: QuestionOp) -> [String] {
        switch op {
        case .answer(let id, let text): return ["questions", "answer", id, "--text", text, "--json"]
        case .snooze(let id, let until):
            return ["questions", "snooze", id] + (until.map { ["--until", $0] } ?? []) + ["--json"]
        case .decide(let id), .dismiss(let id), .reopen(let id):
            return ["questions", op.verb, id, "--json"]
        }
    }

    /// What one failed verb means. The engine's gone-id refusal and an engine without the command both
    /// exit 2, so the text decides.
    nonisolated static func failure(exitCode: Int32, stderr: String) -> QuestionsWriterError {
        if QuestionsService.isEngineTooOld(exitCode: exitCode, stderr: stderr) { return .engineTooOld }
        if exitCode == 2 && stderr.contains("that question is no longer there") { return .gone }
        return .cliNonZeroExit(exitCode: exitCode, message: LabWriter.engineMessage(stderr, exitCode: exitCode))
    }

    static func problem(for error: QuestionsWriterError, op: QuestionOp) -> WriteProblem {
        let title = "Couldn't \(op.actionName.lowercased())"
        switch error {
        case .gone:
            return WriteProblem(kind: .notFound, title: title,
                                message: "That question is no longer there. A run may have settled it; the list now shows the questions still open.",
                                retryable: false)
        case .engineTooOld:
            return WriteProblem(kind: .environment, title: title,
                                message: "Scout's engine is older than the questions. Update it in Settings ▸ Engine, then try again.",
                                retryable: true, settingsAnchor: SettingsAnchor.engine)
        case .cliNonZeroExit(let code, let message):
            return WriteProblem(kind: .failed, title: title, message: message,
                                details: "exit \(code)\n\(message)", retryable: false)
        case .processFailed(let m):
            return WriteProblem(kind: .environment, title: title,
                                message: "Scout couldn't start its engine. Check Settings ▸ Engine.",
                                details: m, retryable: true)
        case .engineNotStarted:
            return WriteProblem(kind: .environment, title: title, message: EngineLaunchFailure.message, retryable: true)
        }
    }

    // MARK: - Writing

    private nonisolated static func perform(
        _ op: QuestionOp,
        executable: URL?,
        message: String,
        argumentsPrefix: [String],
        vault: URL,
        runner: any ProcessRunner,
        git: (any GitServiceProtocol)?
    ) async -> Result<QuestionWrite, QuestionsWriterError> {
        guard let executable else { return .failure(.processFailed("the Scout engine isn't ready")) }

        let urls = candidatePaths.map { vault.appendingPathComponent($0) }
        // A file that can't be read is nil here, never "missing" (FileSnapshot's rule).
        let before = urls.map { try? FileSnapshot.capture($0) }

        let result: ProcessResult
        do {
            result = try await runner.run(
                executable: executable,
                arguments: argumentsPrefix + arguments(for: op),
                environment: [:],
                workingDirectory: vault)
        } catch is EngineLaunchFailure {
            return .failure(.engineNotStarted)
        } catch {
            return .failure(.processFailed(error.localizedDescription))
        }
        guard result.exitCode == 0 else {
            return .failure(failure(exitCode: result.exitCode, stderr: String(data: result.stderr, encoding: .utf8) ?? ""))
        }

        let after = urls.map { try? FileSnapshot.capture($0) }
        var pairs: [(before: FileSnapshot, after: FileSnapshot)] = []
        var readable = true
        for (b, a) in zip(before, after) {
            guard let b, let a else { readable = false; continue }
            pairs.append((b, a))
        }
        var change = readable
            ? VaultChange(actionName: op.actionName, before: pairs.map(\.before), after: pairs.map(\.after))
            : nil
        // The pair must hold this verb's edit only: a run that removed another entry between the two
        // snapshots would have it restored by Undo (the other writers refuse a mixed edit by `LineDelta`).
        var undoUnavailable: UndoUnavailable?
        if change != nil, let b = before[0], let a = after[0], !isOwnInboxEdit(of: op.id, before: b.data, after: a.data) {
            change = nil
            undoUnavailable = .mixedEdit
        }

        let moved = (change?.urls ?? []).compactMap { BoardWriter.relativePath(of: $0, in: vault) }
        let reported = changedPaths(result.stdout) ?? []
        let paths = commitPaths(reported: reported, moved: moved)
        let ignored = reported.filter { !candidatePaths.contains($0) }
        if !ignored.isEmpty {
            log.error("questions \(op.verb, privacy: .public) reported \(PlainText.count(ignored.count, "path"), privacy: .public) outside the answers inbox and the question state; not committed: \(ignored.joined(separator: ", "), privacy: .private)")
        }
        var commitFailed: String?
        if !paths.isEmpty {
            do {
                try await git?.commitPaths(paths, message: message)
            } catch {
                commitFailed = error.localizedDescription
                // The verb is public; the id and git's message stay private.
                log.error("Commit of questions \(op.verb, privacy: .public) \(op.id, privacy: .private) failed: \(error.localizedDescription, privacy: .private)")
            }
        }
        return .success(QuestionWrite(change: change, commitFailed: commitFailed, undoUnavailable: undoUnavailable))
    }

    /// Whether the answers inbox changed only in the entry of question `id`: every other entry (a
    /// `## q-… · verb · time` section) holds the same bytes on both sides. The questions state file is not
    /// checked: only the engine's own verbs write it, and each may also drop a snooze that has ended.
    nonisolated static func isOwnInboxEdit(of id: String, before: Data?, after: Data?) -> Bool {
        func others(_ data: Data?) -> [String: String] {
            var out: [String: String] = [:]
            var current: String?
            for line in String(decoding: data ?? Data(), as: UTF8.self).split(separator: "\n", omittingEmptySubsequences: false) {
                if line.hasPrefix("## ") {
                    current = line.dropFirst(3).split(separator: " ").first.map(String.init)
                    if current == id { current = nil }
                } else if current == nil {
                    continue
                }
                if let current { out[current, default: ""] += line + "\n" }
            }
            // A blank line more or less between sections is the engine's own joining, not an edit.
            return out.mapValues { $0.trimmingCharacters(in: .newlines) }
        }
        return others(before) == others(after)
    }

    /// What a write commits: the candidates the engine reported changed, plus any whose bytes moved
    /// though the engine left it out, in `candidatePaths` order. Anything else the engine reports is
    /// never committed: a question verb only writes the answers inbox and the question state.
    nonisolated static func commitPaths(reported: [String], moved: [String]) -> [String] {
        candidatePaths.filter { reported.contains($0) || moved.contains($0) }
    }

    /// The `changed` list of a verb's `--json` answer, or nil when it isn't one.
    nonisolated static func changedPaths(_ stdout: Data) -> [String]? {
        struct Answer: Decodable { let changed: [String] }
        return (try? JSONDecoder().decode(Answer.self, from: stdout))?.changed
    }
}
