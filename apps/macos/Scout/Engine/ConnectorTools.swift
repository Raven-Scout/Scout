import Foundation

/// `scoutctl connectors tools --json`: each tool Scout ships a connector for, whether it is on, and whether it
/// answers now. Unknown statuses read as `.unknown`, so a newer engine can't break the card.
nonisolated struct ConnectorTools: Decodable, Equatable, Sendable {
    nonisolated struct Tool: Decodable, Equatable, Sendable, Identifiable {
        let key: String
        let on: Bool
        let status: ConnectorDetection.Status
        /// What the tool asks of the owner (`user_slack_id`), with the stored value or "".
        let inputs: [String: String]
        var id: String { key }
        var name: String { ConnectorDetection.displayNames[key] ?? key }

        enum CodingKeys: String, CodingKey { case key, on, status, inputs }

        init(key: String, on: Bool, status: ConnectorDetection.Status, inputs: [String: String] = [:]) {
            self.key = key; self.on = on; self.status = status; self.inputs = inputs
        }

        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: CodingKeys.self)
            key = try c.decode(String.self, forKey: .key)
            on = try c.decode(Bool.self, forKey: .on)
            status = ConnectorDetection.Status(rawValue: try c.decode(String.self, forKey: .status)) ?? .unknown
            inputs = (try? c.decodeIfPresent([String: String].self, forKey: .inputs)) ?? [:]
        }

        /// The line under the tool's name.
        var help: String {
            switch (on, status) {
            case (true, .connected): return "Scout reads it."
            case (false, .connected): return "Connected to Claude. Scout doesn't read it."
            case (true, .unknown): return "On. Scout couldn't check whether it is connected."
            case (true, _): return "On, but Scout can't read it: \(status.label.lowercasedFirst)."
            case (false, _): return "\(status.label)."
            }
        }
    }

    let schemaVersion: Int
    let tools: [Tool]

    enum CodingKeys: String, CodingKey { case schemaVersion = "schema_version", tools }

    static func parse(_ data: Data) -> ConnectorTools? {
        guard let doc = try? JSONDecoder().decode(ConnectorTools.self, from: data), doc.schemaVersion == 1 else { return nil }
        return doc
    }

    /// The rows the card shows, by name. A tool set up outside Claude's connector page is listed once it works or
    /// is on, as in setup (`ConnectorDetection.setUpElsewhere`).
    var rows: [Tool] {
        tools
            .filter { $0.on || $0.status == .connected || !ConnectorDetection.setUpElsewhere.contains($0.key) }
            .sorted { $0.name < $1.name }
    }
}

/// What `connectors enable` and `connectors disable` print with `--json`.
nonisolated struct ConnectorChange: Decodable, Equatable, Sendable {
    nonisolated struct Issue: Decodable, Equatable, Sendable { let message: String }
    let status: String
    let message: String
    let issues: [Issue]

    static func parse(_ data: Data) -> ConnectorChange? { try? JSONDecoder().decode(ConnectorChange.self, from: data) }

    /// What the card says afterwards, or nil when the switch itself says it all.
    var note: String? {
        switch status {
        case "applied", "unchanged": return nil
        case "busy": return "Scout is in the middle of a run, so nothing was changed. Try again when it finishes."
        case "deferred", "conflict": return message
        default:
            let why = issues.map(\.message).joined(separator: " ")
            return "Nothing was changed. \(why.isEmpty ? message : why)"
        }
    }
}

nonisolated private extension String {
    var lowercasedFirst: String { prefix(1).lowercased() + dropFirst() }
}
