import Combine
import Foundation
import os

/// What Scout wrote lately, for the Knowledge Base page's "New and changed":
/// the Scout folder's saves from `scoutctl kb delta --reader owner --json`,
/// grouped by the run or session that made them (`KBChanges`).
///
/// It lives as long as the app, so coming back to the page shows the list
/// it had at once and reads again behind it. It also remembers when the
/// list was last looked at, so the page can mark what is newer.
@MainActor
final class KBChangesService: ObservableObject {
    enum State: Equatable {
        /// Nothing asked for yet.
        case idle
        /// The first read is running; there is no list to show.
        case loading
        case loaded
        /// The first read failed; there is no list to show.
        case failed(Failure)
    }

    /// Why a read failed, in words for the page.
    enum Failure: Error, Equatable {
        /// The engine has no `kb delta`.
        case engineTooOld
        /// The Scout folder keeps no history to read changes from.
        case noHistory
        /// The engine ran and reported an error.
        case engineError
        /// The engine answered with something that isn't the list.
        case unreadableAnswer
        /// The engine couldn't be started.
        case couldNotStart

        var message: String {
            switch self {
            case .engineTooOld:
                return "This version of Scout's engine can't list what changed. Updating the engine adds it."
            case .noHistory:
                return "The Scout folder keeps no history of its changes, so there is nothing to list."
            case .engineError:
                return "Scout's engine reported an error when asked what changed."
            case .unreadableAnswer:
                return "Scout's engine answered, but not with a list of changes."
            case .couldNotStart:
                return "Scout's engine couldn't be started."
            }
        }

        static func from(stderr: String) -> Failure {
            if stderr.contains("No such command") { return .engineTooOld }
            if stderr.contains("not a git repository") { return .noHistory }
            return .engineError
        }
    }

    @Published private(set) var state: State = .idle
    @Published private(set) var entries: [KBChangeEntry] = []
    /// What is newer than this is marked new. Nil on a first look.
    @Published private(set) var newSince: Date?
    /// How far back the list on screen goes.
    @Published private(set) var windowHours = KBChanges.defaultWindowHours
    /// A read is running behind a list already on screen.
    @Published private(set) var isRefreshing = false
    /// The last read failed, and the list on screen is the one before it.
    @Published private(set) var refreshProblem: Failure?
    /// When the list on screen was read.
    private(set) var loadedAt: Date?

    static let lastLookedKey = "kbChangesLastLooked"
    private static let log = Logger(subsystem: "com.scout.Scout", category: "KBChanges")

    private let scoutctl: URL
    private let runner: any ProcessRunner
    private let argumentsPrefix: [String]
    private let vault: URL
    private let defaults: UserDefaults
    private let now: () -> Date
    private var lastVisit: UUID?
    private var readTask: Task<Void, Never>?

    init(
        scoutctl: URL,
        runner: any ProcessRunner,
        argumentsPrefix: [String] = [],
        vault: URL,
        defaults: UserDefaults = .standard,
        now: @escaping () -> Date = Date.init
    ) {
        self.scoutctl = scoutctl
        self.runner = runner
        self.argumentsPrefix = argumentsPrefix
        self.vault = vault
        self.defaults = defaults
        self.now = now
    }

    nonisolated static func deltaArguments(vault: URL, since: String) -> [String] {
        ["kb", "delta", "--since", since, "--reader", "owner", "--json", "--repo", vault.path]
    }

    /// When a list was last on screen, kept between launches.
    var lastLooked: Date? {
        (defaults.object(forKey: Self.lastLookedKey) as? Double).map(Date.init(timeIntervalSince1970:))
    }

    /// The list came on screen during page visit `visit`. The first time in
    /// a visit, what counts as new is fixed for the rest of it: everything
    /// since the list was last on screen. Reads again when the list is old.
    func look(visit: UUID, maxAge: TimeInterval = 30) {
        if visit != lastVisit {
            lastVisit = visit
            newSince = lastLooked
        }
        refreshIfStale(maxAge: maxAge)
    }

    /// Reads again unless a read is running or the list is younger than `maxAge`.
    func refreshIfStale(maxAge: TimeInterval = 30) {
        if let loadedAt, now().timeIntervalSince(loadedAt) < maxAge { return }
        refresh()
    }

    /// Reads the list. One read at a time: a second ask while one runs is dropped.
    func refresh() {
        guard readTask == nil else { return }
        if state == .loaded { isRefreshing = true } else { state = .loading }
        readTask = Task { [weak self] in
            await self?.read()
            self?.readTask = nil
        }
    }

    /// What takes a listed change back, through the same engine and for the
    /// same Scout folder. The list is read again after it.
    func undoModel(for request: KBUndoRequest) -> KBUndoModel {
        KBUndoModel(request: request, scoutctl: scoutctl, runner: runner,
                    argumentsPrefix: argumentsPrefix, vault: vault) { [weak self] in
            await self?.refreshAfterChange()
        }
    }

    /// Reads the list anew: a read already running may have started before
    /// the change, so it is waited for first.
    func refreshAfterChange() async {
        await readTask?.value
        await refreshAndWait()
    }

    /// `refresh()`, and wait for it (tests).
    func refreshAndWait() async {
        refresh()
        await readTask?.value
    }

    private func read() async {
        let started = now()
        let hours = KBChanges.windowHours(lastLooked: newSince, now: started)
        let arguments = argumentsPrefix
            + Self.deltaArguments(vault: vault, since: KBChanges.sinceArgument(hours: hours))
        let outcome: Result<[KBChangeEntry], Failure>
        do {
            let result = try await runner.run(
                executable: scoutctl, arguments: arguments, environment: [:], workingDirectory: vault)
            if result.exitCode == 0 {
                if let commits = try? KBDeltaCommit.decodeList(result.stdout) {
                    outcome = .success(KBChanges.entries(from: commits))
                } else {
                    Self.log.error("kb delta printed something that isn't its list")
                    outcome = .failure(.unreadableAnswer)
                }
            } else {
                // stderr may name a vault path: keep it out of the public log.
                let stderr = String(data: result.stderr, encoding: .utf8) ?? ""
                Self.log.error("kb delta exited \(result.exitCode): \(stderr, privacy: .private)")
                outcome = .failure(.from(stderr: stderr))
            }
        } catch {
            Self.log.error("kb delta failed: \(error.localizedDescription, privacy: .public)")
            outcome = .failure(.couldNotStart)
        }
        isRefreshing = false
        switch outcome {
        case .success(let read):
            if read != entries { entries = read }
            windowHours = hours
            refreshProblem = nil
            loadedAt = started
            state = .loaded
            // The list is on screen now: the next visit marks what came after it.
            defaults.set(started.timeIntervalSince1970, forKey: Self.lastLookedKey)
        case .failure(let failure):
            if state == .loaded { refreshProblem = failure } else { state = .failed(failure) }
        }
    }
}
