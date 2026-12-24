import Combine
import Foundation

/// Runs the engine's inbox review for Settings ▸ Agent copies ▸ Review (#550 V4b3): what the owner's agents
/// proposed that waits for the owner, and the accepted observations they can promote or make private again.
///
/// It only runs what the CLI already offers the owner at the keyboard, each step bound to what the owner saw:
/// - `inbox review --delegate <id> --json` and `inbox review --accepted --delegate <id> --json` (read-only);
/// - `accept <ULID> --confirm <ULID>`, after a confirmation that repeats the agent's id and full text;
/// - `reject <ULID>`;
/// - `promote <ULID> --preview`, then `promote <ULID> --to <the previewed delegates> --previewed <sha>
///   --confirm <ULID>`, so the note reaches exactly the delegates the button named, and only while it is the
///   text the preview showed;
/// - `unpromote <ULID> --preview`, then `unpromote <ULID> --previewed <sha>`.
///
/// And for Settings ▸ Research from agents, whose notes belong to no delegate: `research --json` (read-only),
/// `research-accept <id> --confirm <id> --previewed <sha>`, so only the text the owner read is accepted, and
/// `research-reject <id>`. The two share `work`, so one inbox step runs at a time, but not their messages.
///
/// Pulling, applying, reverting and syncing an inbox stay with the schedule tick and Terminal. Every
/// `scoutctl inbox` command in the app goes through `runInbox(_:_:)`, whose `Command` is the allow-list;
/// `InboxReviewTests` fails on the quoted word inbox anywhere else.
@MainActor
final class InboxReviewService: ObservableObject {
    nonisolated enum Work: Equatable, Sendable {
        case loading
        case accepting(String)
        case rejecting(String)
        case previewing(String)
        case promoting(String)
        case unpromoting(String)
        case loadingResearch
        case acceptingResearch(String)
        case rejectingResearch(String)

        var isResearch: Bool {
            switch self {
            case .loadingResearch, .acceptingResearch, .rejectingResearch: return true
            default: return false
            }
        }
    }

    /// What accepting or rejecting a research note came to.
    nonisolated enum ResearchOutcome: Equatable, Sendable {
        case decided
        /// The engine refused, with this code (`note_changed`, `not_waiting`, `dirty`, …).
        case refused(code: String)
        /// Nothing ran, or the engine's answer couldn't be read.
        case failed
    }

    /// The `scoutctl inbox review` steps the app may run, and no others.
    nonisolated enum Command: String, Sendable, CaseIterable {
        case review, accept, reject, promote, unpromote
        case research, acceptResearch = "research-accept", rejectResearch = "research-reject"
    }

    /// The delegate whose inbox is open.
    @Published private(set) var delegate: String?
    @Published private(set) var items: [InboxReview.Item] = []
    @Published private(set) var accepted: [InboxReview.Accepted] = []
    @Published private(set) var work: Work? { didSet { if work == nil { wakeWaiting() } } }
    /// What the last step said: the engine's notes after a decision, or its refusal in its own words.
    @Published private(set) var message: String?
    /// The last step was refused or failed.
    @Published private(set) var failed = false

    /// The research notes that wait, newest first, as the last read that worked listed them.
    @Published private(set) var research: [InboxReview.Research] = []
    /// What the last research step said: what it did, or why not.
    @Published private(set) var researchMessage: String?
    /// The last research step was refused or failed.
    @Published private(set) var researchFailed = false
    /// Why the last read of the research list failed; nil when it worked. `research` is then the last list known.
    @Published private(set) var researchReadError: String?

    private let runner: any ProcessRunner
    private let environment: [String: String]
    private let scoutctl: @MainActor () -> URL?

    init(runner: any ProcessRunner, environment: [String: String], scoutctl: @escaping @MainActor () -> URL?) {
        self.runner = runner
        self.environment = environment
        self.scoutctl = scoutctl
    }

    /// Open `id`'s inbox: read what waits and what was accepted. Read-only.
    func open(_ id: String) async {
        guard DelegateStatus.isDelegateID(id), work?.isResearch ?? true else { return }
        if delegate != id { items = []; accepted = []; message = nil; failed = false }
        delegate = id
        await perform(.loading) { _ in }
    }

