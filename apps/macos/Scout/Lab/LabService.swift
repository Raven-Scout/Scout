import Combine
import Foundation

enum LabAvailability: Equatable {
    case loading
    case ready
    /// The engine has no `scoutctl lab` (older than the lab, or still updating).
    case engineTooOld
    /// No engine to run yet (the closure gave nil).
    case engineUnavailable
    case failed(String)
}

enum LabServiceError: Error, Equatable {
    case engineTooOld
    case engineUnavailable
    case noSuchThread(String)
    case failed(String)
}

/// The Lab's read store: `scoutctl lab list --json` for the list, `lab show <slug> --json`
/// for one thread. The app never parses lab files itself; the engine owns that format.
///
/// The list refreshes when anything under `knowledge-base/lab/` changes (a research run,
/// or the owner's own write). The store watches `knowledge-base/` rather than the lab
/// folder, so a vault with no lab yet fills in when the folder first appears.
@MainActor
final class LabService: ObservableObject {
    /// The last good list. A failed read keeps it.
    @Published private(set) var list: LabListDocument?
    @Published private(set) var availability: LabAvailability = .loading
    /// Goes up by one each time a read returns a list different from the last, so an open
    /// thread page knows to reload. Stays 0 until the first successful read.
    @Published private(set) var revision = 0
    /// Goes up for a thread each time a file in its folder changes, once the list has been
    /// re-read for it. An edit to the Understanding, the Evidence or a comment leaves the
    /// list as it was, so `revision` alone would leave an open page stale.
    @Published private(set) var threadEdits: [String: Int] = [:]

    static let listArguments = ["lab", "list", "--json"]

    static func showArguments(_ slug: String) -> [String] { ["lab", "show", slug, "--json"] }

    private let scoutctl: @MainActor () -> URL?
    private let argumentsPrefix: [String]
    private let runner: any ProcessRunner
    private let labDirectory: URL
    private let watchedDirectory: URL
    private let fileEvents: any FileSystemEventSource
    private var watchTask: Task<Void, Never>?
    private var inFlight: Task<Void, Never>?
    private var readAgain = false
    /// Threads whose folders changed since the last debounced re-read.
    private var editedThreads: Set<String> = []

