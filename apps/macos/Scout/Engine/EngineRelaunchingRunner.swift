import Foundation

/// The engine could not be started, and looking for it again did not help.
nonisolated struct EngineLaunchFailure: Error, LocalizedError, CustomStringConvertible, Equatable {
    /// What the owner reads.
    static let message = "Scout's engine couldn't be started. It may be updating: try again in a moment, "
        + "and check Settings ▸ Engine if it keeps happening."
    /// What the first launch failed with, for logs and copied details.
    let details: String

    var message: String { Self.message }
    var errorDescription: String? { Self.message }
    var description: String { Self.message }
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
    /// Told the state a retry is about to use, so the health service can catch up.
    var found: @Sendable (EngineState) async -> Void = { _ in }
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
                await found(state)
                return [exe] + (fallback.map { $0 == exe ? [] : [$0] } ?? [])
            }
            // Only a broken pointer is worth waiting for; "not installed" and "not set up" stay gated.
            guard case .broken = state, pauses < maxPauses else { return [] }
            pauses += 1
            await sleep(pause)
        }
    }
}

/// Runs a gated service's `scoutctl` call, and when the engine could not be *started*, looks for the engine
/// again and tries once more (`EngineRecovery`).
///
/// A retry can never apply a change twice: it happens only when the first launch failed before a process
/// existed (`isLaunchFailure`), so no engine code ran. A call that started is returned or thrown as it is,
/// whatever its exit code. Each candidate path is tried at most once.
nonisolated struct EngineRelaunchingRunner: ProcessRunner {
    let base: any ProcessRunner
    let recovery: EngineRecovery

    func run(executable: URL, arguments: [String], environment: [String: String],
             workingDirectory: URL?) async throws -> ProcessResult {
        let first: any Error
        do {
            return try await base.run(executable: executable, arguments: arguments, environment: environment,
                                      workingDirectory: workingDirectory)
        } catch {
            guard executable.lastPathComponent == "scoutctl", Self.isLaunchFailure(error) else { throw error }
            first = error
        }
        var tried: Set<URL> = []
        for candidate in await recovery.candidates(after: executable) where tried.insert(candidate).inserted {
            do {
                return try await base.run(executable: candidate, arguments: arguments, environment: environment,
                                          workingDirectory: workingDirectory)
            } catch {
                guard Self.isLaunchFailure(error) else { throw error }
            }
        }
        throw EngineLaunchFailure(details: String(describing: first))
    }

    /// True when `error` says the executable was never started: it is missing, not executable, or its
    /// interpreter is missing. These are what `Process.run()` throws before a child exists.
    static func isLaunchFailure(_ error: any Error) -> Bool {
        var next: NSError? = error as NSError
        while let e = next {
            switch e.domain {
            case NSCocoaErrorDomain where cocoaLaunchCodes.contains(e.code): return true
            case NSPOSIXErrorDomain where posixLaunchCodes.contains(Int32(truncatingIfNeeded: e.code)): return true
            default: next = e.userInfo[NSUnderlyingErrorKey] as? NSError
            }
        }
        return false
    }

    private static let cocoaLaunchCodes: Set<Int> = [
        NSFileNoSuchFileError, NSFileReadNoSuchFileError, NSFileReadNoPermissionError,
        NSExecutableNotLoadableError, NSExecutableLoadError,
    ]
    private static let posixLaunchCodes: Set<Int32> = [ENOENT, EACCES, ENOEXEC, ENOTDIR, ESTALE]
}
