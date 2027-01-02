import Combine
import Foundation

/// Runs the engine's commands for Settings ▸ General ▸ Tools: `connectors tools` (reads), and `connectors enable`
/// and `disable`, which change the live instructions the way setup did, keeping the owner's edits.
@MainActor
final class ConnectorToolsService: ObservableObject {
    nonisolated enum Work: Equatable, Sendable { case checking, changing(String) }

    @Published private(set) var tools: ConnectorTools?
    /// Why there is no list, or what the last change left to say.
    @Published private(set) var note: String?
    @Published private(set) var work: Work?

    private let runner: any ProcessRunner
    private let environment: [String: String]
    private let scoutctl: @MainActor () -> URL?

    init(runner: any ProcessRunner, environment: [String: String], scoutctl: @escaping @MainActor () -> URL?) {
        self.runner = runner
        self.environment = environment
        self.scoutctl = scoutctl
    }

    /// Asks Claude Code what is connected, which can take some seconds.
    func refresh() async {
        guard work == nil else { return }
        work = .checking
        defer { work = nil }
        note = nil
        await read()
    }

    /// Turns `tool` on or off, with what it asks of the owner. An empty input is left as it is stored.
    func set(_ tool: ConnectorTools.Tool, on: Bool, inputs: [String: String] = [:]) async {
        guard work == nil else { return }
        guard let exe = scoutctl() else { note = Self.noEngine; return }
        work = .changing(tool.key)
        defer { work = nil }
        note = nil
        var args = ["connectors", on ? "enable" : "disable", tool.key, "--no-wait", "--json"]
        if on {
            for (name, value) in inputs.sorted(by: { $0.key < $1.key }) {
                let value = value.trimmingCharacters(in: .whitespacesAndNewlines)
                if !value.isEmpty { args += ["--input", "\(name)=\(value)"] }
            }
        }
        var said: String?
        do {
            let result = try await runner.run(executable: exe, arguments: args, environment: environment, workingDirectory: nil)
            said = ConnectorChange.parse(result.stdout).map(\.note) ?? Self.explain(result)
        } catch {
            said = EngineLaunchFailure.explain(error)
        }
        await read()
        if let said { note = said }
    }

    private func read() async {
        guard let exe = scoutctl() else { note = Self.noEngine; return }
        do {
            let result = try await runner.run(executable: exe, arguments: ["connectors", "tools", "--json"],
                                              environment: environment, workingDirectory: nil)
            if let parsed = ConnectorTools.parse(result.stdout) { tools = parsed } else { note = Self.explain(result) }
        } catch {
            note = EngineLaunchFailure.explain(error)
        }
    }

    nonisolated private static let noEngine = "Scout's engine isn't set up yet."

    nonisolated static func explain(_ result: ProcessResult) -> String {
        if String(decoding: result.stderr, as: UTF8.self).contains("No such command") {
            return "This engine is too old to change tools here. Update the engine first."
        }
        return "Couldn't check your tools: \(RunProtectionService.firstLine(result.stderr))"
    }
}
