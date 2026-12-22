import Foundation

/// Counts a successful app edit as engagement: after the wrapped git service commits, `record` starts.
///
/// Every app write that reaches the vault commits through a `GitServiceProtocol`, so wrapping the one the
/// writers share counts each successful edit without touching the writers. A commit that throws records
/// nothing. `record` never holds up or fails the write: it is started after the commit succeeded and not
/// awaited, so a slow `scoutctl` doesn't slow the save. An edit made while a run is live may go uncounted
/// (the engine refuses an owner record it can't tell apart from the run's); the edit itself still lands.
nonisolated final class EngagementRecordingGit: GitServiceProtocol {
    /// Starts `record` without waiting for it. Tests pass one that keeps the task, to await it.
    typealias Spawn = @Sendable (@escaping @Sendable () async -> Void) -> Void

    static let detached: Spawn = { work in Task { await work() } }

    private let base: any GitServiceProtocol
    private let record: @Sendable () async -> Void
    private let spawn: Spawn

    init(
        base: any GitServiceProtocol,
        record: @escaping @Sendable () async -> Void,
        spawn: @escaping Spawn = EngagementRecordingGit.detached
    ) {
        self.base = base
        self.record = record
        self.spawn = spawn
    }

    func commitPaths(_ relPaths: [String], message: String) async throws {
        try await base.commitPaths(relPaths, message: message)
        spawn(record)
    }
}

/// Late binding for `EngagementRecordingGit`'s `record`: the writers are built before `ChangesDecisions`
/// exists, so they get this and `AppState` binds the decisions object once it has made it. Held weakly (the
/// app owns `ChangesDecisions`); until bound, it records nothing. A refused or failing `.appEdit` is
/// ignored: counting an edit never decides whether the edit worked.
@MainActor
final class EngagementRecorder {
    private weak var decisions: ChangesDecisions?

    func bind(_ decisions: ChangesDecisions) { self.decisions = decisions }

    func record() async {
        guard let decisions else { return }
        _ = await decisions.perform(.appEdit)
    }
}
