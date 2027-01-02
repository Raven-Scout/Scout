import Combine
import Foundation

/// What `scoutctl kb undo … --json` answers: what taking some saves back
/// does to each note, or did. The contract is the engine's
/// `tests/fixtures/contract/kb-undo.json`.
nonisolated struct KBUndoReport: Decodable, Equatable, Sendable {
    nonisolated struct File: Decodable, Equatable, Identifiable, Sendable {
        nonisolated enum Action: String, Decodable, Sendable {
            /// A deleted note comes back.
            case restored
            /// A note these saves added goes.
            case removed
            case moved
            case edited
        }

        /// Where the note ends up, relative to the Scout folder.
        let path: String
        /// Where it is now, when the undo moves it.
        let oldPath: String?
        let action: Action
        let added: Int
        let removed: Int
        /// Nil for a file that isn't text.
        let diff: String?
        let diffCut: Bool
        var id: String { path }
        var name: String { KBNode.displayName(forPath: path) }

        /// What happens to the note, as a sentence.
        var sentence: String {
            switch action {
            case .restored: return "Comes back. It was deleted."
            case .removed: return "Is removed. It was new."
            case .moved:
                let place = path.split(separator: "/").dropFirst().dropLast().joined(separator: " / ")
                return place.isEmpty ? "Moves back to where it was." : "Moves back to \(place)."
            case .edited:
                if diff == nil { return "Goes back to the version before." }
                return "\(PlainText.count(removed, "line")) out, \(PlainText.count(added, "line")) back in."
            }
        }
    }

    nonisolated struct Refused: Decodable, Equatable, Identifiable, Sendable {
        let path: String
        let message: String
        var id: String { path }
        var name: String { KBNode.displayName(forPath: path) }
    }

    let undone: Bool
    let files: [File]
    /// Notes that already are as they were before the change.
    let already: [String]
    /// Notes that can't be undone, each with the engine's reason. While one
    /// is asked for, nothing is written.
    let refused: [Refused]

    static func decode(_ data: Data) throws -> KBUndoReport {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(KBUndoReport.self, from: data)
    }
}

/// Why an undo didn't happen, in words for the sheet.
nonisolated enum KBUndoFailure: Error, Equatable, Sendable {
    case engineTooOld
    /// One of Scout's runs is going.
    case runIsLive
    /// The Scout folder is in the middle of a merge, or on no branch.
    case folderBusy
    /// A note was edited between the look and the undo.
    case noteChanged
    /// The change couldn't be saved, and the notes were put back.
    case putBack
    /// It stopped part-way: the owner has to look.
    case unclear
    case firstSave
    case couldNotStart
    case other

    /// The `error` codes of the engine's refusals.
    static func from(code: String) -> KBUndoFailure {
        switch code {
        case "busy": return .runIsLive
        case "git_busy": return .folderBusy
        case "note_changed": return .noteChanged
        case "commit_failed", "write_failed": return .putBack
        case "commit_unclear": return .unclear
        case "first_save": return .firstSave
        default: return .other
        }
    }

    var message: String {
        switch self {
        case .engineTooOld: return "This version of Scout's engine can't undo changes. Updating the engine adds it."
        case .runIsLive: return "Scout is running right now. Try again when it has finished. Nothing was changed."
        case .folderBusy:
            return "The Scout folder is in the middle of another change to its history. Finish that first. Nothing was changed."
        case .noteChanged: return "A note was edited just now. Look again before you undo. Nothing was changed."
        case .putBack: return "The undo couldn't be saved, so your notes were left as they were."
        case .unclear: return "The undo stopped part-way. Check these notes before you change them again."
        case .firstSave: return "This is the first save in the Scout folder, so there is nothing before it to go back to."
        case .couldNotStart: return "Scout's engine couldn't be started. Nothing was changed."
        case .other: return "Scout couldn't undo this. Nothing was changed."
        }
    }
}

/// What to take back: the saves of one entry of "New and changed", and the
/// notes it lists (or one of them).
nonisolated struct KBUndoRequest: Identifiable, Equatable, Sendable {
    let saves: [String]
    let notes: [String]
    /// What the entry says it did.
    let sentence: String

    /// With several saves, something the owner typed between them may have
    /// been saved with the later ones, so the lines show without a click.
    var showsLinesAtFirst: Bool { saves.count > 1 }

    /// The entry is an undo itself, so this gives the change back: there is
    /// no reason to ask for, because nothing is to stay undone.
    let undoesAnUndo: Bool

    var id: String { (saves + notes).joined(separator: "\n") }

    /// Nil when there is nothing to name.
    init?(entry: KBChangeEntry, notes: [KBChangeEntry.Note]) {
        guard !entry.saveIDs.isEmpty, !notes.isEmpty else { return nil }
        saves = entry.saveIDs
        self.notes = notes.map(\.path)
        sentence = entry.sentence
        undoesAnUndo = entry.source == .undo
    }
}