    /// Accept a waiting observation or a held comment: the owner pressed the button that names its agent.
    func accept(_ item: InboxReview.Item) async {
        guard item.canAccept, InboxReview.isULID(item.ulid), items.contains(item) else { return }
        await perform(.accepting(item.ulid)) { [self] exe in
            let decided = try decide(try await runInbox(.accept, [item.ulid, "--confirm", item.ulid], exe))
            var notes = decided.notes
            if item.kind == "observation" { notes.append(InboxReview.acceptedObservationNote) }
            say(notes.joined(separator: " "))
        }
    }

    func reject(_ item: InboxReview.Item) async {
        guard InboxReview.isULID(item.ulid), items.contains(item) else { return }
        await perform(.rejecting(item.ulid)) { [self] exe in
            _ = try decide(try await runInbox(.reject, [item.ulid], exe))
            say("Rejected delegate-\(item.delegate)'s proposal. Nothing reached the vault.")
        }
    }

    /// The text promote would publish and who would see it. Writes nothing.
    func previewPromote(_ note: InboxReview.Accepted) async -> InboxReview.Item? {
        await preview(.promote, note)
    }

    /// The text unpromote puts back and who stops seeing it. Writes nothing.
    func previewUnpromote(_ note: InboxReview.Accepted) async -> InboxReview.Item? {
        await preview(.unpromote, note)
    }

    /// Promote exactly what `preview` showed, to exactly the delegates it named.
    func promote(_ preview: InboxReview.Item) async {
        guard let sha = preview.sha256, InboxReview.isSHA256(sha), InboxReview.isULID(preview.ulid),
              let audience = preview.audience, !audience.isEmpty, audience.allSatisfy(DelegateStatus.isDelegateID)
        else { return refuse("Nothing was promoted: the preview didn't name a note and the agents to show it to.") }
        await perform(.promoting(preview.ulid)) { [self] exe in
            let args = [preview.ulid, "--to", audience.joined(separator: ","), "--previewed", sha,
                        "--confirm", preview.ulid]
            say(try decide(try await runInbox(.promote, args, exe)).notes.joined(separator: " "))
        }
    }

    /// Make the note private again, while it is exactly what `preview` showed.
    func unpromote(_ preview: InboxReview.Item) async {
        guard let sha = preview.sha256, InboxReview.isSHA256(sha), InboxReview.isULID(preview.ulid) else {
            return refuse("Nothing changed: the preview didn't name a note.")
        }
        await perform(.unpromoting(preview.ulid)) { [self] exe in
            _ = try decide(try await runInbox(.unpromote, [preview.ulid, "--previewed", sha], exe))
            say("Private again: no agent sees delegate-\(preview.delegate)'s note now, from the next mirror sync.")
        }
    }

    // MARK: - Research from agents

    /// Read the research notes that wait, after any other step that is running. Read-only. A research step that was
    /// running read the list on its way out, so there is nothing more to read, and its words stay; unless that read
    /// failed after its view went away, which nobody was told.
    func loadResearch() async {
        while let running = work {
            await stepEnds()
            guard !Task.isCancelled, !running.isResearch || researchReadGivenUp else { return }
        }
        if let exe = scoutctl() {
            work = .loadingResearch
            defer { work = nil }
            await readResearch(exe)
        } else {
            researchReadError = Self.noEngine
        }
        researchMessage = researchReadError
        researchFailed = researchReadError != nil
    }

    /// Accept `note` as it was shown: the owner pressed the button under its whole text. The engine refuses when it
    /// has changed since. Takes the note, not its id, so the hash is never a newer read's.
    @discardableResult
    func acceptResearch(_ note: InboxReview.Research) async -> ResearchOutcome {
        guard InboxReview.isSHA256(note.sha256) else {
            // No hash: the engine couldn't read the note's file, and its text says why.
            researchMessage = note.sha256.isEmpty
                ? "Nothing was accepted: Scout can't read this note. What it shows says what to check."
                : "Nothing was accepted: the engine didn't say which text of the note you read."
            researchFailed = true
            return .failed
        }
        let id = note.noteID
        return await decideResearch(id, .acceptingResearch(id), .acceptResearch,
                                    [id, "--confirm", id, "--previewed", note.sha256], outcome: "accepted",
                                    "Accepted. Scheduled runs can read it from now on.")
    }

