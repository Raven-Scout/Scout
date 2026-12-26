import Foundation

// Codable mirrors of `scoutctl lab list --json`, `lab show <slug> --json` and `lab uses --json`.
// The engine pins the shape in `plugin/engine/tests/unit/test_lab_contract.py`; the tests
// decode the four fixtures it generates, `plugin/engine/tests/fixtures/contract/lab-*.json`.
//
// Stored properties are `var` on purpose: later tests adjust decoded fixture copies in code.
// Unknown keys are ignored (Codable skips them), so an additive engine change never breaks
// the app; a change to `schema_version` does, and is refused by `LabDecode`.

// MARK: - lab list

nonisolated struct LabListDocument: Decodable, Equatable, Sendable {
    var schemaVersion: Int
    var threads: [LabThreadSummary]
    var needsYou: LabNeedsYou
    /// The run broker's switches; nil from an engine that doesn't send them.
    var switches: LabSwitches?

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case threads
        case needsYou = "needs_you"
        case switches
    }
}

nonisolated extension LabListDocument {
    /// `switches` is read without a schema bump, so a list from an engine that doesn't
    /// send it, or sends one this app can't read, reads as nil. Every other key is
    /// required, as before.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        schemaVersion = try c.decode(Int.self, forKey: .schemaVersion)
        threads = try c.decode([LabThreadSummary].self, forKey: .threads)
        needsYou = try c.decode(LabNeedsYou.self, forKey: .needsYou)
        // A malformed block reads as nil too; it never fails the whole list.
        switches = (try? c.decodeIfPresent(LabSwitches.self, forKey: .switches)) ?? nil
    }
}

/// The run broker's switches, as `lab list` reports them. The walkthrough's Experiments
/// step is worded from `experiments`.
nonisolated struct LabSwitches: Decodable, Equatable, Sendable {
    var experiments, detached, weights, gpu: Bool
}

nonisolated struct LabNeedsYou: Decodable, Equatable, Sendable {
    var proposals: Int
    var closeProposals: Int

    enum CodingKeys: String, CodingKey {
        case proposals
        case closeProposals = "close_proposals"
    }
}

nonisolated struct LabThreadSummary: Decodable, Equatable, Sendable {
    var slug: String
    var path: String
    var title: String
    var question: String
    var status: String
    var visibility: String
    var counts: LabCounts
    var unansweredComments: Int
    var scoutReplies: [LabReplyRef]
    var experiments: LabExperimentIDs
    var lastRun: String?
    var problems: Int
    var checkpointBytes: Int
    var proposesClose: Bool
    var error: String?
    var latest: LabLatest?
    var inProgress: Int
    var standingAsOf: String?
    var resultsSinceStanding: Int?

    enum CodingKeys: String, CodingKey {
        case slug, path, title, question, status, visibility, counts, experiments, problems, error, latest
        case inProgress = "in_progress"
        case standingAsOf = "standing_as_of"
        case resultsSinceStanding = "results_since_standing"
        case unansweredComments = "unanswered_comments"
        case scoutReplies = "scout_replies"
        case lastRun = "last_run"
        case checkpointBytes = "checkpoint_bytes"
        case proposesClose = "proposes_close"
    }
}