/// The undo sheet's state: it asks the engine what an undo would do, then,
/// on the owner's word, has it done for the notes they left ticked.
@MainActor
final class KBUndoModel: ObservableObject {
    enum State: Equatable {
        case looking
        case ready(KBUndoReport)
        case undoing(KBUndoReport)
        case done(Int)
        case failed(KBUndoFailure)
    }

    @Published private(set) var state: State = .looking
    /// Notes the owner unticked, by path.
    @Published private(set) var leftOut: Set<String> = []
    /// Why, in the owner's words, or empty. Scout's later runs read it.
    /// Cut where the engine would refuse it, so the field never holds words
    /// that wouldn't be kept.
    @Published var reason = "" {
        didSet {
            guard reason.unicodeScalars.count > Self.longestReason else { return }
            reason = String(String.UnicodeScalarView(reason.unicodeScalars.prefix(Self.longestReason)))
        }
    }

    let request: KBUndoRequest
    private let scoutctl: URL
    private let runner: any ProcessRunner
    private let argumentsPrefix: [String]
    private let vault: URL
    private let afterUndo: @MainActor () async -> Void

    init(request: KBUndoRequest, scoutctl: URL, runner: any ProcessRunner, argumentsPrefix: [String] = [],
         vault: URL, afterUndo: @escaping @MainActor () async -> Void = {}) {
        self.request = request
        self.scoutctl = scoutctl
        self.runner = runner
        self.argumentsPrefix = argumentsPrefix
        self.vault = vault
        self.afterUndo = afterUndo
    }

    /// The longest reason the engine takes, in Unicode scalars (`MAX_REASON`
    /// in `kb/undo.py`).
    nonisolated static let longestReason = 300

    /// `reason` goes along only with the undo itself, on one line.
    nonisolated static func arguments(saves: [String], notes: [String], vault: URL, write: Bool,
                                      reason: String = "") -> [String] {
        var arguments = ["kb", "undo"] + saves
        for note in notes { arguments += ["--note", note] }
        let words = reason.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        if write, !words.isEmpty { arguments.append("--reason=\(words)") }
        return arguments + [write ? "--yes" : "--dry-run", "--json", "--repo", vault.path]
    }

    /// The notes an undo would change now: those the engine can undo and the
    /// owner left ticked.
    var chosen: [String] {
        guard case .ready(let report) = state else { return [] }
        return report.files.map(\.path).filter { !leftOut.contains($0) }
    }

    /// Ticks or unticks a note.
    func setIncluded(_ path: String, _ included: Bool) {
        if included {
            leftOut.remove(path)
        } else {
            leftOut.insert(path)
        }
    }

    /// Asks what the undo would do. Writes nothing.
    func look() async {
        state = .looking
        switch await ask(notes: request.notes, write: false) {
        case .success(let report): state = .ready(report)
        case .failure(let failure): state = .failed(failure)
        }
    }

    /// Undoes the chosen notes' changes. A note that can't be undone any more
    /// stops it, and the sheet shows the notes as they are now.
    func undo() async {
        let notes = chosen
        guard case .ready(let report) = state, !notes.isEmpty else { return }
        state = .undoing(report)
        switch await ask(notes: notes, write: true) {
        case .success(let result) where result.undone:
            state = .done(result.files.count)
            await afterUndo()
        case .success(let result) where result.refused.isEmpty:
            // Someone undid it meanwhile.
            state = .done(0)
            await afterUndo()
        case .success:
            state = .failed(.noteChanged)
        case .failure(let failure):
            state = .failed(failure)
            if failure == .unclear { await afterUndo() }
        }
    }

    private nonisolated struct Refusal: Decodable { let error: String }

    /// The engine's report, whatever its exit code: a preview with a note it
    /// can't undo exits 1 and still says everything.
    private func ask(notes: [String], write: Bool) async -> Result<KBUndoReport, KBUndoFailure> {
        let result: ProcessResult
        do {
            result = try await runner.run(
                executable: scoutctl,
                arguments: argumentsPrefix + Self.arguments(saves: request.saves, notes: notes, vault: vault, write: write,
                                                            reason: request.undoesAnUndo ? "" : reason),
                environment: [:], workingDirectory: vault)
        } catch {
            return .failure(.couldNotStart)
        }
        if let report = try? KBUndoReport.decode(result.stdout) { return .success(report) }
        if let refusal = try? JSONDecoder().decode(Refusal.self, from: result.stdout) {
            return .failure(.from(code: refusal.error))
        }
        // An engine without `--reason` stops before it writes.
        let said = String(decoding: result.stderr, as: UTF8.self)
        if said.contains("No such command") || said.contains("No such option") { return .failure(.engineTooOld) }
        // An undo whose answer can't be read may have been made.
        return .failure(write ? .unclear : .other)
    }
}
