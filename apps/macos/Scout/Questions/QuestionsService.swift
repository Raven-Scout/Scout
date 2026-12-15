import Combine
import Foundation

nonisolated enum QuestionsAvailability: Equatable, Sendable {
    case loading
    case ready
    /// The engine has no `scoutctl questions` (older than the questions, or still updating).
    case engineTooOld
    /// No engine to run yet (the closure gave nil).
    case engineUnavailable
    case failed(String)
}

nonisolated enum QuestionsServiceError: Error, Equatable {
    case engineTooOld
    case engineUnavailable
    case failed(String)
}

/// The questions' read store: `scoutctl questions list --json`. The app never parses markers or the
/// answers inbox itself; the engine owns those formats.
///
/// A question can appear or go with any note or daily action-items file a run writes, with an
/// answer the owner gives, or with a snooze, so the store re-reads when anything changes under
/// `knowledge-base/`, `action-items/` or `inbox/`, or when `.scout-state/questions.json` changes.
@MainActor
final class QuestionsService: ObservableObject {
    /// The last good document. A failed read keeps it.
    @Published private(set) var document: QuestionsDocument?
    @Published private(set) var availability: QuestionsAvailability = .loading

    /// The questions waiting for the owner, in the document's order (by due date, then age).
    var open: [Question] { Self.questions(in: document) { $0 == .open } }
    /// Hidden until their day ("Ask me tomorrow").
    var snoozed: [Question] { Self.questions(in: document) { $0 == .snoozed } }
    /// Answered, left to Scout or dismissed: an answers inbox entry waits for the next run.
    var waiting: [Question] { Self.questions(in: document) { [.answered, .deciding, .dismissed].contains($0) } }

    static let listArguments = ["questions", "list", "--json"]

    /// The folders questions live in, vault-relative. `.scout-state` is watched for its questions file only.
    nonisolated static let watchedFolders = [VaultLayout.knowledgeBase, VaultLayout.actionItemsDir,
                                             VaultLayout.inboxDir, stateFolder]
    private nonisolated static let stateFolder = String(QuestionsWriter.statePath.split(separator: "/")[0])

    private let scoutctl: @MainActor () -> URL?
    private let argumentsPrefix: [String]
    private let runner: any ProcessRunner
    private let vaultPath: String
    private let watchedDirectories: [URL]
    private let fileEvents: any FileSystemEventSource
    private var watchTasks: [Task<Void, Never>] = []
    private var debounce: Task<Void, Never>?
    private var inFlight: Task<Void, Never>?
    private var readAgain = false

    /// - Parameter scoutctl: the engine binary, or nil while it is gated (`AppState`'s `gatedEngine`, as the Lab).
    init(
        scoutctl: @escaping @MainActor () -> URL?,
        argumentsPrefix: [String],
        runner: any ProcessRunner,
        vault: URL,
        fileEvents: any FileSystemEventSource
    ) {
        self.scoutctl = scoutctl
        self.argumentsPrefix = argumentsPrefix
        self.runner = runner
        // FSEvents reports real paths, so a vault reached through a symlink is resolved once here, or no
        // event would ever fall under it (as `LabService`).
        let resolved = vault.resolvingSymlinksInPath()
        self.vaultPath = resolved.standardizedFileURL.path
        self.watchedDirectories = Self.watchedFolders.map { resolved.appendingPathComponent($0) }
        self.fileEvents = fileEvents
    }

    deinit {
        watchTasks.forEach { $0.cancel() }
        debounce?.cancel()
    }

    /// Watch for changes and do a first read.
    func start() {
        startWatching()
        Task { await refresh() }
    }

    /// Re-read the document. Never two reads at once: a call while one is running asks for one more read
    /// after it and waits (as `LabService.refresh`).
    func refresh() async {
        if let inFlight {
            readAgain = true
            await inFlight.value
            return
        }
        // Cleared here and after each read, never at the top of the task body: a caller that runs before
        // the new task's first line would have its request wiped.
        readAgain = false
        let task = Task {
            while true {
                await self.read()
                guard self.readAgain else { break }
                self.readAgain = false
            }
            self.inFlight = nil
        }
        inFlight = task
        await task.value
    }

    /// The open count a document carries: the sidebar badge.
    nonisolated static func openCount(_ document: QuestionsDocument?) -> Int {
        document?.questions.filter { $0.state == .open }.count ?? 0
    }

    /// The text of question `id`, from the last good document.
    func question(_ id: String) -> Question? { document?.questions.first { $0.id == id } }