nonisolated extension LabThreadSummary {
    /// `proposes_close` came later without a schema bump, so a row from an engine that
    /// doesn't send it reads as false. Every other key is required, as before.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        slug = try c.decode(String.self, forKey: .slug)
        path = try c.decode(String.self, forKey: .path)
        title = try c.decode(String.self, forKey: .title)
        question = try c.decode(String.self, forKey: .question)
        status = try c.decode(String.self, forKey: .status)
        visibility = try c.decode(String.self, forKey: .visibility)
        counts = try c.decode(LabCounts.self, forKey: .counts)
        unansweredComments = try c.decode(Int.self, forKey: .unansweredComments)
        scoutReplies = try c.decode([LabReplyRef].self, forKey: .scoutReplies)
        experiments = try c.decode(LabExperimentIDs.self, forKey: .experiments)
        lastRun = try c.decodeIfPresent(String.self, forKey: .lastRun)
        problems = try c.decode(Int.self, forKey: .problems)
        checkpointBytes = try c.decode(Int.self, forKey: .checkpointBytes)
        proposesClose = try c.decodeIfPresent(Bool.self, forKey: .proposesClose) ?? false
        error = try c.decodeIfPresent(String.self, forKey: .error)
        latest = try c.decodeIfPresent(LabLatest.self, forKey: .latest)
        inProgress = try c.decodeIfPresent(Int.self, forKey: .inProgress) ?? 0
        standingAsOf = try c.decodeIfPresent(String.self, forKey: .standingAsOf)
        resultsSinceStanding = try c.decodeIfPresent(Int.self, forKey: .resultsSinceStanding)
    }
}

/// The newest result in a thread, as the row's "Latest:" line shows it.
nonisolated struct LabLatest: Decodable, Equatable, Sendable {
    var kind: String
    var id: String
    var headline: String
    var verdict: String?
    var date: String?
}

nonisolated struct LabCounts: Decodable, Equatable, Sendable {
    var open: Int
    var answered: Int
    var dropped: Int
    var raised7d: Int

    enum CodingKeys: String, CodingKey {
        case open, answered, dropped
        case raised7d = "raised_7d"
    }
}

nonisolated struct LabReplyRef: Decodable, Equatable, Sendable {
    var target: String
    var stamp: String
}

nonisolated struct LabExperimentIDs: Decodable, Equatable, Sendable {
    var planned: [String]
    var running: [String]
    var due: [String]
    var held: [String]
    var runningDetail: [LabRunningDetail]

    enum CodingKeys: String, CodingKey {
        case planned, running, due, held
        case runningDetail = "running_detail"
    }
}

nonisolated struct LabRunningDetail: Decodable, Equatable, Sendable {
    var eid: String
    var detached: Bool
    var elapsed: String?
    var deadline: String?
    var finished: Bool?
}

// MARK: - lab show

nonisolated struct LabThreadDocument: Decodable, Equatable, Sendable {
    var schemaVersion: Int
    var slug: String
    var path: String
    var title: String
    var status: String
    var visibility: String
    var question: String
    var understanding: String
    var open: [LabQuestion]
    var answered: [LabQuestion]
    var experiments: [LabExperiment]
    var privateExperiments: Int
    var evidence: [LabEvidence]
    var comments: [LabComment]
    var unansweredComments: Int
    var timeline: [LabTimelineEntry]
    var problems: [LabProblem]
    var standing: LabStanding?
    var feed: [LabFeedItem]
    var inProgress: [LabRunningItem]
    var privateResults: Int
    /// Evidence rows left out because they name no note this reader may see.
    var privateEvidence: Int

    enum CodingKeys: String, CodingKey {
        case slug, path, title, status, visibility, question, understanding
        case open, answered, experiments, evidence, comments, timeline, problems
        case standing, feed
        case inProgress = "in_progress"
        case privateResults = "private_results"
        case privateEvidence = "private_evidence"
        case schemaVersion = "schema_version"
        case privateExperiments = "private_experiments"
        case unansweredComments = "unanswered_comments"
    }
}

