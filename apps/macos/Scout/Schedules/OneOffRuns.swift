import SwiftUI

/// The kinds of run a person can start by hand, one button each.
nonisolated enum OneOffRunKind: String, CaseIterable, Identifiable, Sendable {
    case briefing, consolidation, dreaming, research

    var id: String { rawValue }

    /// The button's title.
    var title: String {
        switch self {
        case .briefing: "Briefing"
        case .consolidation: "Consolidation"
        case .dreaming: "Dreaming"
        case .research: "Research"
        }
    }

    /// The run in a sentence: "Starting a briefing…".
    var phrase: String {
        switch self {
        case .briefing: "a briefing"
        case .consolidation: "a consolidation"
        case .dreaming: "a dreaming run"
        case .research: "a research run"
        }
    }
}

/// Starting a run that belongs to no schedule: one click, and the rest of the
/// day runs exactly as if the button had not been pressed. Such a run must
/// not count as any schedule's own, so it restarts no schedule's wait between
/// runs and stands in for no scheduled run. It still obeys the spending limit
/// and "one run at a time".
nonisolated enum OneOffRuns {
    /// Whether the Schedules page shows the buttons. The engine's
    /// `schedule run-once` starts a run that no schedule owns: it records no
    /// schedule's last run and restarts no schedule's wait.
    static let engineCanStartThem = true

    /// The engine command that starts a one-off run of `kind`. The first
    /// arguments are the resolved prefix, never a hardcoded program name.
    /// `--json` (engine 0.18.31 and later) has it name a refusal's reason
    /// with a fixed code, so the app need not read its words.
    static func arguments(argumentsPrefix: [String], kind: OneOffRunKind, json: Bool = true) -> [String] {
        argumentsPrefix + ["schedule", "run-once", kind.rawValue] + (json ? ["--json"] : [])
    }

    /// A start the engine refused or couldn't make: its own words, for
    /// Details, and its reason code when it gave one (`run-once --json`).
    struct Failure: Equatable, Sendable {
        let details: String
        var reason: String? = nil
    }

    /// Where a click on one of the buttons has got to.
    enum Phase: Equatable, Sendable {
        case idle
        case starting(OneOffRunKind)
        case started(OneOffRunKind)
        /// `details` is the engine's own output, shown only behind Details;
        /// `reason` its code for why, when it gave one.
        case failed(OneOffRunKind, details: String, reason: String? = nil)

        var isStarting: Bool {
            if case .starting = self { return true }
            return false
        }

        /// The buttons stay off from the click until the run shows as going
        /// (then the run that is going keeps them off) or a minute passes: a
        /// second click in between would only be refused by the engine.
        var holdsTheButtons: Bool {
            switch self {
            case .starting, .started: true
            case .idle, .failed: false
            }
        }
    }

    /// Why the buttons are off, or nil when a run can be started: a usage
    /// limit is holding the runs (`held` says when they start again), or a
    /// run is already going (`runningName`). Scout runs one at a time.
    static func blockedReason(held: String?, runningName: String?) -> String? {
        if let held { return held }
        if let runningName { return "\(runningName) is running. Scout runs one at a time." }
        return nil
    }

    /// The line under the buttons: a start under way, one just made, or why
    /// no run can be started now. A run that has started soon shows as the
    /// run that is going, so that reason takes over from "Started".
    static func statusText(_ phase: Phase, blockedReason: String? = nil) -> String? {
        switch phase {
        case .idle, .failed: blockedReason
        case .starting(let kind): "Starting \(kind.phrase)…"
        case .started(let kind): blockedReason ?? "Started \(kind.phrase). It shows on the Today page in a moment."
        }
    }

    /// Why the engine said no: its reason code (`run-once --json`), or, from
    /// an engine too old to give one, the words of its `failed: …` line.
    /// The codes and the words are pinned on the engine's side in
    /// plugin/engine/tests/unit/test_run_once_app_contract.py.
    enum Refusal: Equatable, Sendable {
        /// Another run is going or about to start. Scout runs one at a time.
        case busy
        /// The scheduler is starting a run this moment.
        case schedulerStarting
        /// A Claude usage limit holds the runs; `until` is the engine's time
        /// ("10:05 EDT"), or nil when it gave none.
        case usageLimit(until: String?)
        /// Anything else: the engine couldn't start it.
        case other

        init(reason: String?, engineSaid said: String) {
            switch reason {
            case "run_live", "run_starting": self = .busy
            case "lock_held": self = .schedulerStarting
            case "usage_limit": self = .usageLimit(until: Self.until(in: said))
            case "unknown_kind", "spawn_failed": self = .other
            default: self.init(engineSaid: said)  // no code, or one this app doesn't know yet
            }
        }

        /// The time in "…holding Scout's runs until 10:05 EDT", or nil.
        private static func until(in said: String) -> String? {
            let until = said.range(of: "until ", options: [.caseInsensitive, .backwards])
                .map { said[$0.upperBound...].trimmingCharacters(in: .whitespacesAndNewlines.union(.init(charactersIn: "."))) }
            return until?.isEmpty == false ? until : nil
        }

        init(engineSaid said: String) {
            let text = said.lowercased()
            if text.contains("usage limit") {
                self = .usageLimit(until: Self.until(in: said))
            } else if text.contains("one at a time") {
                self = .busy
            } else if text.contains("scheduler is starting a run") {
                self = .schedulerStarting
            } else {
                self = .other
            }
        }
    }

    /// A start that failed, in plain words for its reason, the engine's
    /// output under Details. Only a failure the engine couldn't explain is an
    /// error; a run going, or a limit holding runs, is Scout working as meant.
    static func failedProblem(_ phase: Phase) -> Problem? {
        guard case .failed(let kind, let details, let reason) = phase else { return nil }
        let title = "Couldn't start \(kind.phrase)"
        switch Refusal(reason: reason, engineSaid: details) {
        case .busy:
            return Problem(severity: .info, title: title,
                           impact: "Another run is going or about to start, and Scout runs one at a time.",
                           fix: "Start it again once that run has finished. It shows on the Today page.",
                           details: details)
        case .schedulerStarting:
            return Problem(severity: .info, title: title,
                           impact: "A scheduled run was starting at that moment.",
                           fix: "Try again in a minute.",
                           details: details)
        case .usageLimit(let until):
            return Problem(severity: .info, title: title,
                           impact: "A Claude usage limit is holding Scout's runs"
                               + (until.map { " until \($0)" } ?? "") + ".",
                           fix: until.map { "Start it after \($0)." } ?? "Start it once the limit lifts.",
                           details: details)
        case .other:
            return Problem(severity: .error, title: title,
                           impact: "Scout's engine didn't start the run. Your schedules are unchanged.",
                           fix: "Try again. If it keeps failing, open Settings ▸ Engine and choose Check now.",
                           details: details)
        }
    }

    /// Ask the engine to start a one-off run. nil when it started; otherwise
    /// the engine's own words for why not, and its reason code if it gave
    /// one. An engine older than `--json` refuses the option (typer's usage
    /// error, exit 2, "No such option: --json"): it is asked once more
    /// without it. Nothing else is asked twice: each start is a paid run.
    static func start(_ kind: OneOffRunKind, runner: any ProcessRunner, scoutctl: URL, argumentsPrefix: [String],
                      workingDirectory: URL?) async -> Failure? {
        do {
            var result = try await runner.run(
                executable: scoutctl,
                arguments: arguments(argumentsPrefix: argumentsPrefix, kind: kind),
                environment: [:],
                workingDirectory: workingDirectory)
            if result.exitCode == 2, words(result.stderr).contains("No such option: --json") {
                result = try await runner.run(
                    executable: scoutctl,
                    arguments: arguments(argumentsPrefix: argumentsPrefix, kind: kind, json: false),
                    environment: [:],
                    workingDirectory: workingDirectory)
            }
            guard result.exitCode != 0 else { return nil }
            let said = words(result.stderr)
            return Failure(details: said.isEmpty ? "The engine stopped with code \(result.exitCode)." : said,
                           reason: reason(in: result.stdout))
        } catch {
            return Failure(details: error.localizedDescription)
        }
    }

    private static func words(_ data: Data) -> String {
        (String(data: data, encoding: .utf8) ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
    }

    /// The `reason` of `run-once --json`'s refusal, `{"ok": false, "reason": …}`
    /// on stdout, or nil when there is none.
    static func reason(in stdout: Data) -> String? {
        for line in words(stdout).split(whereSeparator: \.isNewline).reversed() {
            guard let object = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any],
                  object["ok"] as? Bool == false else { continue }
            return object["reason"] as? String
        }
        return nil
    }
}

/// "Start a one-off run:" and one button per kind of run. Off while a start
/// is under way, a run is already going, or runs are held, and says which.
struct OneOffRunBar: View {
    let phase: OneOffRuns.Phase
    /// Why no run can be started now (`OneOffRuns.blockedReason`), if so.
    let blockedReason: String?
    let onStart: (OneOffRunKind) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text("Start a one-off run")
                    .font(DS.font(.label))
                    .foregroundStyle(DS.Ink.p2)
                ForEach(OneOffRunKind.allCases) { kind in
                    Button(kind.title) { onStart(kind) }
                        .help("Starts \(kind.phrase) now. It belongs to no schedule, so your schedules run as planned.")
                        .accessibilityLabel("Start \(kind.phrase) now")
                }
                if phase.isStarting {
                    ProgressView().controlSize(.small)
                }
            }
            .buttonStyle(.ds(.secondary, size: .small))
            .disabled(phase.holdsTheButtons || blockedReason != nil)
            if let line = OneOffRuns.statusText(phase, blockedReason: blockedReason) {
                Text(line)
                    .font(DS.font(.caption))
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("One-off runs")
    }
}