    /// Take the note out of the vault.
    @discardableResult
    func rejectResearch(_ id: String) async -> ResearchOutcome {
        await decideResearch(id, .rejectingResearch(id), .rejectResearch, [id], outcome: "rejected",
                             "Rejected. The note is out of the vault; git history keeps it.")
    }

    /// Forget what the last research step said, once the owner moves on to another note.
    func clearResearchMessage() {
        researchMessage = nil
        researchFailed = false
    }

    private func decideResearch(_ id: String, _ kind: Work, _ command: Command, _ args: [String], outcome: String,
                                _ done: String) async -> ResearchOutcome {
        func failed(_ why: String) -> ResearchOutcome {
            researchMessage = why
            researchFailed = true
            return .failed
        }
        // After any step that is running, as a read waits: a press that beat the buttons' redraw isn't dropped.
        var pressedTwice = false
        while let running = work {
            if running == .acceptingResearch(id) || running == .rejectingResearch(id) { pressedTwice = true }
            await stepEnds()
            guard !Task.isCancelled else { return failed("Nothing was \(outcome): this was stopped before it ran.") }
        }
        guard research.contains(where: { $0.noteID == id }) else {
            // The first press decided this note, and what it said stays.
            if pressedTwice { return .failed }
            return failed("Nothing was \(outcome): this note isn't waiting for you any more.")
        }
        guard InboxReview.isResearchID(id) else {
            return failed("Nothing was \(outcome): Scout can't use the id the engine gave for this note.")
        }
        guard let exe = scoutctl() else { return failed(Self.noEngine) }
        work = kind
        defer { work = nil }
        var cameTo = ResearchOutcome.failed
        do {
            let result = try await runInbox(command, args, exe)
            guard result.exitCode == 0, let decision = InboxReview.researchDecision(result.stdout) else {
                throw refusalOrFailure(result, command)
            }
            guard decision.noteID == id, decision.outcome == outcome else {
                throw Failure("The engine's answer wasn't about this note. Run scoutctl inbox review research in "
                    + "Terminal to see what still waits.")
            }
            cameTo = .decided
            researchMessage = done
            researchFailed = false
        } catch {
            let failure = error as? Failure
            if let code = failure?.code { cameTo = .refused(code: code) }
            researchMessage = failure?.message ?? EngineLaunchFailure.explain(error)
            researchFailed = true
        }
        await readResearch(exe)
        return cameTo
    }

    /// Read the list. A read that fails keeps the last one; one the view gave up on (it went away) says nothing.
    private func readResearch(_ exe: URL) async {
        do {
            let listed = try await runInbox(.research, [], exe)
            let stdout = listed.stdout
            // Off the main actor: the list carries every note's whole text.
            let decoded = listed.exitCode == 0
                ? await Task.detached(priority: .userInitiated) { InboxReview.researchList(stdout) }.value : nil
            if let notes = decoded {
                research = notes
                researchReadError = nil
                researchReadGivenUp = false
            } else {
                readFailed(Self.whyNoResearch(listed))
            }
        } catch {
            readFailed(EngineLaunchFailure.explain(error))
        }
    }

    private func readFailed(_ why: String) {
        researchReadGivenUp = Task.isCancelled
        if !researchReadGivenUp { researchReadError = why }
    }

    nonisolated private static func whyNoResearch(_ result: ProcessResult) -> String {
        if let refused = InboxReview.refusal(result.stdout) { return refused.message }
        if String(decoding: result.stderr, as: UTF8.self).contains("No such command") {
            return "This engine is too old to show research from agents. Update the engine to see it."
        }
        return "Couldn't read the research from agents. Run scoutctl inbox review research in Terminal to see why."
    }

    // MARK: -