nonisolated extension LabThreadDocument {
    /// `standing`, `feed`, `in_progress`, `private_results` and `private_evidence` came later
    /// without a schema bump, so a document from an older engine reads them as empty. Every
    /// other key is required, as before.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        schemaVersion = try c.decode(Int.self, forKey: .schemaVersion)
        slug = try c.decode(String.self, forKey: .slug)
        path = try c.decode(String.self, forKey: .path)
        title = try c.decode(String.self, forKey: .title)
        status = try c.decode(String.self, forKey: .status)
        visibility = try c.decode(String.self, forKey: .visibility)
        question = try c.decode(String.self, forKey: .question)
        understanding = try c.decode(String.self, forKey: .understanding)
        open = try c.decode([LabQuestion].self, forKey: .open)
        answered = try c.decode([LabQuestion].self, forKey: .answered)
        experiments = try c.decode([LabExperiment].self, forKey: .experiments)
        privateExperiments = try c.decode(Int.self, forKey: .privateExperiments)
        evidence = try c.decode([LabEvidence].self, forKey: .evidence)
        comments = try c.decode([LabComment].self, forKey: .comments)
        unansweredComments = try c.decode(Int.self, forKey: .unansweredComments)
        timeline = try c.decode([LabTimelineEntry].self, forKey: .timeline)
        problems = try c.decode([LabProblem].self, forKey: .problems)
        standing = try c.decodeIfPresent(LabStanding.self, forKey: .standing)
        feed = try c.decodeIfPresent([LabFeedItem].self, forKey: .feed) ?? []
        inProgress = try c.decodeIfPresent([LabRunningItem].self, forKey: .inProgress) ?? []
        privateResults = try c.decodeIfPresent(Int.self, forKey: .privateResults) ?? 0
        privateEvidence = try c.decodeIfPresent(Int.self, forKey: .privateEvidence) ?? 0
    }
}

/// "Where it stands": the owner's few lines on the thread's current state.
nonisolated struct LabStanding: Decodable, Equatable, Sendable {
    var text: String
    var asOf: String?
    var resultsSince: Int

    enum CodingKeys: String, CodingKey {
        case text
        case asOf = "as_of"
        case resultsSince = "results_since"
    }
}

/// One finished result in a thread's feed: a study, experiment, question or research run.
nonisolated struct LabFeedItem: Decodable, Equatable, Sendable {
    var kind: String
    var id: String
    var title: String
    var headline: String
    var verdict: String?
    var date: String?
    var ref: String?
    /// The notes behind the result; nil from an engine that doesn't send them.
    var refs: [LabNoteRef]?

    var key: String { "\(kind):\(id)" }
}

/// A note a result rests on, as the engine resolved it. The app never resolves names itself.
nonisolated struct LabNoteRef: Decodable, Equatable, Sendable {
    var path: String
    var title: String
}

/// Something still running: a study in progress or a pre-registration not yet resolved.
nonisolated struct LabRunningItem: Decodable, Equatable, Sendable {
    var kind: String
    var id: String
    var title: String
    var since: String?
    var ref: String?
}

nonisolated struct LabQuestion: Decodable, Equatable, Sendable {
    var qid: String
    var text: String
    var status: String
    var when: String
    var note: String?
    var line: Int
    var comments: [LabComment]
}

nonisolated struct LabComment: Decodable, Equatable, Sendable {
    var author: String
    var text: String
    var stamp: String?
    var line: Int
    var replies: [LabComment]

    /// Scout's own replies carry the author `scout`; everything else is the owner.
    var isScout: Bool { author == "scout" }
}

nonisolated struct LabExperiment: Decodable, Equatable, Sendable {
    var eid: String
    var target: String
    var title: String
    var status: String
    var when: String
    var note: String?
    var line: Int
    var comments: [LabComment]
    var frontmatter: LabExperimentFrontmatter?
}

/// The few experiment frontmatter keys the app reads. Every field is optional, and the
/// rest of the frontmatter (`data`, `planned`, `thread`, ...) is ignored.
nonisolated struct LabExperimentFrontmatter: Decodable, Equatable, Sendable {
    var notBefore: String?
    var costCapUsd: Double?
    var questions: [String]?
    var timeoutHours: Double?
    var models: [LabModelRef]?

    enum CodingKeys: String, CodingKey {
        case questions, models
        case notBefore = "not_before"
        case costCapUsd = "cost_cap_usd"
        case timeoutHours = "timeout_hours"
    }

    /// A note is hand-edited, so a field of the wrong type reads as nil rather than failing
    /// the whole `lab show` (spec §9: the app's parser is tolerant).
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        notBefore = (try? c.decodeIfPresent(String.self, forKey: .notBefore)) ?? nil
        costCapUsd = (try? c.decodeIfPresent(Double.self, forKey: .costCapUsd)) ?? nil
        questions = (try? c.decodeIfPresent([String].self, forKey: .questions)) ?? nil
        timeoutHours = (try? c.decodeIfPresent(Double.self, forKey: .timeoutHours)) ?? nil
        models = (try? c.decodeIfPresent([LabModelRef].self, forKey: .models)) ?? nil
    }
}

