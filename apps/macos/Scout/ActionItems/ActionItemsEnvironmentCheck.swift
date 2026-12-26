import Foundation

/// Result of the action-items writer environment probe.
///
/// v0.5.2 rewrite: pre-v0.5.2 this carried `python3Path` and `missingScripts`
/// because the writer shelled out to standalone Python scripts. The writer
/// now goes through `scoutctl action-items <op>`, so the only thing we need
/// to verify is that scoutctl exists AND exposes the action-items command
/// group. Old fields are kept as deprecated stubs so views that reference
/// them by name still compile during the transition; treat them as empty.
struct ActionItemsEnvironmentResult: Equatable, Sendable {
    let ok: Bool
    /// One-line diagnostic shown in the env banner when `ok == false`.
    let message: String?
    /// The engine runs but predates `action-items`: an update fixes it.
    var engineTooOld: Bool = false

    /// Convenience for view code that just wants a yes/no.
    static let okResult = ActionItemsEnvironmentResult(ok: true, message: nil)
}

/// Thrown instead of running a write while the environment check fails: the
/// page has turned its writes off (its banner says so), and this keeps any
/// path that still reaches a write (undo, redo, a missed control) from
/// running `scoutctl action-items` anyway.
struct ActionItemsWritesOffError: Error, LocalizedError, Equatable {
    /// Why writes are off: the engine check failed, or the page shows a day before today.
    enum Reason: Equatable { case engine, earlierDay }
    var reason: Reason = .engine

    var errorDescription: String? {
        switch reason {
        case .engine: "The Daily Briefing can't save changes because the engine check failed."
        case .earlierDay: "This day is read only. Go to today to change action items."
        }
    }
}

/// Probes scoutctl to verify the Daily Briefing's writes will work. Runs
/// `scoutctl action-items --help` and checks for a clean exit. Failure modes:
///   - no scoutctl at the located path (ENOENT — no engine was found)
///   - scoutctl present but doesn't expose `action-items` (very old plugin)
final class ActionItemsEnvironmentCheck: @unchecked Sendable {
    /// The check's message when scoutctl predates `action-items`.
    static let tooOldMessage = "scoutctl is too old. Update scout-plugin so the Daily Briefing can save changes."

    private let scoutctl: URL
    private let argumentsPrefix: [String]
    private let runner: any ProcessRunner

    init(
        scoutctl: URL,
        argumentsPrefix: [String] = [],
        runner: any ProcessRunner
    ) {
        self.scoutctl = scoutctl
        self.argumentsPrefix = argumentsPrefix
        self.runner = runner
    }

    func run() async throws -> ActionItemsEnvironmentResult {
        let probe: ProcessResult
        do {
            probe = try await runner.run(
                executable: scoutctl,
                arguments: argumentsPrefix + ["action-items", "--help"],
                environment: [:],
                workingDirectory: nil
            )
        } catch {
            return ActionItemsEnvironmentResult(
                ok: false,
                message: "Scout engine not found — see Settings ▸ Engine."
            )
        }
        if probe.exitCode != 0 {
            let stderr = String(data: probe.stderr, encoding: .utf8) ?? ""
            let snippet = ScheduleService.previewBytes(probe.stderr, max: 120)
            let detail = snippet.isEmpty ? "exit \(probe.exitCode)" : snippet
            // Old scoutctl versions predate the action-items subcommand.
            let stale = stderr.lowercased().contains("no such command")
                || stderr.lowercased().contains("no such option")
            return ActionItemsEnvironmentResult(
                ok: false,
                message: stale
                    ? Self.tooOldMessage
                    : "scoutctl action-items unavailable: \(detail)",
                engineTooOld: stale
            )
        }
        return .okResult
    }
}
