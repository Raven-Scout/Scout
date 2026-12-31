import Foundation

/// What the engine says about tools connected to Claude that Scout doesn't read yet (#321), as the app shows it.
/// Decoded from `scoutctl connectors uncovered --json`, `connectors custom connect --dry-run` and
/// `connectors custom add`. `connector-connect.json` in the contract fixtures is the engine's own output.
///
/// Names and texts here can come from a server or from Claude's draft, so views show them with `Text(verbatim:)`.
nonisolated enum ToolConnect {
    static let schemaVersion = 1

    /// A tool connected to Claude that Scout doesn't read, or reads only in part.
    struct Server: Equatable, Identifiable, Sendable {
        /// The engine's words for the state; anything else is `.unknown`.
        enum Status: String, Sendable {
            case connected, needsAuth = "needs_auth", notConnected = "not_connected", unavailable, unknown
        }

        /// As `claude mcp list` prints it, which is how the engine takes it back.
        let name: String
        let status: Status
        /// What Scout can add without asking Claude to work it out, such as "Outlook mail"; empty for the rest.
        let readyMade: [String]

        var id: String { name }

        /// Claude's own connectors carry a prefix nobody reads.
        var title: String {
            let prefix = "claude.ai "
            return name.hasPrefix(prefix) && name.count > prefix.count ? String(name.dropFirst(prefix.count)) : name
        }

        /// Only a sign-in the engine is sure is missing stops the look: the look itself finds out about the rest.
        var canLook: Bool { status == .connected || status == .unknown }

        var help: String {
            switch status {
            case .needsAuth: return "Needs you to sign in. Do that on Claude's connector page, then check again."
            case .notConnected, .unavailable: return "Claude can't reach it right now. Check it on Claude's connector page, then check again."
            case .connected, .unknown:
                return readyMade.isEmpty
                    ? "Claude works out what Scout can read here. It takes a minute or two and uses a little of your Claude plan."
                    : "Scout knows this one: \(readyMade.joined(separator: ", "))."
            }
        }
    }

    /// One part of a tool the engine offers to add, with the definition exactly as the engine sent it: what the
    /// owner agreed to is what is added, never a second draft.
    struct Offer: Equatable, Identifiable, Sendable {
        let key: String
        let name: String
        let scans: String
        let looksUp: String
        /// Every tool of the server it may call, in the order the definition names them.
        let tools: [String]
        /// Sessions in the Scout folder can then only read from this server.
        let restricts: Bool
        /// Names of values only the owner knows, such as `workspace_id`.
        let needs: [String]
        let definition: Data

        var id: String { key }
    }

    struct Skipped: Equatable, Sendable {
        let name: String
        let reason: String

        var text: String {
            reason == "not_offered" ? "\(name): your account doesn't have it." : "\(name): it didn't answer. You can try again later."
        }
    }

    /// The answer to a dry run.
    enum Look: Equatable, Sendable {
        case offers([Offer], skipped: [Skipped])
        /// Nothing to add, or not now, and why.
        case nothing(String, isProblem: Bool)
    }

    /// What adding one offer came to.
    enum Added: Equatable, Sendable {
        case live
        /// Kept, but a run reads it only later; the engine's reason.
        case saved(String)
        case busy
        case failed(String)
    }

    // MARK: - Decoding

    /// nil when the document isn't one this app reads. `error` is the engine's own.
    static func uncovered(_ data: Data) -> (servers: [Server], error: String?)? {
        guard let doc = object(data), doc["schema_version"] as? Int == schemaVersion,
              let rows = doc["servers"] as? [[String: Any]] else { return nil }
        let servers = rows.compactMap { row -> Server? in
            guard let name = row["name"] as? String, !name.isEmpty else { return nil }
            let parts = (row["ready_made"] as? [String: Any])?["connectors"] as? [[String: Any]] ?? []
            return Server(name: name, status: (row["status"] as? String).flatMap(Server.Status.init(rawValue:)) ?? .unknown,
                          readyMade: parts.compactMap { $0["display_name"] as? String })
        }
        return (servers, doc["error"] as? String)
    }

    /// nil when the answer can't be read, or isn't a dry run about `server`.
    static func look(_ data: Data, server: String) -> Look? {
        guard let doc = object(data), doc["schema_version"] as? Int == schemaVersion,
              doc["server"] as? String == server, let status = doc["status"] as? String else { return nil }
        let message = doc["message"] as? String ?? ""
        switch status {
        case "dry-run":
            guard let definitions = doc["definitions"] as? [[String: Any]], !definitions.isEmpty else { return nil }
            let summary = doc["summary"] as? [[String: Any]] ?? []
            let offers = definitions.compactMap { offer($0, summary: summary) }
            // An offer that can't be shown must not be left out quietly.
            guard offers.count == definitions.count else { return nil }
            let skipped = (doc["skipped"] as? [[String: Any]] ?? []).compactMap { row in
                (row["display_name"] as? String).map { Skipped(name: $0, reason: row["reason"] as? String ?? "") }
            }
            return .offers(offers, skipped: skipped)
        case "unchanged": return .nothing(message.isEmpty ? "Scout already reads this tool." : message, isProblem: false)
        case "no_read_tools": return .nothing("This tool offers nothing Scout can read. Scout only adds what reads, never what sends or changes.", isProblem: false)
        case "needs_auth": return .nothing("It didn't let Claude in. Sign in to it again on Claude's connector page, then try again.", isProblem: true)
        case "timeout": return .nothing("It took too long to answer. Nothing was added; try again.", isProblem: true)
        case "invalid": return .nothing("Claude's suggestion didn't pass Scout's checks, so nothing was added. Trying again often helps.", isProblem: true)
        default: return .nothing(message.isEmpty ? "Scout couldn't look at this tool. Nothing was added." : message, isProblem: true)
        }
    }

    /// nil when the answer can't be read, or is about another key.
    static func added(_ data: Data, key: String) -> Added? {
        guard let doc = object(data), let status = doc["status"] as? String, doc["key"] as? String == key else { return nil }
        let message = doc["message"] as? String ?? ""
        switch status {
        case "applied", "unchanged": return .live
        case "deferred", "conflict": return .saved(message)
        case "busy": return .busy
        default:
            let issue = (doc["issues"] as? [[String: Any]])?.first?["message"] as? String
            return .failed([message, issue ?? ""].first { !$0.isEmpty } ?? "Scout couldn't add it.")
        }
    }

    private static func offer(_ definition: [String: Any], summary: [[String: Any]]) -> Offer? {
        guard let key = definition["key"] as? String, let name = definition["display_name"] as? String,
              !key.isEmpty, !name.isEmpty,
              let data = try? JSONSerialization.data(withJSONObject: definition, options: [.sortedKeys]) else { return nil }
        let said = summary.first { $0["key"] as? String == key }
        var tools: [String] = []
        for part in ["inbound", "outbound", "lookup"] {
            tools += (definition[part] as? [String: Any])?["tools"] as? [String] ?? []
        }
        if let probe = definition["probe"] as? String { tools.append(probe) }
        var seen = Set<String>()
        return Offer(key: key, name: name, scans: said?["scans"] as? String ?? "", looksUp: said?["looks_up"] as? String ?? "",
                     tools: tools.filter { seen.insert($0).inserted }, restricts: definition["restrict_tools"] as? Bool ?? false,
                     needs: definition["needs_user_input"] as? [String] ?? [], definition: data)
    }

    private static func object(_ data: Data) -> [String: Any]? {
        (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }
}