    private static let noEngine = "Scout's engine isn't set up yet."
    private var waiting: [CheckedContinuation<Void, Never>] = []
    /// The last read of the research list failed after its view went away, so nobody was told: a read that waited
    /// behind it runs.
    private var researchReadGivenUp = false

    /// Returns when the running step ends. Another may have started by then.
    private func stepEnds() async {
        guard work != nil else { return }
        await withCheckedContinuation { waiting.append($0) }
    }

    private func wakeWaiting() {
        let ready = waiting
        waiting = []
        for continuation in ready { continuation.resume() }
    }

    private struct Failure: Error {
        let message: String
        /// The engine's refusal code, when it refused.
        let code: String?
        init(_ m: String, code: String? = nil) { message = m; self.code = code }
    }

    private func say(_ text: String) { message = text; failed = false }
    private func refuse(_ text: String) { message = text; failed = true }

    private func preview(_ command: Command, _ note: InboxReview.Accepted) async -> InboxReview.Item? {
        guard InboxReview.isULID(note.ulid), accepted.contains(note) else { return nil }
        var shown: InboxReview.Item?
        await perform(.previewing(note.ulid), reload: false) { [self] exe in
            let result = try await runInbox(command, [note.ulid, "--preview"], exe)
            if result.exitCode == 0, let item = InboxReview.preview(result.stdout), item.ulid == note.ulid {
                shown = item
                return
            }
            throw refusalOrFailure(result, command)
        }
        return shown
    }

    /// The one place the app runs `scoutctl inbox …`.
    private func runInbox(_ command: Command, _ args: [String], _ exe: URL) async throws -> ProcessResult {
        let step = command == .review ? [] : [command.rawValue]
        return try await runner.run(executable: exe, arguments: ["inbox", "review"] + step + args + ["--json"],
                                    environment: environment, workingDirectory: nil)
    }

    private func decide(_ result: ProcessResult) throws -> InboxReview.Decision {
        if result.exitCode == 0, let decision = InboxReview.decision(result.stdout) { return decision }
        throw refusalOrFailure(result, nil)
    }

    /// The engine's refusal in its own words, or a plain failure.
    private func refusalOrFailure(_ result: ProcessResult, _ command: Command?) -> Failure {
        if let refused = InboxReview.refusal(result.stdout) { return Failure(refused.message, code: refused.code) }
        let what = command.map { "scoutctl inbox review \($0.rawValue)" } ?? "scoutctl inbox review"
        return Failure("That didn't finish. Run \(what) in Terminal to see why.")
    }

    /// Run `action`, then re-read the lists (unless `reload` is false).
    private func perform(_ kind: Work, reload: Bool = true,
                         _ action: @escaping @MainActor (URL) async throws -> Void) async {
        // Settings reads the research list on its own: wait for that, so what the owner asked for isn't dropped.
        while work?.isResearch == true {
            await stepEnds()
            guard !Task.isCancelled else { return }
        }
        guard work == nil else { return }
        guard let exe = scoutctl() else {
            message = Self.noEngine
            failed = true
            return
        }
        let started = delegate   // what this step's result belongs to; `open` can't switch while it runs
        work = kind
        defer { work = nil }
        do { try await action(exe) } catch let f as Failure {
            message = f.message
            failed = true
        } catch {
            message = EngineLaunchFailure.explain(error)
            failed = true
        }
        guard reload, let id = started, id == delegate else { return }
        do {
            let listed = try await runInbox(.review, ["--delegate", id], exe)
            let kept = try await runInbox(.review, ["--accepted", "--delegate", id], exe)
            guard let newItems = InboxReview.items(listed.stdout), let newAccepted = InboxReview.accepted(kept.stdout)
            else {
                let refusal = InboxReview.refusal(listed.stdout) ?? InboxReview.refusal(kept.stdout)
                if !failed {
                    message = refusal?.message ?? "Couldn't read the inbox. Run scoutctl inbox review in Terminal to see why."
                    failed = true
                }
                return
            }
            items = newItems.filter { $0.delegate == id }
            accepted = newAccepted.filter { $0.delegate == id }
        } catch {
            if !failed { message = EngineLaunchFailure.explain(error); failed = true }
        }
    }
}
