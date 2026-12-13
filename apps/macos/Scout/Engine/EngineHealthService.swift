import Foundation
import Combine

/// One observable answer to "is the engine there and healthy?" (spec §4.4).
/// Drives the window gate, Settings ▸ Engine and the sidebar badge.
@MainActor
final class EngineHealthService: ObservableObject {
    @Published private(set) var state: EngineState
    @Published private(set) var doctor: DoctorReport?
    @Published private(set) var lastError: String?
    @Published private(set) var lastChecked: Date?

    private let locator: EngineLocator
    private let runner: any ProcessRunner
    private let environment: [String: String]
    private var timer: Timer?

    /// Bumped at the entry of every `refresh()` call. A call only publishes
    /// its results while it's still holding the latest value — an
    /// overlapping call that was started earlier discards its (now stale)
    /// results instead of overwriting a fresher one (spec §4.4 re-entrancy).
    private var generation = 0

    /// Reads still running (#938): the timer's `tick()` skips while one runs, unless it has hung (`ReadGate`).
    /// Other callers (file events, a user action) still read at once.
    var readGate = ReadGate.forInterval(600)
    var isReading: Bool { readGate.isReading }

    /// The timer's read: skipped while an earlier read is still running and not hung.
    func tick() async {
        guard readGate.tickMayRead() else { return }
        await refresh()
    }

    /// `initialState` lets the caller pass the synchronously located state so
    /// the window gate is correct from the very first frame, before the async
    /// `refresh()` has had a chance to run.
    init(locator: EngineLocator, runner: any ProcessRunner, environment: [String: String] = [:],
         initialState: EngineState = .notInstalled) {
        self.locator = locator
        self.runner = runner
        self.environment = environment
        self.state = initialState
    }

    /// Gated tabs, a red doctor (install or run health), or a doctor that could not run at all (it
    /// threw, or printed something that isn't a report) — the last one would
    /// otherwise leave the sidebar dot off with health stuck at "Unknown".
    var needsAttention: Bool {
        Self.attentionNeeded(state: state, doctor: doctor, lastError: lastError)
    }

    /// `needsAttention` over given values, so `AppState` can derive the sidebar dot from
    /// the published values as they change.
    static func attentionNeeded(state: EngineState, doctor: DoctorReport?, lastError: String?) -> Bool {
        if state.gatesTabs { return true }
        if case .broken = state { return true }   // incl. a broken install someone else manages (no gate)
        if let doctor { return doctor.severity == .red || doctor.runHealth?.severity == .red }
        return lastError != nil
    }

    /// True once `startPeriodicRefresh()` has scheduled the 10-minute re-check.
    var isPeriodicRefreshScheduled: Bool { timer != nil }

    /// Locate off the main actor, run the doctor, publish on the main actor.
    ///
    /// Engines ≥ 0.10.0 emit JSON for `bootstrap doctor --json`; older adopted
    /// engines don't recognize `--json` and exit non-zero with a Click-style
    /// usage error. When the `--json` output doesn't parse, this retries once
    /// with the plain (legacy-text) form before giving up.
    ///
    /// Re-entrant: if a second `refresh()` starts before the first finishes,
    /// each publish below only takes effect while its call is still the most
    /// recently *started* one — whichever call is newest at the moment it
    /// tries to publish wins, and an older, slower call's results are
    /// discarded rather than overwriting the newer ones.
    func refresh() async {
        let readToken = readGate.begin()
        defer { readGate.end(readToken) }
        generation += 1
        let myGeneration = generation
        let locator = self.locator
        let located = await Task.detached { locator.locate() }.value
        guard myGeneration == generation else { return }
        state = located
        lastChecked = Date()
        // A broken pointer names a scoutctl that isn't there — including one
        // another installer manages, which no longer gates (Ruling 69 I6).
        let isBroken: Bool = { if case .broken = located { return true }; return false }()
        guard let scoutctl = located.scoutctl, !located.gatesTabs || located.isManaged, !isBroken else {
            // No doctor runs for this state, so an earlier doctor failure no
            // longer describes anything — don't leave it on screen.
            doctor = nil
            lastError = nil
            return
        }
        do {
            let jsonResult = try await runner.run(executable: scoutctl, arguments: ["bootstrap", "doctor", "--json"],
                                                  environment: environment, workingDirectory: nil)
            guard myGeneration == generation else { return }
            if let report = DoctorReport.parse(stdout: jsonResult.stdout, stderr: jsonResult.stderr) {
                doctor = report
                lastError = nil
                return
            }
            let textResult = try await runner.run(executable: scoutctl, arguments: ["bootstrap", "doctor"],
                                                   environment: environment, workingDirectory: nil)
            guard myGeneration == generation else { return }
            // Legacy text: `error:` lines arrive on stderr, the rest on stdout.
            if let report = DoctorReport.parse(stdout: textResult.stdout, stderr: textResult.stderr) {
                doctor = report
                lastError = nil
            } else {
                doctor = nil
                let source = textResult.stderr.isEmpty ? textResult.stdout : textResult.stderr
                lastError = "doctor output not understood: \(ScheduleService.previewBytes(source, max: 200))"
            }
        } catch {
            guard myGeneration == generation else { return }
            doctor = nil
            lastError = "could not run scoutctl: \(String(describing: error).prefix(160))"
        }
    }

    /// Marks a doctor warning reviewed at the fingerprint the owner saw, or (`reviewed: false`)
    /// shows it again, through `scoutctl bootstrap review-warning` (UI audit R13), then re-runs
    /// the doctor. The engine keeps reviews outside the vault, where scheduled runs can't write.
    /// Returns nil when it worked, else what went wrong in the owner's words.
    func setReviewed(_ review: HealthSummary.Review, reviewed: Bool) async -> String? {
        guard let scoutctl = state.scoutctl else { return "Scout's engine isn't set up, so nothing was changed." }
        let args = ["bootstrap", "review-warning", review.id, "--json"]
            + (reviewed ? ["--fingerprint", review.fingerprint] : ["--undo"])
        do {
            let result = try await runner.run(executable: scoutctl, arguments: args, environment: environment,
                                              workingDirectory: nil)
            if result.exitCode != 0 {
                return Self.reviewProblem(exitCode: result.exitCode, stderr: result.stderr)
            }
        } catch {
            return "Couldn't run Scout's engine: \(String(describing: error).prefix(160))"
        }
        await refresh()
        return nil
    }

    nonisolated static func reviewProblem(exitCode: Int32, stderr: Data) -> String {
        let text = String(decoding: stderr, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        if text.hasPrefix("refused:") && text.contains("inside a scheduled run") {
            // The engine's process check saw a live run (a development build outside /Applications can look
            // like one): nothing is wrong with the request itself.
            return "A Scout run is going on right now, so Scout can't tell this came from you. Try again after the current run finishes."
        }
        if text.hasPrefix("refused:") {
            return "Scout refused: only you, not a scheduled run, can mark a warning reviewed."
        }
        if text.contains("No such command") {
            return "This version of Scout's engine can't mark warnings reviewed. Update Scout, then try again."
        }
        let detail = text.isEmpty ? "exit \(exitCode)" : String(text.prefix(200))
        return "Couldn't save the review (\(detail))."
    }

    /// Re-check every 10 minutes (spec §4.4).
    func startPeriodicRefresh(interval: TimeInterval = 600) {
        readGate.staleAfter = 3 * interval
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: interval, repeats: true) { [weak self] _ in
            Task { await self?.tick() }
        }
    }

    isolated deinit {
        timer?.invalidate()
    }
}
