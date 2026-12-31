import Combine
import Foundation

/// Adds any tool connected to Claude to what Scout reads (#321), for Settings ▸ Tools and setup's last step.
///
/// Three steps, each on the owner's press:
/// - `connectors uncovered --json`: what is connected that Scout doesn't read. No Claude call.
/// - `connectors custom connect --server=<name> --dry-run`: what Scout would read there. Writes nothing.
/// - `connectors custom add --file <the shown definition> --no-wait`, once per part the owner kept.
///
/// It never runs `connect` without `--dry-run`: that asks Claude for a new draft, which could add something the
/// owner was not shown.
@MainActor
final class ToolConnectService: ObservableObject {
    nonisolated enum Work: Equatable, Sendable {
        case checking
        case looking(String)
        case adding(String)
    }

    /// The tools Scout doesn't read; nil until the first check that worked.
    @Published private(set) var servers: [ToolConnect.Server]?
    /// The tool whose parts are shown, and what the look found.
    @Published private(set) var looked: (server: ToolConnect.Server, look: ToolConnect.Look)?
    @Published private(set) var work: Work?
    /// What the last step said.
    @Published private(set) var message: String?
    @Published private(set) var failed = false

    private let runner: any ProcessRunner
    private let environment: @MainActor () -> [String: String]
    private let scoutctl: @MainActor () -> URL?
    private let claudePath: @MainActor () async -> String?

    init(runner: any ProcessRunner, environment: @escaping @MainActor () -> [String: String],
         scoutctl: @escaping @MainActor () -> URL?, claudePath: @escaping @MainActor () async -> String?) {
        self.runner = runner
        self.environment = environment
        self.scoutctl = scoutctl
        self.claudePath = claudePath
    }

    /// Ask Claude Code which tools are connected. It contacts each one, so it runs only when asked.
    func check() async {
        guard work == nil else { return }
        clear()
        await perform(.checking) { exe, claude in try await self.readServers(exe, claude) }
    }

    /// What Scout would read from `server`. Writes nothing.
    func look(at server: ToolConnect.Server) async {
        guard work == nil, server.canLook else { return }
        clear()
        looked = nil
        await perform(.looking(server.name)) { exe, claude in
            // One argument, so a name that starts with a dash is still a name.
            let result = try await self.run(exe, ["connectors", "custom", "connect", "--server=\(server.name)", "--dry-run"] + claude)
            guard let look = ToolConnect.look(result.stdout, server: server.name) else {
                return self.refuse(Self.unreadable(result))
            }
            self.looked = (server, look)
        }
    }

    /// Back to the list.
    func close() {
        guard work == nil else { return }
        clear()
        looked = nil
    }

    /// Add the parts of the shown tool whose keys are in `keys`, each exactly as it was shown.
    /// `inputs` holds the owner's values by key, then by name.
    func add(_ keys: Set<String>, inputs: [String: [String: String]] = [:]) async {
        guard work == nil, let looked, case .offers(let offers, _) = looked.look else { return }
        let chosen = offers.filter { keys.contains($0.key) }
        guard !chosen.isEmpty else { return }
        clear()
        if let missing = Self.missing(chosen, inputs: inputs) { return refuse(missing) }
        await perform(.adding(looked.server.name)) { exe, claude in
            var live: [String] = [], saved: [String] = [], why = "", problem: String?
            for offer in chosen {
                switch try await self.add(offer, values: inputs[offer.key] ?? [:], exe) {
                case .live: live.append(offer.name)
                case .saved(let reason): saved.append(offer.name); if why.isEmpty { why = reason }
                case .busy: problem = "A Scout run is using the folder right now. Try \(offer.name) again when it has finished."
                case .failed(let reason): problem = "\(offer.name) wasn't added: \(reason)"
                }
                if problem != nil { break }
            }
            var said: [String] = []
            if !live.isEmpty { said.append("Added \(live.joined(separator: ", ")). The next scheduled run reads \(live.count == 1 ? "it" : "them").") }
            if !saved.isEmpty { said.append("Saved \(saved.joined(separator: ", ")), but not in use yet. \(why)") }
            if let problem { said.append(problem) }
            let text = said.joined(separator: " ").trimmingCharacters(in: .whitespaces)
            // What was added no longer belongs in the offer or the list. A list that can't be read again doesn't
            // take back what this step did.
            self.dropOffers(Set(chosen.filter { (live + saved).contains($0.name) }.map(\.key)))
            if problem == nil { self.looked = nil }
            if !(live + saved).isEmpty { try? await self.readServers(exe, claude) }
            self.message = text
            self.failed = problem != nil
        }
    }

