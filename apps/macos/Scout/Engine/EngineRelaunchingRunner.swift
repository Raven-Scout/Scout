import Foundation
import os

/// The engine could not be started, and looking for it again did not help.
nonisolated struct EngineLaunchFailure: Error, LocalizedError, CustomStringConvertible, Equatable {
    /// What the owner reads.
    static let message = "Scout's engine couldn't be started. It may be updating: try again in a moment, "
        + "and check Settings ▸ Engine if it keeps happening."
    /// What the first launch failed with. Logged privately, never shown: it names paths.
    let details: String

    var message: String { Self.message }
    var errorDescription: String? { Self.message }
    var description: String { Self.message }

    /// What a gated service shows when running scoutctl threw: the plain words above for an engine that
    /// couldn't be started, else the error after "Couldn't run scoutctl:".
    static func explain(_ error: any Error) -> String {
        if let failure = error as? EngineLaunchFailure { return failure.message }
        return "Couldn't run scoutctl: \(String(describing: error).prefix(160))"
    }
}

nonisolated extension EngineState {
    /// The found engine's scoutctl for a service that runs nothing while setup gates the tabs or the engine is
    /// broken (`AppState`'s `gatedEngine`), or nil.
    var gatedScoutctl: URL? {
        guard !gatesTabs else { return nil }
        if case .broken = self { return nil }
        return scoutctl
    }
}

/// Where to look for the engine after a gated service could not start the one `gatedEngine` handed it.
///
/// `gatedEngine` answers from `EngineHealthService.state`, which is as old as the last health check. An engine
/// upgrade swaps the engine checkout or its venv underneath that answer, and until the next check the path it
/// names is not there. This looks again, under the same gate, and waits a few seconds while the engine pointer
/// names a scoutctl that is missing (an upgrade between removing the old one and writing the new one).
nonisolated struct EngineRecovery: Sendable {
    /// `EngineLocator.locate()`, off the main actor.
    var locate: @Sendable () async -> EngineState
    /// The scoutctl every other service runs (`AppState.serviceScoutctl`): the `~/.local/bin` shim for an engine
    /// the app manages, which `bootstrap` re-renders on every upgrade. Tried last, and only while the gate passes.
    var fallback: URL?
    /// Told the state the search ended on, whether a retry follows or it gave up, so the health service can
    /// catch up: `gatedEngine` then hands out the new path, or nothing while the engine stays broken.
    var settled: @Sendable (EngineState) async -> Void = { _ in }
    var pause: Duration = .milliseconds(500)
    var maxPauses = 6
    var sleep: @Sendable (Duration) async -> Void = { try? await Task.sleep(for: $0) }

    /// The paths to try, best first, after `failed` could not be started. Empty when the engine is gated.
    func candidates(after failed: URL) async -> [URL] {
        var pauses = 0
        while true {
            let state = await locate()
            if let exe = state.gatedScoutctl {
                // The same path again: nothing has moved yet (a venv rebuilt in place), so give it one pause first.
                if exe == failed, pauses == 0 {
                    pauses += 1
                    await sleep(pause)
                    continue
                }
                await settled(state)
                return [exe] + (fallback.map { $0 == exe ? [] : [$0] } ?? [])
            }
            // Only a broken pointer is worth waiting for; "not installed" and "not set up" stay gated.
            guard case .broken = state, pauses < maxPauses else {
                await settled(state)
                return []
            }
            pauses += 1
            await sleep(pause)
        }
    }
}

/// Runs a gated service's `scoutctl` call, and when the engine could not be *started*, looks for the engine
/// again and tries once more (`EngineRecovery`).
///
/// A retry can never apply a change twice: it happens only when the launch threw `ProcessLaunchError`, which a
/// runner throws when no process ever existed, so no engine code ran. A call that started is returned or
/// thrown as it is, whatever its exit code. Each candidate path is tried at most once per call.
///
/// Calls that fail on the same path at the same time share one search (the Changes tab reads three things
/// at once).
nonisolated struct EngineRelaunchingRunner: ProcessRunner {
    let base: any ProcessRunner
    let recovery: EngineRecovery
    private let searches = Searches()

    init(base: any ProcessRunner, recovery: EngineRecovery) {
        self.base = base
        self.recovery = recovery
    }

    private static let log = Logger(subsystem: "com.scout.Scout", category: "EngineRelaunchingRunner")

    func run(executable: URL, arguments: [String], environment: [String: String],
             workingDirectory: URL?) async throws -> ProcessResult {
        let first: ProcessLaunchError
        do {
            return try await base.run(executable: executable, arguments: arguments, environment: environment,
                                      workingDirectory: workingDirectory)
        } catch let error as ProcessLaunchError where executable.lastPathComponent == "scoutctl" {
            first = error
        }
        var tried: Set<URL> = []
        let candidates = await searches.candidates(after: executable, recovery)
        for candidate in candidates where tried.insert(candidate).inserted {
            do {
                return try await base.run(executable: candidate, arguments: arguments, environment: environment,
                                          workingDirectory: workingDirectory)
            } catch is ProcessLaunchError {
                continue
            }
        }
        let failure = EngineLaunchFailure(details: "\(executable.path): \(first)")
        Self.log.error("engine launch failed after looking again: \(failure.details, privacy: .private)")
        throw failure
    }

    /// One search in flight per failed path.
    private actor Searches {
        private var running: [URL: Task<[URL], Never>] = [:]

        func candidates(after failed: URL, _ recovery: EngineRecovery) async -> [URL] {
            if let task = running[failed] { return await task.value }
            let task = Task { await recovery.candidates(after: failed) }
            running[failed] = task
            let found = await task.value
            running[failed] = nil
            return found
        }
    }
}