nonisolated struct LabModelRef: Decodable, Equatable, Sendable {
    var repo: String
    var revision: String
}

nonisolated struct LabEvidence: Decodable, Equatable, Sendable {
    var target: String
    var why: String
    var line: Int
    /// The note `target` names, its title and the day it is as of. All nil when it names no
    /// one note, or from an engine that doesn't send them.
    var title: String?
    var asOf: String?
    var path: String?
    /// The engine sent `path` as null: it looked, and `target` names no note, or more than one.
    var namesNoNote = false

    enum CodingKeys: String, CodingKey {
        case target, why, line, title, path
        case asOf = "as_of"
    }

    /// What a click opens: the note's path, or the name itself from an engine that sends no
    /// path. Nil when the engine found no one note: the app never guesses between two.
    var link: String? { namesNoNote ? nil : path ?? target }
}

nonisolated extension LabEvidence {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        target = try c.decode(String.self, forKey: .target)
        why = try c.decode(String.self, forKey: .why)
        line = try c.decode(Int.self, forKey: .line)
        title = try c.decodeIfPresent(String.self, forKey: .title)
        asOf = try c.decodeIfPresent(String.self, forKey: .asOf)
        path = try c.decodeIfPresent(String.self, forKey: .path)
        namesNoNote = c.contains(.path) && path == nil
    }
}

// MARK: - lab uses

nonisolated struct LabUsesDocument: Decodable, Equatable, Sendable {
    var schemaVersion: Int
    /// The threads that list each note as evidence, by the note's path.
    var notes: [String: [LabUse]]

    enum CodingKeys: String, CodingKey {
        case schemaVersion = "schema_version"
        case notes
    }
}

/// A thread that rests on a note.
nonisolated struct LabUse: Decodable, Equatable, Sendable {
    var slug: String
    var title: String
}

nonisolated struct LabProblem: Decodable, Equatable, Sendable {
    var line: Int
    var message: String
}

nonisolated struct LabTimelineEntry: Decodable, Equatable, Sendable {
    var stamp: String
    var tag: String
    var bullets: [String]
}

// MARK: - Decoding

nonisolated enum LabDecodeError: Error, Equatable, Sendable {
    /// The document's `schema_version` isn't one this app reads.
    case unsupportedSchema(Int)
}

nonisolated enum LabDecode {
    static let supportedSchemaVersion = 1

    static func list(_ data: Data) throws -> LabListDocument {
        try decode(LabListDocument.self, from: data)
    }

    static func thread(_ data: Data) throws -> LabThreadDocument {
        try decode(LabThreadDocument.self, from: data)
    }

    static func uses(_ data: Data) throws -> LabUsesDocument {
        try decode(LabUsesDocument.self, from: data)
    }

    /// Reads `schema_version` first so a future shape is refused by name rather than
    /// failing somewhere inside its fields.
    private struct Header: Decodable {
        var schemaVersion: Int
        enum CodingKeys: String, CodingKey { case schemaVersion = "schema_version" }
    }

    private static func decode<T: Decodable>(_ type: T.Type, from data: Data) throws -> T {
        let header = try JSONDecoder().decode(Header.self, from: data)
        guard header.schemaVersion == supportedSchemaVersion else {
            throw LabDecodeError.unsupportedSchema(header.schemaVersion)
        }
        return try JSONDecoder().decode(type, from: data)
    }
}
