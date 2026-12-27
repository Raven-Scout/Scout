import Foundation

/// `scoutctl questions list --json` (engine `scout/questions/report.py`): what Scout could not decide
/// without the owner, as `[needs:...]` markers in notes and unmatched rows of the day's digest.
///
/// A contract with the engine: `ScoutTests/Fixtures/questions.json` is a byte copy of the engine's
/// generated `plugin/engine/tests/fixtures/contract/questions.json`. Reasons and kinds stay strings
/// in `Question` (a reason this build doesn't know never fails the decode); `kinds` carries the
/// engine's closed list with its labels, so the app never keeps a copy of that table.
nonisolated struct QuestionsDocument: Equatable, Sendable, Decodable {
    let schemaVersion: Int
    let kinds: [QuestionKind]
    let counts: Counts
    let questions: [Question]
    /// A `[needs:` the engine could not parse: shown so it gets fixed, never silently dropped.
    let malformed: [MalformedMarker]
    /// Dismissed questions a run wrote again.
    let reasked: [ReaskedQuestion]

    nonisolated struct Counts: Equatable, Sendable, Decodable {
        let open: Int
        let snoozed: Int
        /// Answered, decided or dismissed, waiting for the next run to act on it.
        let waiting: Int
    }

    nonisolated struct MalformedMarker: Equatable, Sendable, Decodable {
        let file: String
        let line: Int
        let text: String
    }

    nonisolated struct ReaskedQuestion: Equatable, Sendable, Decodable {
        let id: String
        let file: String
        let line: Int
        let question: String
        let dismissed: String
    }

    private enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version", kinds, counts, questions, malformed, reasked
    }

    static let supportedSchema = 1

    struct UnsupportedSchema: Error, Equatable, Sendable { let found: Int }

    /// Decodes the document; throws `UnsupportedSchema` for a `schema_version` other than 1.
    static func parse(_ data: Data) throws -> QuestionsDocument {
        struct Probe: Decodable {
            let schemaVersion: Int
            private enum CodingKeys: String, CodingKey { case schemaVersion = "schema_version" }
        }
        let version = try JSONDecoder().decode(Probe.self, from: data).schemaVersion
        guard version == supportedSchema else { throw UnsupportedSchema(found: version) }
        return try JSONDecoder().decode(QuestionsDocument.self, from: data)
    }
}

/// A kind of question (`gap`, `decision`, `unsorted`) and the reasons that belong to it.
nonisolated struct QuestionKind: Equatable, Sendable, Decodable, Identifiable {
    let key: String
    let label: String
    let reasons: [QuestionReason]
    var id: String { key }
}

nonisolated struct QuestionReason: Equatable, Sendable, Decodable, Identifiable {
    let key: String
    let label: String
    var id: String { key }
}

/// `open` and `snoozed` are the question's own; the rest mean the owner's answer sits in the answers
/// inbox until the next run acts on it.
nonisolated enum QuestionState: String, Equatable, Sendable, Decodable {
    case open, snoozed, answered, deciding, dismissed
}

nonisolated struct Question: Equatable, Sendable, Decodable, Identifiable {
    nonisolated struct Answer: Equatable, Sendable, Decodable {
        /// The owner's words; nil for "Let Scout decide" and "Don't ask again".
        let text: String?
        /// `YYYY-MM-DD HH:MM`, the engine's clock.
        let at: String
    }

    let id: String
    /// `marker` or `digest`.
    let source: String
    let kind: String
    let reason: String
    let question: String
    /// Vault-relative.
    let file: String
    /// nil for a question whose marker is gone but whose inbox entry is still there.
    let line: Int?
    let heading: String?
    /// The paragraph, bullet or row holding the marker, marker cut out; nil when a run's read gate hides it.
    let passage: String?
    let space: String?
    /// The action item tag (no `#`): the context note's name, or the first `[#TAG]`.
    let about: String?
    /// `YYYY-MM-DD`, from the marker's `by`.
    let due: String?
    /// ISO-8601 with offset, from the commit that added the marker.
    let askedAt: String?
    /// The run that asked ("consolidation"), nil for the owner's own commit.
    let askedBy: String?
    /// Open for a week or more.
    let stale: Bool
    let state: QuestionState
    let snoozedUntil: String?
    let answer: Answer?

    private enum CodingKeys: String, CodingKey {
        case id, source, kind, reason, question, file, line, heading, passage, space, about, due
        case askedAt = "asked_at", askedBy = "asked_by", stale, state
        case snoozedUntil = "snoozed_until", answer
    }
}
