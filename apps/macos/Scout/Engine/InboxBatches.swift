import Foundation

/// What `scoutctl inbox review` prints about reviewing agents' proposals in batches (engine
/// `scout/delegate_batches.py`): what waits and what accepting each would do, one item's exact change, and the
/// preview and result of accepting, rejecting or undoing several at once.
///
/// A contract with the engine, like `InboxReview`: the tests decode its generated
/// `plugin/engine/tests/fixtures/contract/inbox-review.json`. No view shows any of it yet. Every text field is an
/// agent's, with hidden characters already visible, and is only ever shown as plain text. Landings, holds, states
/// and outcomes stay strings, so a value this build doesn't know never fails the decode.
nonisolated enum InboxBatches {
    /// One waiting item, and what accepting it would do (`--digest`).
    nonisolated struct Item: Equatable, Sendable, Decodable, Identifiable {
        let delegate: String
        let ulid: String
        /// observation | comment | op | note_edit | document
        let kind: String
        /// waiting | held | limited
        let status: String
        let op: String?
        let tag: String?
        let text: String
        let about: String?
        let source: String?
        let lookAlikes: [String]
        /// Where it goes: private_note | comment | op | edit | document
        let landing: String
        /// Whether a batch can ever take it, whatever its holds.
        let bulk: Bool
        /// Why a bulk accept leaves it for a look of its own.
        let holds: [String]
        /// A row's one line, and whether `text` holds more.
        let firstLine: String
        let moreText: Bool
        /// The task a comment or a task change is about.
        let task: String?
        /// The note it would be filed under; the engine sets none yet.
        let subject: String?

        var id: String { ulid }
        var ready: Bool { bulk && holds.isEmpty }

        private enum CodingKeys: String, CodingKey {
            case delegate, ulid, kind, status, op, tag, text, about, source, landing, bulk, holds, task, subject
            case lookAlikes = "look_alikes", firstLine = "first_line", moreText = "more_text"
        }
    }

    nonisolated struct Digest: Equatable, Sendable, Decodable {
        nonisolated struct Counts: Equatable, Sendable, Decodable {
            let waiting: Int
            let bulkReady: Int
            let landing: [String: Int]

            private enum CodingKeys: String, CodingKey {
                case waiting, landing, bulkReady = "bulk_ready"
            }
        }

        let ok: Bool
        let items: [Item]
        let counts: Counts
        let oldest: String?
        /// Research notes, which wait in a list of their own.
        let research: Int
    }

    /// One item's exact change against the vault as it is now (`show`).
    nonisolated struct Shown: Equatable, Sendable, Decodable {
        nonisolated struct Refusal: Equatable, Sendable, Decodable {
            let code: String
            let message: String
        }

        let ok: Bool
        let ulid: String
        let landing: String
        let holds: [String]
        /// Lines that each start with a space, `-`, `+` or `@`. Nil when there is no change to show.
        let diff: [String]?
        /// A note edit's result, passed back as `accept --previewed`.
        let resultSHA256: String?
        /// A note edit's: clean | dirty | conflict | missing. Nil for the rest.
        let state: String?
        /// Why accepting it now would be refused.
        let refusal: Refusal?
        /// Scout's own markers the edit would add, such as `[verified]`.
        let warnings: [String]

        private enum CodingKeys: String, CodingKey {
            case ok, ulid, landing, holds, diff, state, refusal, warnings, resultSHA256 = "result_sha256"
        }
    }

    /// What a bulk accept or reject would act on (`--all --preview`).
    nonisolated struct Preview: Equatable, Sendable, Decodable {
        nonisolated struct Row: Equatable, Sendable, Decodable, Identifiable {
            let ulid: String
            let delegate: String
            let landing: String
            let firstLine: String
            let moreText: Bool
            let task: String?
            let about: String?
            /// Set on what the batch leaves out.
            let holds: [String]?
            let bulk: Bool?

            var id: String { ulid }

            private enum CodingKeys: String, CodingKey {
                case ulid, delegate, landing, task, about, holds, bulk, firstLine = "first_line", moreText = "more_text"
            }
        }

        let ok: Bool
        /// accept | reject
        let action: String
        let included: [Row]
        let excluded: [Row]
        /// How many more match but wait for the next batch.
        let more: Int
        /// Passed back as `--previewed`, and what the owner confirms with as `--confirm-batch`.
        let digest: String
        let code: String
    }

    /// What a batch accept, reject or undo did.
    nonisolated struct Result: Equatable, Sendable, Decodable {
        let ok: Bool
        let batch: String
        /// accept | reject | undo
        let action: String
        /// done | stopped
        let status: String
        /// By ULID: accepted | applied | no_op | rejected | reverted | not_started, or the code it was refused with.
        let outcomes: [String: String]
        let counts: [String: Int]
        let notes: [String]
    }

    /// What was decided (`batches`): ids, paths and times, never text.
    nonisolated struct History: Equatable, Sendable, Decodable {
        nonisolated struct Item: Equatable, Sendable, Decodable, Identifiable {
            let ulid: String
            let delegate: String
            let landing: String
            let path: String?
            let outcome: String
            let at: String
            let canUndo: Bool

            var id: String { ulid }

            private enum CodingKeys: String, CodingKey {
                case ulid, delegate, landing, path, outcome, at, canUndo = "can_undo"
            }
        }

        nonisolated struct Batch: Equatable, Sendable, Decodable, Identifiable {
            let id: String
            let at: String
            /// terminal | app; nil when only the items still say there was a batch.
            let by: String?
            let action: String
            /// done | stopped | interrupted
            let status: String
            let counts: [String: Int]
            let items: [Item]
            let undoneAt: String?
            let canUndo: Bool

            private enum CodingKeys: String, CodingKey {
                case id, at, by, action, status, counts, items, undoneAt = "undone_at", canUndo = "can_undo"
            }
        }

        let ok: Bool
        let batches: [Batch]
        /// The latest items accepted one at a time.
        let single: [Item]
    }

    /// What undoing an item or a batch would put back (`undo --preview`).
    nonisolated struct UndoPreview: Equatable, Sendable, Decodable {
        nonisolated struct Item: Equatable, Sendable, Decodable, Identifiable {
            let ulid: String
            let delegate: String
            let landing: String
            let path: String?
            /// Nil when it can be undone, else why it is left as it is.
            let code: String?

            var id: String { ulid }
        }

        nonisolated struct Counts: Equatable, Sendable, Decodable {
            let undo: Int
            let skip: Int
        }

        let ok: Bool
        let batch: String?
        let items: [Item]
        let counts: Counts
        let digest: String
        let code: String
    }

    static func digest(_ data: Data) -> Digest? { decode(data, \.ok) }
    static func shown(_ data: Data) -> Shown? { decode(data, \.ok) }
    static func result(_ data: Data) -> Result? { decode(data, \.ok) }
    static func history(_ data: Data) -> History? { decode(data, \.ok) }
    /// Nil without a digest: nothing can be confirmed against it.
    static func preview(_ data: Data) -> Preview? {
        guard let p: Preview = decode(data, \.ok), InboxReview.isSHA256(p.digest) else { return nil }
        return p
    }
    static func undoPreview(_ data: Data) -> UndoPreview? {
        guard let p: UndoPreview = decode(data, \.ok), InboxReview.isSHA256(p.digest) else { return nil }
        return p
    }

    /// Nil for anything but the engine's `"ok": true` document; a refusal is `InboxReview.refusal`.
    private static func decode<T: Decodable>(_ data: Data, _ ok: (T) -> Bool) -> T? {
        guard let value = try? JSONDecoder().decode(T.self, from: data), ok(value) else { return nil }
        return value
    }
}
