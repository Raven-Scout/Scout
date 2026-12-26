import Combine
import Foundation

/// What the Changes tab shows: the three engine documents read together.
struct ChangesSnapshot: Equatable {
    let changes: ChangesDocument
    let engagement: EngagementDocument
    let digest: ChangesDigest
}

/// Reads the changes map through `scoutctl` (read-only): `changes snapshot --json`, the three documents from one
/// engine process; an older engine without it answers `changes --json`, `engagement --json` and
/// `changes digest --json` instead. It re-reads on launch, when the change or engagement logs change, when a
/// governance-pending file changes (the "needs your OK" list moves with those files), and every few minutes.
///
/// The app never writes engine state: owner decisions go through `ChangesDecisions`.
@MainActor
final class ChangesService: ObservableObject {
    enum State: Equatable {
        case idle
        case loading
        case loaded(ChangesSnapshot)
        /// The engine predates the changes map, or speaks a newer schema than this app reads.
        case unsupported
        /// A short reason. Never document content.
        case failed(String)
    }

    @Published private(set) var state: State = .idle
    @Published private(set) var lastChecked: Date?
    /// Why the last refresh failed while an earlier one had loaded: the tab keeps that snapshot (an open
    /// review sheet hangs off it) and shows this as a banner. Nil once a refresh succeeds. Never content.
    @Published private(set) var refreshProblem: String?

    /// The one read: all three documents from one engine process, the digest built from the other two
    /// rather than read again.
    nonisolated static let snapshotArguments = ["changes", "snapshot", "--json", "--since", "365d", "--limit", "5000"]
    /// The three reads an engine without `changes snapshot` answers, run side by side.
    nonisolated static let changesArguments = ["changes", "--json", "--since", "365d", "--limit", "5000"]
    nonisolated static let engagementArguments = ["engagement", "--json", "--since", "365d"]
    nonisolated static let digestArguments = ["changes", "digest", "--json"]

    /// The engine's change and engagement logs, under `logsDirectory`.
    nonisolated static let watchedLogs: Set<String> = ["changes.jsonl", "engagement.jsonl"]

    private let scoutctl: @MainActor () -> URL?
    private let runner: any ProcessRunner
    private let environment: [String: String]
    private let logsDirectory: URL
    private let pendingDirectory: URL
    private let fileEvents: any FileSystemEventSource
    private let clock: any ClockSource
    private var watchTasks: [Task<Void, Never>] = []
    private var timer: Timer?
    private var generation = 0

    /// Reads still running (#938): the timer's `tick()` skips while one runs, unless it has hung (`ReadGate`).
    /// Other callers (file events, a user action) still read at once.
    var readGate = ReadGate.forInterval(300)
    var isReading: Bool { readGate.isReading }

    /// The timer's read: skipped while an earlier read is still running and not hung.
    func tick() async {
        guard readGate.tickMayRead() else { return }
        await refresh()
    }

    init(scoutctl: @escaping @MainActor () -> URL?, runner: any ProcessRunner, environment: [String: String] = [:],
         logsDirectory: URL, pendingDirectory: URL, fileEvents: any FileSystemEventSource,
         clock: any ClockSource = SystemClock()) {
        self.scoutctl = scoutctl
        self.runner = runner
        self.environment = environment
        self.logsDirectory = logsDirectory
        self.pendingDirectory = pendingDirectory
        self.fileEvents = fileEvents
        self.clock = clock
    }

    var snapshot: ChangesSnapshot? {
        if case .loaded(let snapshot) = state { return snapshot }
        return nil
    }

    func refresh() async {
        let readToken = readGate.begin()
        defer { readGate.end(readToken) }
        generation += 1
        let mine = generation
        guard let exe = scoutctl() else {
            settle(.failed("Scout's engine isn't set up yet."))
            return
        }
        if snapshot == nil { state = .loading }
        let runner = runner, environment = environment
        let one: ProcessResult
        do {
            one = try await runner.run(executable: exe, arguments: Self.snapshotArguments,
                                       environment: environment, workingDirectory: nil)
        } catch {
            guard mine == generation else { return }
            lastChecked = clock.now()
            settle(.failed(Self.launchWords(error)))
            return
        }
        guard mine == generation else { return }
        if !Self.lacksCommand(one) {
            lastChecked = clock.now()
            settle(Self.state(snapshot: one))
            return
        }
        // An engine from before `changes snapshot`: its three reads.
        let results: [ProcessResult]
        do {
            async let changes = runner.run(executable: exe, arguments: Self.changesArguments,
                                           environment: environment, workingDirectory: nil)
            async let engagement = runner.run(executable: exe, arguments: Self.engagementArguments,
                                              environment: environment, workingDirectory: nil)
            async let digest = runner.run(executable: exe, arguments: Self.digestArguments,
                                          environment: environment, workingDirectory: nil)
            results = try await [changes, engagement, digest]
        } catch {
            guard mine == generation else { return }
            lastChecked = clock.now()
            settle(.failed(Self.launchWords(error)))
            return
        }
        guard mine == generation else { return }
        lastChecked = clock.now()
        settle(Self.state(changes: results[0], engagement: results[1], digest: results[2]))
    }