    private static func questions(in document: QuestionsDocument?, _ keep: (QuestionState) -> Bool) -> [Question] {
        document?.questions.filter { keep($0.state) } ?? []
    }

    // MARK: - Reading

    private func read() async {
        do {
            let data = try await run(Self.listArguments)
            let decoded: QuestionsDocument
            do {
                decoded = try QuestionsDocument.parse(data)
            } catch {
                throw QuestionsServiceError.failed(Self.message(for: error))
            }
            if decoded != document { document = decoded }
            setAvailability(.ready)
        } catch QuestionsServiceError.engineTooOld {
            setAvailability(.engineTooOld)
        } catch QuestionsServiceError.engineUnavailable {
            setAvailability(.engineUnavailable)
        } catch QuestionsServiceError.failed(let message) {
            setAvailability(.failed(message))
        } catch {
            setAvailability(.failed(error.localizedDescription))
        }
    }

    private func run(_ arguments: [String]) async throws -> Data {
        guard let executable = scoutctl() else { throw QuestionsServiceError.engineUnavailable }
        let result: ProcessResult
        do {
            result = try await runner.run(
                executable: executable,
                arguments: argumentsPrefix + arguments,
                environment: [:],
                workingDirectory: nil
            )
        } catch let failure as EngineLaunchFailure {
            throw QuestionsServiceError.failed(EngineLaunchFailure.explain(failure))
        } catch {
            throw QuestionsServiceError.failed(error.localizedDescription)
        }
        guard result.exitCode == 0 else {
            throw Self.failure(exitCode: result.exitCode, stderr: String(data: result.stderr, encoding: .utf8) ?? "")
        }
        return result.stdout
    }

    private func setAvailability(_ next: QuestionsAvailability) {
        if next != availability { availability = next }
    }

    /// What one failed `scoutctl questions list` means. An engine older than the questions exits 2 with
    /// typer's "No such command" (exit 2 alone is any usage error, so the text must match), as for the Lab.
    nonisolated static func failure(exitCode: Int32, stderr: String) -> QuestionsServiceError {
        if isEngineTooOld(exitCode: exitCode, stderr: stderr) { return .engineTooOld }
        let last = stderr
            .split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .last { !$0.isEmpty }
        return .failed(last ?? "Scout's engine couldn't read the questions (exit \(exitCode)).")
    }

    nonisolated static func isEngineTooOld(exitCode: Int32, stderr: String) -> Bool {
        exitCode == 2 && stderr.contains("No such command")
    }

    private nonisolated static func message(for error: Error) -> String {
        if let unsupported = error as? QuestionsDocument.UnsupportedSchema {
            return "Scout's engine reports the questions in a newer format (\(unsupported.found)); update the app."
        }
        return "Scout's engine sent questions the app can't read (\(error.localizedDescription))."
    }

    // MARK: - Watching

    private func startWatching() {
        watchTasks.forEach { $0.cancel() }
        let vault = vaultPath
        watchTasks = watchedDirectories.map { directory in
            let stream = fileEvents.events(for: directory)
            return Task { [weak self] in
                for await event in stream {
                    guard let service = self else { return }
                    guard Self.changesQuestions(event.url, vault: vault) else { continue }
                    service.scheduleRefresh()
                }
            }
        }
    }

    /// One re-read for a burst of events, across every watched folder.
    private func scheduleRefresh() {
        debounce?.cancel()
        debounce = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 250_000_000)
            guard !Task.isCancelled else { return }
            await self?.refresh()
        }
    }

    /// Whether a change at `url` can change the questions: anything under `knowledge-base/`,
    /// `action-items/` or `inbox/`, and the questions state file. `vault` is the resolved vault path.
    ///
    /// `url` is resolved like the vault. A file that no longer exists can't be resolved, so its
    /// `/private/var/…` form is also read against the `/var/…` form the vault resolves to.
    nonisolated static func changesQuestions(_ url: URL, vault: String) -> Bool {
        let path = url.resolvingSymlinksInPath().standardizedFileURL.path
        let unprivate = path.hasPrefix("/private/") ? String(path.dropFirst("/private".count)) : path
        guard let inVault = [path, unprivate].first(where: { $0.hasPrefix(vault + "/") }) else { return false }
        let rel = String(inVault.dropFirst(vault.count + 1))
        if rel == QuestionsWriter.statePath { return true }
        let folders = [VaultLayout.knowledgeBase, VaultLayout.actionItemsDir, VaultLayout.inboxDir]
        return folders.contains { rel == $0 || rel.hasPrefix($0 + "/") }
    }
}