    /// - Parameter scoutctl: the engine binary, or nil while it is gated (`AppState`'s `gatedEngine`,
    ///   as the Changes tab).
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
        // FSEvents reports real paths, so a vault reached through a symlink is resolved once
        // here, or no event would ever fall under the lab (as `KnowledgeBaseService`).
        let resolved = vault.resolvingSymlinksInPath()
        self.watchedDirectory = resolved.appendingPathComponent("knowledge-base")
        self.labDirectory = resolved.appendingPathComponent("knowledge-base/lab")
        self.fileEvents = fileEvents
    }

    deinit { watchTask?.cancel() }

    /// Watch for changes and do a first read.
    func start() {
        startWatching()
        Task { await refresh() }
    }

    /// Re-read the list. Never two reads at once: a call while one is running asks for one
    /// more read after it and waits (same shape as `ScoutUsageService.refresh`).
    func refresh() async {
        if let inFlight {
            readAgain = true
            await inFlight.value
            return
        }
        // The flag is cleared here and after each read, never at the top of the task body:
        // a caller that runs before the new task's first line would have its request wiped.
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

    /// How many times `slug`'s folder has changed: part of an open page's reload key.
    func threadEdit(_ slug: String) -> Int { threadEdits[slug, default: 0] }

    /// One thread's page, straight from the engine.
    func thread(_ slug: String) async throws -> LabThreadDocument {
        let data = try await run(Self.showArguments(slug))
        do {
            return try LabDecode.thread(data)
        } catch {
            throw LabServiceError.failed(Self.message(for: error))
        }
    }

    // MARK: - Reading

    private func read() async {
        do {
            let data = try await run(Self.listArguments)
            let decoded: LabListDocument
            do {
                decoded = try LabDecode.list(data)
            } catch {
                throw LabServiceError.failed(Self.message(for: error))
            }
            if decoded != list {
                list = decoded
                revision += 1
            }
            setAvailability(.ready)
        } catch LabServiceError.engineTooOld {
            setAvailability(.engineTooOld)
        } catch LabServiceError.engineUnavailable {
            setAvailability(.engineUnavailable)
        } catch LabServiceError.failed(let message) {
            setAvailability(.failed(message))
        } catch {
            setAvailability(.failed(error.localizedDescription))
        }
    }

    /// Runs `scoutctl` with the prefix and returns stdout, or throws what the failure means.
    private func run(_ arguments: [String]) async throws -> Data {
        guard let executable = scoutctl() else { throw LabServiceError.engineUnavailable }
        let result: ProcessResult
        do {
            result = try await runner.run(
                executable: executable,
                arguments: argumentsPrefix + arguments,
                environment: [:],
                workingDirectory: nil
            )
        } catch let failure as EngineLaunchFailure {
            // Looked for again and still couldn't start (often an engine update): the plain words, not the path.
            throw LabServiceError.failed(EngineLaunchFailure.explain(failure))
        } catch {
            throw LabServiceError.failed(error.localizedDescription)
        }
        guard result.exitCode == 0 else {
            let stderr = String(data: result.stderr, encoding: .utf8) ?? ""
            throw Self.failure(exitCode: result.exitCode, stderr: stderr)
        }
        return result.stdout
    }

    private func setAvailability(_ next: LabAvailability) {
        if next != availability { availability = next }
    }

    /// What one failed `scoutctl lab` run means. An engine older than the lab exits 2 with
    /// typer's "No such command" (exit 2 alone is any usage error, so the text must match).
    nonisolated static func failure(exitCode: Int32, stderr: String) -> LabServiceError {
        if exitCode == 2 && stderr.contains("No such command") { return .engineTooOld }
        if let range = stderr.range(of: "no lab thread '") {
            let rest = stderr[range.upperBound...]
            if let end = rest.firstIndex(of: "'") { return .noSuchThread(String(rest[..<end])) }
        }
        let last = stderr
            .split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .last { !$0.isEmpty }
        return .failed(last ?? "Scout's engine couldn't read the lab (exit \(exitCode)).")
    }

    private nonisolated static func message(for error: Error) -> String {
        if case LabDecodeError.unsupportedSchema(let version) = error {
            return "Scout's engine reports the lab in a newer format (\(version)); update the app."
        }
        return "Scout's engine sent a lab the app can't read (\(error.localizedDescription))."
    }

    // MARK: - Watching

    private func startWatching() {
        watchTask?.cancel()
        let stream = fileEvents.events(for: watchedDirectory)
        let lab = labDirectory.standardizedFileURL.path
        watchTask = Task { [weak self] in
            var debounce: Task<Void, Never>?
            for await event in stream {
                guard let service = self else { return }
                guard Self.changesList(event.url, lab: lab) else { continue }
                if let slug = Self.threadSlug(event.url, lab: lab) { service.editedThreads.insert(slug) }
                debounce?.cancel()
                debounce = Task { [weak self] in
                    try? await Task.sleep(nanoseconds: 250_000_000)
                    guard !Task.isCancelled else { return }
                    await self?.refreshAfterEdits()
                }
            }
        }
    }

    /// Re-reads the list, then tells each thread whose folder changed, so an open page
    /// reloads on an edit the list doesn't show.
    private func refreshAfterEdits() async {
        let edited = editedThreads
        editedThreads = []
        await refresh()
        for slug in edited { threadEdits[slug, default: 0] += 1 }
    }

    /// The thread folder a change at `url` is in (the first path part under `lab`), or nil
    /// for the lab folder itself and the files directly in it (`lab.md`). Experiment output
    /// is left to `changesList`.
    nonisolated static func threadSlug(_ url: URL, lab: String) -> String? {
        let path = url.resolvingSymlinksInPath().standardizedFileURL.path
        let unprivate = path.hasPrefix("/private/") ? String(path.dropFirst("/private".count)) : path
        guard let inLab = [path, unprivate].first(where: { $0.hasPrefix(lab + "/") }) else { return nil }
        let parts = inLab.dropFirst(lab.count + 1).split(separator: "/")
        guard parts.count >= 2 || (parts.count == 1 && !parts[0].contains(".")) else { return nil }
        return parts.first.map(String.init)
    }

    /// Whether a change at `url` can change the list: anything under `lab` (the resolved
    /// `knowledge-base/lab` path), except what an experiment writes into its own folder
    /// (`<slug>/experiments/<name>/…`: checkpoints, logs, outputs). The `experiments/*.md`
    /// notes, front pages, timelines and `lab.md` still count.
    ///
    /// `url` is resolved like the vault. A file that no longer exists can't be resolved, so
    /// its `/private/var/…` form is also read against the `/var/…` form the vault resolves to.
    nonisolated static func changesList(_ url: URL, lab: String) -> Bool {
        let path = url.resolvingSymlinksInPath().standardizedFileURL.path
        let unprivate = path.hasPrefix("/private/") ? String(path.dropFirst("/private".count)) : path
        guard let inLab = [path, unprivate].first(where: { $0 == lab || $0.hasPrefix(lab + "/") }) else {
            return false
        }
        let parts = inLab.dropFirst(lab.count).split(separator: "/")
        let insideAnExperimentFolder = parts.count >= 4 && parts[1] == "experiments"
        return !insideAnExperimentFolder
    }
}