    /// A failure after a good read keeps the good snapshot and says why in `refreshProblem`; anything else
    /// replaces the state.
    private func settle(_ next: State) {
        if case .failed(let why) = next, snapshot != nil {
            refreshProblem = why
            return
        }
        refreshProblem = nil
        state = next
    }

    /// Pure: what the three results mean together. Any `unsupported` wins over a failure, because
    /// the fix (update the engine or the app) is the same whichever document said so.
    nonisolated static func state(changes: ProcessResult, engagement: ProcessResult, digest: ProcessResult) -> State {
        let changesParsed = ChangesDocument.parse(changes.stdout)
        let engagementParsed = EngagementDocument.parse(engagement.stdout)
        let digestParsed = ChangesDigest.parse(digest.stdout)
        let all: [(String, ProcessResult, ChangesParseError?)] = [
            ("changes", changes, changesParsed.failureValue),
            ("engagement", engagement, engagementParsed.failureValue),
            ("digest", digest, digestParsed.failureValue),
        ]
        for (_, result, failure) in all {
            if failure != nil, lacksCommand(result) { return .unsupported }
            if case .unsupportedSchema? = failure { return .unsupported }
        }
        for (name, _, failure) in all where failure != nil {
            return .failed("The engine's \(name) report couldn't be read.")
        }
        guard case .success(let c) = changesParsed, case .success(let e) = engagementParsed,
              case .success(let d) = digestParsed else { return .failed("The engine's reports couldn't be read.") }
        return .loaded(ChangesSnapshot(changes: c, engagement: e, digest: d))
    }

    /// Pure: what `changes snapshot --json` means. Its three parts are the three documents, each read exactly as
    /// its own command's output is; a document that isn't one object with those parts couldn't be read.
    nonisolated static func state(snapshot result: ProcessResult) -> State {
        guard let object = try? JSONSerialization.jsonObject(with: result.stdout) as? [String: Any] else {
            return .failed("The engine's changes report couldn't be read.")
        }
        if let version = object["schema_version"] as? Int, version > ChangesDocument.supportedSchemaVersion {
            return .unsupported
        }
        func part(_ key: String) -> ProcessResult {
            let data = object[key].flatMap { value -> Data? in
                guard JSONSerialization.isValidJSONObject(value) else { return nil }
                return try? JSONSerialization.data(withJSONObject: value)
            } ?? Data()
            return ProcessResult(exitCode: result.exitCode, stdout: data, stderr: Data())
        }
        return state(changes: part("changes"), engagement: part("engagement"), digest: part("digest"))
    }

    /// What the tab says when running scoutctl threw: the engine-is-updating words for an engine that couldn't be
    /// started (the snapshot read and the older three reads alike), else the plain failure.
    nonisolated static func launchWords(_ error: any Error) -> String {
        error is EngineLaunchFailure ? EngineLaunchFailure.message : "Couldn't run Scout's engine."
    }

    /// Click's usage error for a subcommand this engine doesn't have.
    nonisolated static func lacksCommand(_ result: ProcessResult) -> Bool {
        let err = String(decoding: result.stderr, as: UTF8.self).lowercased()
        return result.exitCode == 2 && err.contains("no such command")
    }

    /// Watch the change and engagement logs and the governance-pending files, and re-read on a timer. Idempotent.
    func start(interval: TimeInterval = 300) {
        if watchTasks.isEmpty {
            let logs = DebouncedFileEvents(base: fileEvents, interval: .milliseconds(500)).events(for: logsDirectory)
            let pending = DebouncedFileEvents(base: fileEvents, interval: .milliseconds(500)).events(for: pendingDirectory)
            watchTasks = [
                Task { [weak self] in
                    for await event in logs where Self.watchedLogs.contains(event.url.lastPathComponent) {
                        await self?.refresh()
                    }
                },
                Task { [weak self] in
                    for await _ in pending { await self?.refresh() }
                },
            ]
        }
        readGate.staleAfter = 3 * interval
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: interval, repeats: true) { [weak self] _ in
            Task { await self?.tick() }
        }
    }

    isolated deinit {
        watchTasks.forEach { $0.cancel() }
        timer?.invalidate()
    }
}

private extension Result {
    var failureValue: Failure? {
        if case .failure(let error) = self { return error }
        return nil
    }
}
