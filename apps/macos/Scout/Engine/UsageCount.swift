import Combine
import Foundation

/// The optional weekly usage count: `scoutctl telemetry status --json` (engine `scout/telemetry.py`). Off until the
/// owner turns it on. The engine sends it; the app only asks, shows and stores the choice.
///
/// A contract with the engine: the tests decode its generated
/// `plugin/engine/tests/fixtures/contract/telemetry-status.json`.
nonisolated struct UsageCount: Equatable, Sendable, Decodable {
    let schemaVersion: Int
    let enabled: Bool
    /// The owner has answered neither yes nor no, and hasn't set DO_NOT_TRACK: the one time the app may ask.
    let mayAsk: Bool
    let lastSent: String?
    /// The whole message, as the engine sends it.
    let message: String
    let url: String

    private enum CodingKeys: String, CodingKey {
        case enabled, message, url
        case schemaVersion = "schema_version", mayAsk = "may_ask", lastSent = "last_sent"
    }

    /// The schema this build reads; a newer one is refused rather than half-read.
    static let supportedSchema = 1

    static func parse(_ data: Data) -> UsageCount? {
        guard let status = try? JSONDecoder().decode(UsageCount.self, from: data),
              status.schemaVersion == supportedSchema else { return nil }
        return status
    }

    // MARK: words (PRIVACY.md, "The optional usage count", says the same)

    static let title = "Share a small weekly count"
    static let help = "Once a week, Scout tells the project that this copy is in use. It sends a random ID and Scout's version, never your notes, your name or what Scout did."
    static let question = "Help the project see that Scout is being used?"
    static let yes = "Share the count"
    static let no = "No thanks"
    static let whereToChange = "You can change this in Settings ▸ General."

    /// The switch's help line, with when the count last went once it's on.
    var switchHelp: String {
        guard enabled else { return Self.help }
        guard let day = lastSent?.prefix(10), !day.isEmpty else { return Self.help + " Not sent yet." }
        return Self.help + " Last sent \(day)."
    }
}

/// Reads and stores the owner's choice about the usage count, through `scoutctl telemetry`.
@MainActor
final class UsageCountService: ObservableObject {
    @Published private(set) var status: UsageCount?
    /// Why there is no status, or why the last change failed, in plain words.
    @Published private(set) var lastError: String?
    @Published private(set) var working = false
    /// The engine said the owner may be asked since this service started. Setup keeps showing the switch after an answer.
    @Published private(set) var offered = false

    private let runner: any ProcessRunner
    private let environment: [String: String]
    private let scoutctl: @MainActor () -> URL?

    init(runner: any ProcessRunner, environment: [String: String], scoutctl: @escaping @MainActor () -> URL?) {
        self.runner = runner
        self.environment = environment
        self.scoutctl = scoutctl
    }

    /// Read the choice. Sends nothing.
    func refresh() async { await perform(nil) }

    /// Store the owner's answer: only ever called from their click. Turning it off also deletes the random ID.
    func set(_ on: Bool) async { await perform(on) }

    private func perform(_ change: Bool?) async {
        guard !working else { return }
        guard let exe = scoutctl() else {
            status = nil
            lastError = "Scout's engine isn't set up yet."
            return
        }
        working = true
        defer { working = false }
        var changeError: String?
        do {
            if let change {
                let result = try await run(exe, [change ? "on" : "off"])
                if result.exitCode != 0 {
                    changeError = "Couldn't save that: \(RunProtectionService.firstLine(result.stderr))"
                }
            }
            let result = try await run(exe, ["status", "--json"])
            status = UsageCount.parse(result.stdout)
            lastError = changeError ?? (status == nil ? Self.explain(result) : nil)
        } catch {
            status = nil
            lastError = EngineLaunchFailure.explain(error)
        }
        if status?.mayAsk == true { offered = true }
    }

    private func run(_ exe: URL, _ arguments: [String]) async throws -> ProcessResult {
        try await runner.run(executable: exe, arguments: ["telemetry"] + arguments,
                             environment: environment, workingDirectory: nil)
    }

    /// Why `telemetry status` gave no answer: an engine from before it, or something else.
    nonisolated static func explain(_ result: ProcessResult) -> String {
        if String(decoding: result.stderr, as: UTF8.self).contains("No such command") {
            return "This engine is too old for the usage count, so nothing is sent. Update the engine to see it."
        }
        if result.exitCode == 0 {
            return "The engine's usage count report is in a format this app doesn't read. Update the app."
        }
        return "Couldn't read the usage count setting: \(RunProtectionService.firstLine(result.stderr))"
    }
}