    /// The first value the owner still has to give, in words.
    nonisolated static func missing(_ offers: [ToolConnect.Offer], inputs: [String: [String: String]]) -> String? {
        for offer in offers {
            for need in offer.needs where (inputs[offer.key]?[need] ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                return "\(offer.name) needs a value for \(label(need)) first. Nothing was added."
            }
        }
        return nil
    }

    /// `workspace_id` as "workspace id".
    nonisolated static func label(_ need: String) -> String { need.replacingOccurrences(of: "_", with: " ") }

    // MARK: -

    private func readServers(_ exe: URL, _ claude: [String]) async throws {
        let result = try await run(exe, ["connectors", "uncovered", "--json"] + claude)
        guard let answer = ToolConnect.uncovered(result.stdout) else { return refuse(Self.unreadable(result)) }
        guard answer.error == nil else {
            return refuse("Claude Code didn't say which tools are connected. Check that it is installed and signed in, then try again.")
        }
        servers = answer.servers
    }

    private func add(_ offer: ToolConnect.Offer, values: [String: String], _ exe: URL) async throws -> ToolConnect.Added {
        // The runner has no stdin, so the definition goes through a file only this user can read, gone right after.
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("scout-tool-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        defer { try? FileManager.default.removeItem(at: folder) }
        let file = folder.appendingPathComponent("definition.json")
        try offer.definition.write(to: file)
        let inputs = offer.needs.map { "--input=\($0)=\((values[$0] ?? "").trimmingCharacters(in: .whitespacesAndNewlines))" }
        let result = try await run(exe, ["connectors", "custom", "add", "--file", file.path] + inputs + ["--no-wait"])
        return ToolConnect.added(result.stdout, key: offer.key) ?? .failed(Self.unreadable(result))
    }

    private func dropOffers(_ keys: Set<String>) {
        guard let looked, case .offers(let offers, let skipped) = looked.look else { return }
        self.looked = (looked.server, .offers(offers.filter { !keys.contains($0.key) }, skipped: skipped))
    }

    private func perform(_ kind: Work, _ step: @MainActor (URL, [String]) async throws -> Void) async {
        guard let exe = scoutctl() else { return refuse("Scout's engine isn't set up yet.") }
        work = kind
        defer { work = nil }
        let claude = await claudePath().flatMap { $0.isEmpty ? nil : ["--claude-bin", $0] } ?? []
        do { try await step(exe, claude) } catch { refuse(EngineLaunchFailure.explain(error)) }
    }

    private func run(_ exe: URL, _ arguments: [String]) async throws -> ProcessResult {
        try await runner.run(executable: exe, arguments: arguments, environment: environment(), workingDirectory: nil)
    }

    private func clear() { message = nil; failed = false }
    private func refuse(_ text: String) { message = text; failed = true }

    nonisolated private static func unreadable(_ result: ProcessResult) -> String {
        let err = String(decoding: result.stderr, as: UTF8.self)
        if err.contains("No such command") || err.contains("No such option") {
            return "This engine is too old to add tools from the app. Update the engine first."
        }
        return "Scout couldn't read the engine's answer: \(RunProtectionService.firstLine(result.stderr))"
    }
}
